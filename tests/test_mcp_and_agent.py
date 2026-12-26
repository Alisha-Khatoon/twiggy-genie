"""Runs a real server and talks to /mcp with the official MCP client. The LLM is scripted, so these are free and repeatable."""
import asyncio
import json

import httpx2
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from app import agent, services
from app.security import read_token

TOOL_NAMES = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}


def token_for(url, **profile):
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
    return httpx2.post(f"{url}/api/eval/token", json=body).json()["token"]


def test_mcp_needs_a_token(url):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Accept": "application/json, text/event-stream"}
    assert httpx2.post(f"{url}/mcp", json=body, headers=headers).status_code == 401
    assert httpx2.post(f"{url}/mcp", json=body, headers={**headers, "Authorization": "Bearer nope"}).status_code == 401


def test_full_order_over_mcp(url):
    async def go():
        headers = {"Authorization": f"Bearer {token_for(url, allergens=['peanut'])}"}
        async with httpx2.AsyncClient(headers=headers) as http, Client(streamable_http_client(f"{url}/mcp", http_client=http)) as c:
            tools = (await c.list_tools()).tools
            assert {t.name for t in tools} == TOOL_NAMES
            assert all(t.output_schema and t.description for t in tools)
            assert (await c.call_tool("get_menu", {"restaurant_id": "R001"})).structured_content["dishes"]
            assert not (await c.call_tool("add_to_cart", {"dish_id": "D0001"})).is_error

            bad = await c.call_tool("place_order", {"confirmation_id": "conf_fake"})
            assert bad.is_error and "INVALID_CONFIRMATION" in bad.content[0].text
            preview = (await c.call_tool("preview_order", {})).structured_content
            placed = (await c.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})).structured_content
            assert placed["placed"] and placed["order"]["status"] == "PLACED"
            assert (await c.call_tool("track_order", {})).structured_content["order_id"] == placed["order"]["order_id"]
            assert (await c.call_tool("cancel_order", {"order_id": placed["order"]["order_id"]})).structured_content["status"] == "CANCELLED"
    asyncio.run(go())


@pytest.fixture
def script(monkeypatch):
    """script([...]) makes the "LLM" give these replies in order: a string, or a list of (tool, args)."""
    def use(replies):
        queue, seen = list(replies), []

        async def fake(messages, tools, usage):
            seen.append((messages, tools))
            reply = queue.pop(0)
            if isinstance(reply, str):
                yield "text", reply
                yield "message", {"role": "assistant", "content": reply}
            else:
                yield "message", {"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}} for n, (name, args) in enumerate(reply)]}
        monkeypatch.setattr(agent, "_stream_reply", fake)
        return seen
    return use


def say(token, text):
    async def go():
        return [e async for e in agent.run_turn(read_token(token)["sub"], token, text)]
    return asyncio.run(go())


def kinds(events):
    return [e["type"] for e in events]


def test_genie_previews_then_needs_a_clear_yes(url, script):
    token = token_for(url)
    user = read_token(token)["sub"]
    seen = script([[("add_to_cart", {"dish_id": "D0001"})], "Added.", [("add_to_cart", {"dish_id": "D0001", "quantity": 2, "mode": "set"})], "Now two."])
    events = say(token, "mysore masala dosa please")
    assert "preview" in kinds(events)                       # added by code: the LLM forgot
    assert "place_order" not in {t["function"]["name"] for t in seen[0][1]}
    events = say(token, "yes but make it two")
    assert "order" not in kinds(events) and services.cart(user).items[0].quantity == 2
    events = say(token, "yes")                              # no LLM reply left: this path must not use it
    assert "order" in kinds(events) and len(services.order_list(user)) == 1


def test_genie_blocks_an_llm_that_misbehaves(url, script, dish):
    token = token_for(url)      # the profile has no allergens: the rule comes from the chat message
    user = read_token(token)["sub"]
    script([[("place_order", {"confirmation_id": "x"}), ("add_to_cart", {"dish_id": dish(allergen="peanut").id})], "Sorry, I can't add that."])
    events = say(token, "a snack, no peanuts")
    assert [e["ok"] for e in events if e["type"] == "tool"] == [False] and "UNSAFE_DISH" in events[0]["result"]
    assert services.cart(user).items == [] and services.order_list(user) == []


def test_genie_enforces_stated_budget_in_code(url, script, dish):
    token = token_for(url)
    pricey = next(d for d in (dish(price=p) for p in (343,)))
    script([[("search_restaurants", {"max_price": 900}), ("add_to_cart", {"dish_id": pricey.id}), ("preview_order", {})], "Over your limit."])
    events = say(token, "dinner under 300")
    assert events[0]["args"]["max_price"] == 300
    assert "preview" not in kinds(events) and any("OVER_BUDGET" in str(e.get("result")) for e in events)


def test_genie_asks_twice_above_2000(url, script):
    token = token_for(url)
    script([[("add_to_cart", {"dish_id": "D0001", "quantity": 10})], "Ten dosas."])
    assert "preview" in kinds(say(token, "ten dosas"))
    assert "order" not in kinds(say(token, "yes"))
    assert "order" in kinds(say(token, "yes"))


def test_genie_rejects_made_up_arguments(url, script):
    seen = script([[("search_restaurants", {"restaurant_id": "R034"})], "Let me look at the menu."])
    events = say(token_for(url), "what does it have?")
    assert "tool" not in kinds(events) and "no argument restaurant_id" in seen[0][0][-2]["content"]


def test_genie_does_not_offer_a_declined_dish_again(url, script):
    token = token_for(url)
    user = read_token(token)["sub"]
    name = services.add_to_cart(user, "D0001").items[0].name
    services.clear_cart(user)
    seen = script([[("add_to_cart", {"dish_id": "D0001"})], "Here you go.", [("add_to_cart", {"dish_id": "D0001"})], "What about something else?"])
    say(token, "something light")
    events = say(token, "nope. smth else")
    assert "just said no to" in seen[2][0][-2]["content"] and services.cart(user).items[0].quantity == 1
    assert "preview" not in kinds(events)
    script([[("add_to_cart", {"dish_id": "D0001", "mode": "set"})], "OK."])
    assert "preview" in kinds(say(token, f"ok fine, {services.dish_kind(name)}"))


def test_unsafe_dish_kinds_are_marked_blocked(url):
    from app.db import Session, User
    with Session() as db:
        kinds_ = services.dish_kinds(db.get(User, read_token(token_for(url, diet="eggetarian", allergens=["dairy"]))["sub"]))
    assert "Aloo Paratha" in kinds_["blocked"] and "Butter Chicken" in kinds_["blocked"] and "Idli Sambar" in kinds_["safe"]


def test_dish_kinds_only_offers_what_the_city_sells(url):
    from app.db import Session, User
    with Session() as db:
        pune = services.dish_kinds(db.get(User, read_token(token_for(url, city="Pune"))["sub"]))
        mumbai = services.dish_kinds(db.get(User, read_token(token_for(url, city="Mumbai"))["sub"]))
    assert "Hyderabadi Chicken Biryani" in pune["not_in_this_city"] and "Hyderabadi Chicken Biryani" in mumbai["safe"]
