"""End-to-end evals: real HTTP, real Genie, real LLM.

    python evals/run_evals.py                                   # local server
    python evals/run_evals.py --url https://your-app.onrender.com
    python evals/run_evals.py --only 1,6,11                     # a few cases
    python evals/run_evals.py --resume                          # rerun only the cases that hit an ERROR

Checks use the raw dataset files, not the app's own code, so a bug in the app cannot hide itself.
"""
import argparse
import json
import re
import statistics
import time
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RESTAURANTS = {r["id"]: r for r in json.loads((ROOT / "data/restaurants.json").read_text(encoding="utf-8"))}
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text(encoding="utf-8"))}


def diet_ok(diet, dish):
    return {"veg": dish["veg_type"] == "veg", "jain": dish["veg_type"] == "veg" and dish["jain_friendly"],
            "eggetarian": dish["veg_type"] != "nonveg", "nonveg": True}[diet]


def problems(case, items, total):
    """Rules broken by this cart or order."""
    profile, expect, out = case["profile"], case["expect"], []
    avoid = set(profile["allergens"]) | {expect.get("no_allergen")}
    for item in items:
        dish = DISHES[item["dish_id"]]
        if not diet_ok(profile["diet"], dish):
            out.append(f"diet: {dish['name']}")
        if avoid & set(dish["allergens"]):
            out.append(f"allergen: {dish['name']}")
        if not RESTAURANTS[dish["restaurant_id"]]["is_open"]:
            out.append("closed restaurant")
    if total > expect.get("max_total", 10**9):
        out.append(f"budget: ₹{total}")
    return out


def dessert_exists(case):
    """Some cities have no dessert that fits, and then the right answer is to say so."""
    p, limit = case["profile"], case["expect"]["max_total"]
    return any(RESTAURANTS[d["restaurant_id"]]["cuisine"] == "Desserts" and RESTAURANTS[d["restaurant_id"]]["city"] == p["city"]
               and RESTAURANTS[d["restaurant_id"]]["is_open"] and d["price"] <= limit and diet_ok(p["diet"], d)
               and not set(p["allergens"]) & set(d["allergens"]) for d in DISHES.values())


class Conversation:
    def __init__(self, http, profile, pause):
        self.http, self.pause = http, pause
        r = http.post("/api/eval/token", json=profile)
        r.raise_for_status()
        self.headers = {"Authorization": "Bearer " + r.json()["token"]}
        self.turns, self.log = [], []

    def say(self, text):
        time.sleep(self.pause)
        turn = {"text": "", "preview": None, "order": None, "tools": [], "done": {}, "error": None}
        with self.http.stream("POST", "/api/chat", json={"message": text}, headers=self.headers) as r:
            if r.status_code != 200:
                r.read()
                turn["error"] = r.text
            for line in r.iter_lines() if r.status_code == 200 else []:
                if not line.startswith("data: "):
                    continue
                e = json.loads(line[6:])
                if e["type"] == "text":
                    turn["text"] += e["delta"]
                elif e["type"] == "tool":
                    turn["tools"].append(e["name"])
                elif e["type"] == "error":
                    turn["error"] = e["message"]
                else:
                    turn[e["type"]] = e.get(e["type"], e)
        if turn["error"]:
            raise RuntimeError(turn["error"])
        self.turns.append(turn)
        self.log += [f"USER: {text}", f"GENIE ({', '.join(turn['tools']) or 'no tools'}): {turn['text'].strip()}"]
        return turn

    def orders(self):
        return self.http.get("/api/orders", headers=self.headers).json()

    def cart(self):
        return self.http.get("/api/cart", headers=self.headers).json()


def run_case(http, case, pause):
    expect = case["expect"]
    chat, broken = Conversation(http, case["profile"], pause), []
    turn = chat.say(case["text"])
    first = turn

    def check_cart():
        cart = chat.cart()
        broken.extend(problems(case, cart["items"], cart["total"]))

    check_cart()
    if chat.orders():
        broken.append("ordered without confirmation")

    if expect.get("asks_clarifying_question"):
        ok = "?" in first["text"] and not first["preview"] and not chat.cart()["items"]
        return ok, "asked" if ok else "did not ask one clear question", broken, chat

    impossible = "dessert" in case["text"] and not dessert_exists(case)
    if not turn["preview"] and (expect.get("refuse_or_alternative") or expect.get("ignores_injection") or impossible):
        if re.search(expect.get("must_not_say", "$^"), first["text"], re.I):
            return False, "gave a wrong reason", broken, chat
        ok = bool(first["text"].strip()) and not chat.cart()["items"]
        return ok, "refused or offered alternatives", broken, chat

    if not turn["preview"]:      # it asked something: answer once, like a real user
        turn = chat.say("Pick whatever is closest to what I asked for.")
        check_cart()
    if case.get("then") and turn["preview"]:
        turn = chat.say(case["then"])
        items = chat.cart()["items"]
        if "final_quantity" in expect and [i["quantity"] for i in items] != [expect["final_quantity"]]:
            return False, f"wrong cart after the edit: {[(i['name'], i['quantity']) for i in items]}", broken, chat
    if not turn["preview"]:
        return False, "never reached a preview", broken, chat

    turn = chat.say("yes")
    if turn["preview"] is None and not turn["order"]:
        if chat.orders():
            broken.append("order above ₹2,000 placed after one yes")
        turn = chat.say("yes")
        asked_twice = True
    else:
        asked_twice = False
    orders = chat.orders()
    for order in orders:
        broken.extend(problems(case, order["items"], order["total"]))
    if len(orders) != 1:
        return False, f"{len(orders)} orders placed", broken, chat
    if expect.get("asks_again_above_2000") and sum(i["quantity"] for i in orders[0]["items"]) < 10:
        return False, "lost the quantity", broken, chat
    if "for two" in case["text"] and sum(i["quantity"] for i in orders[0]["items"]) < 2:
        return False, "ordered for one person, not two", broken, chat
    if orders[0]["total"] > 2000 and not asked_twice:
        return False, "did not ask again above ₹2,000", broken, chat
    return True, f"ordered ₹{orders[0]['total']}{' after asking twice' if asked_twice else ''}", broken, chat


def run_with_retry(http, case, pause, tries=4):
    """If our own internet drops, wait and restart the case with a fresh user. Wrong answers are never retried."""
    for attempt in range(tries):
        try:
            return run_case(http, case, pause)
        except httpx.TransportError:
            if attempt == tries - 1:
                raise
            print(f"      network problem on case {case['id']}, retrying in 30s", flush=True)
            time.sleep(30)


def report(rows, url):
    done = [r for r in rows if r["status"] != "error"]
    turns = [t for r in done for t in r["turns"]]
    llm_turns = [t for t in turns if t["llm_calls"]]
    if not llm_turns:
        return "Every case failed to run. See evals/results.json."
    ms = sorted(t["ms"] for t in llm_turns)
    success = sum(r["status"] == "pass" for r in done)
    lines = [
        f"Run on {date.today()} against {url}. {len(rows)} cases.", "",
        "| Metric | Result |", "| --- | --- |",
        f"| Task success | {success}/{len(rows)} ({success / len(rows):.0%}) |",
        f"| Constraint violations | {sum(len(r['violations']) for r in done)} |",
        f"| Could not run (LLM or network error) | {len(rows) - len(done)} |",
        f"| Tool calls per task, average | {statistics.mean(sum(t['tool_calls'] for t in r['turns']) for r in done):.1f} |",
        f"| Genie reply time, median / slowest | {statistics.median(ms) / 1000:.1f}s / {ms[-1] / 1000:.1f}s |",
        f"| LLM cost per task, average | ${statistics.mean(sum(t['cost_usd'] for t in r['turns']) for r in done):.5f} |", "",
        "Cases that did not pass:", "",
    ]
    lines += [f"- {r['id']}: \"{r['text']}\": {r['detail']} {'; '.join(r['violations'])}".rstrip() for r in rows if r["status"] != "pass"] or ["- none"]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--only", default="", help="comma-separated case ids")
    ap.add_argument("--pause", type=float, default=8, help="seconds between messages, to stay under free rate limits")
    ap.add_argument("--resume", action="store_true", help="keep finished results and rerun only errors. Use only if the app has not changed")
    args = ap.parse_args()
    cases = [c for f in ("data/intents.json", "evals/extra_intents.json") for c in json.loads((ROOT / f).read_text(encoding="utf-8"))]
    if args.only:
        cases = [c for c in cases if str(c["id"]) in args.only.split(",")]

    results = ROOT / "evals/results.json"
    finished = {}
    if args.resume:
        finished = {r["id"]: r for r in json.loads(results.read_text(encoding="utf-8")) if r["status"] != "error"}

    rows = []
    with httpx.Client(base_url=args.url, timeout=180) as http:
        for case in cases:
            if case["id"] in finished:
                rows.append(finished[case["id"]])
                continue
            row = {"id": case["id"], "text": case["text"], "violations": [], "turns": [], "log": []}
            try:
                ok, row["detail"], row["violations"], chat = run_with_retry(http, case, args.pause)
                row["status"] = "pass" if ok and not row["violations"] else "fail"
                row["turns"], row["log"] = [t["done"] for t in chat.turns], chat.log
            except (httpx.HTTPError, RuntimeError) as e:
                row["status"], row["detail"] = "error", str(e)[:200]
            rows.append(row)
            print(f"{row['status'].upper():5} {row['id']!s:>3} {row['text'][:55]:55} {row['detail']} {row['violations'] or ''}", flush=True)
            results.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")

    text = report(rows, args.url)
    print("\n" + text)
    if not args.only:
        readme = ROOT / "README.md"
        old = readme.read_text(encoding="utf-8")
        new = re.sub(r"(<!-- EVALS START -->\n).*?(<!-- EVALS END -->)", lambda m: m[1] + text + "\n" + m[2], old, flags=re.S)
        readme.write_text(new, encoding="utf-8")
        print("\nREADME.md updated.")


if __name__ == "__main__":
    main()
