# Twiggy Genie

Order food from any AI assistant over MCP, or from Genie, Twiggy's own web chat. Built for India AI Open 2026, Round 2 (AI Engineer, Build).

- **Live app:** TODO
- **MCP endpoint:** TODO/mcp
- **Test login:** TODO (create a demo account on the live app and put it here)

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

Get a test token for a fresh user:

```bash
curl -X POST http://localhost:8000/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Or log in to the web app, open **Profile** and choose **Copy a 30-day token**.

**MCP Inspector:** run `npx @modelcontextprotocol/inspector`, choose *Streamable HTTP*, enter the `/mcp` URL and add the header `Authorization: Bearer <token>`.

**Cursor** (`.cursor/mcp.json`):

```json
{"mcpServers": {"twiggy": {"url": "https://YOUR-APP/mcp", "headers": {"Authorization": "Bearer YOUR_TOKEN"}}}}
```

**Claude Desktop** (`claude_desktop_config.json`, needs Node):

```json
{"mcpServers": {"twiggy": {"command": "npx", "args": ["-y", "mcp-remote", "https://YOUR-APP/mcp", "--header", "Authorization:${AUTH}"], "env": {"AUTH": "Bearer YOUR_TOKEN"}}}}
```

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

`python evals/run_evals.py` runs the 40 dataset intents plus 4 multi-turn, injection and Hinglish cases of our own through the real API and LLM. It checks every cart and order against the raw dataset files. Full transcripts go to `evals/results.json`.

<!-- EVALS START -->
Not run yet.
<!-- EVALS END -->

**One failure and what changed:** Asked for a peach iced tea, Genie searched many times and then blamed the user's dairy allergy. The dataset has no drinks: the model only saw "0 results" and guessed a reason. Search now returns the true reason, and Genie is told every kind of dish Twiggy sells. Found by hand, then added as eval case x5

## Known limits

- Delivery time is measured from the city centre, because we do not geocode the typed address.
- `open_hours` is shown but `is_open` alone decides whether a restaurant takes orders, as the dataset README says.
- Rate limits are kept in memory, so they reset on restart.
- An outside assistant could call `place_order` without really asking its user. The server can require a valid preview, but it cannot see the conversation. In Genie, code checks the user's "yes".

## AI usage log

| Tool | Used for |
| --- | --- |
| Claude | Design discussion, first version of the code, tests and docs |
| TODO | Add everything else you used, and what you changed yourself |
