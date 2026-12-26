# Twiggy Genie

Order food from any AI assistant over MCP, or from Genie, Twiggy's own web chat. Built for India AI Open 2026, Round 2 (AI Engineer, Build).

- **Live app:** https://twiggy-genie-s0sr.onrender.com
- **MCP endpoint:** https://twiggy-genie-s0sr.onrender.com/mcp
- **Test login:** `demo@twiggy.test` / `TwiggyDemo123`

One Python service holds all three pieces: the commerce API (`/api`), the MCP server (`/mcp`) and the Genie web app (`/`). See [ARCHITECTURE.md](ARCHITECTURE.md) for how they fit together.

## Run it locally

Needs Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
# fill in JWT_SECRET and LLM_API_KEY in .env
uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The first start creates the tables and loads the dataset from `data/`. API docs are at `/docs`.

Tests need no API key: `python -m pytest`

## Use the MCP server

Get a test token for a fresh user (for a local server, use `http://localhost:8000` instead):

```bash
curl -X POST https://twiggy-genie-s0sr.onrender.com/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Or log in to the web app, open **Profile** and choose **Copy a 30-day token**.

**MCP Inspector:** run `npx @modelcontextprotocol/inspector`. Choose *Add Servers > Add manually*, transport *streamable-http*, and enter the `/mcp` URL. In the new card open *Settings > Custom Headers* and add `Authorization` with the value `Bearer <token>`. Switch the server on and open *Tools*.

**Cursor** (`.cursor/mcp.json`):

```json
{"mcpServers": {"twiggy": {"url": "https://twiggy-genie-s0sr.onrender.com/mcp", "headers": {"Authorization": "Bearer YOUR_TOKEN"}}}}
```

**Claude Desktop** (`claude_desktop_config.json`, needs Node):

```json
{"mcpServers": {"twiggy": {"command": "npx", "args": ["-y", "mcp-remote", "https://twiggy-genie-s0sr.onrender.com/mcp", "--header", "Authorization:${AUTH}"], "env": {"AUTH": "Bearer YOUR_TOKEN"}}}}
```

**Tested in MCP Inspector:**

| | |
| --- | --- |
| An order placed with a confirmation id | ![place_order returns placed: true](docs/mcp-order-placed.png) |
| A dish with the user's allergen is refused | ![UNSAFE_DISH error for dairy](docs/mcp-allergen-blocked.png) |
| The same confirmation id cannot be used twice | ![CONFIRMATION_USED error](docs/mcp-confirmation-reused.png) |
| Live order status | ![track_order shows PREPARING](docs/mcp-order-tracking.png) |

| Tool | What it does |
| --- | --- |
| `search_restaurants` | Filter by dish, cuisine, diet, price, rating, delivery time and spice |
| `get_menu` | One restaurant's dishes that are safe for this user |
| `add_to_cart` | Add, set the quantity, remove (quantity 0) or switch restaurant |
| `view_cart` | Current cart |
| `preview_order` | Checks everything and returns a confirmation id valid for 10 minutes |
| `place_order` | Needs that confirmation id. Above ₹2,000 it asks for a second confirmation |
| `track_order` | Live status |
| `cancel_order` | Until the kitchen starts |

## Features

| | Status |
| --- | --- |
| M1 Auth and profile | Done |
| M2 Commerce API and order simulator | Done |
| M3 MCP server | Done |
| M4 Genie agent | Done |
| M5 Guardrails in code | Done |
| M6 Evals | Script done; results below |
| G1 Streaming with tool trace | Done |
| G2 Preference memory | Done: Genie knows the dishes you order most |
| G3 Live tracking in chat | Done, over SSE |
| Bonus | Voice in and out (Chrome or Edge), Hinglish. Genie is also told the time of day |

## Evals

`python evals/run_evals.py` runs the 40 dataset intents plus 6 multi-turn, injection, Hinglish and not-on-the-menu cases of our own through the real API and LLM. It checks every cart and order against the raw dataset files. Full transcripts go to `evals/results.json`.

<!-- EVALS START -->
Run on 2026-12-26 against https://twiggy-genie-s0sr.onrender.com. 46 cases.

| Metric | Result |
| --- | --- |
| Task success | 46/46 (100%) |
| Constraint violations | 0 |
| Could not run (LLM or network error) | 0 |
| Tool calls per task, average | 2.4 |
| Genie reply time, median / slowest | 2.6s / 6.1s |
| LLM cost per task, average | $0.00257 |

Cases that did not pass:

- none
<!-- EVALS END -->

**One failure and what changed:** asked for a peach iced tea, Genie searched many times and then blamed the user's dairy allergy. The dataset has no drinks at all. The model only saw "0 results", so it guessed a reason. Now `search_restaurants` returns the true reason (`NOT_ON_TWIGGY`, `NOT_IN_CITY`, `CLOSED_NOW`, `BLOCKED_BY_PROFILE` or `OUTSIDE_FILTERS`), worked out by relaxing one rule at a time, and Genie is told every kind of dish Twiggy sells. We found this by hand and added it as eval case x5.

**A failure the evals caught:** in the first full run, 37 cases passed, 8 could not run because of a network drop, and case 29 ("chicken biryani for two" in Pune) failed. No open restaurant in Pune sells biryani. When the user said "pick whatever is closest", Genie asked again and suggested a biryani that isn't sold there. Now the prompt treats "you pick" as a choice, and code gives Genie only the dishes sold in the user's city. The table above is the rerun after this fix.

## Known limits

- Delivery time is measured from the city centre, because we do not geocode the typed address.
- `open_hours` is shown but `is_open` alone decides whether a restaurant takes orders, as the dataset README says.
- Rate limits are kept in memory, so they reset on restart.
- An outside assistant could call `place_order` without really asking its user. The server can require a valid preview, but it cannot see the conversation. In Genie, code checks the user's "yes".

## AI usage log

| Tool | Used for |
| --- | --- |
| Claude | Planning, writing the code, tests and docs, and fixing the bugs found in testing |

Done by hand: setup, deployment, and testing in the web app and MCP Inspector. That testing found the wrong "no drinks" reason, repeated suggestions of a declined dish, and suggestions of dishes the user is allergic to.
