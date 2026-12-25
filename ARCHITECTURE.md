# Architecture

```mermaid
flowchart LR
  Browser["Genie web app"] -->|"REST + SSE"| API["/api"]
  Client["Cursor, Claude Desktop, Inspector"] -->|"Streamable HTTP + bearer token"| MCP["/mcp (8 tools)"]
  API -->|"chat message"| Agent["Genie agent"]
  Agent <-->|"tool calls"| LLM["LLM (OpenAI-compatible API)"]
  Agent -->|"same token, over HTTP"| MCP
  API --> S["services.py: all ordering rules"]
  MCP --> S
  S --> G["guardrails.py"]
  S --> DB[("Postgres")]
  Sim["Simulator"] --> DB
```

## Files

| File | Job |
| --- | --- |
| `app/services.py` | Search, cart, preview, place, track, cancel. Every rule is here |
| `app/guardrails.py` | Diet and allergen checks, and reading limits and "yes" from text |
| `app/mcp_server.py` | The 8 MCP tools, thin wrappers over services |
| `app/agent.py` | Genie: prompt, LLM loop, conversation state |
| `app/api.py` | REST routes, login, SSE streams |
| `app/simulator.py` | Moves orders through their states |
| `app/db.py`, `seed.py`, `security.py`, `config.py` | Tables, dataset loading, passwords and tokens, settings |

## Data model

- **users**: login, address, city, diet, allergens, budget
- **restaurants** 1 to many **dishes**: from the dataset, ids unchanged
- **cart_items**: (user, dish) is the key, so each user has exactly one cart
- **confirmations**: user, hash of the cart, total, expiry, used time
- **orders**: a snapshot of items and prices, status and history. `confirmation_id` is unique
- **chats**: Genie's recent messages, last options shown, limits stated in chat, pending confirmation

## Why the confirmation id lives in code

A prompt can be argued with; a database check cannot. `preview_order` stores a random id with the user, a hash of the cart and an expiry. `place_order` refuses unless the id exists, belongs to this user, is unused and unexpired, and the cart still has the same hash. It then marks the id used in a single `UPDATE ... WHERE used_at IS NULL`, so two requests at once cannot both order.

Above ₹2,000 the first call uses up the id and returns a second one instead of an order.

In Genie the LLM is not given `place_order` at all. Code places the order only when the previous message was a preview and the user's reply is a clear yes. "Yes but make it two" is treated as an edit.

## How Genie decides to ask or act

It acts on any real preference (dish, cuisine, taste, budget), because the preview is already a chance to change things. It asks one question when there is nothing to go on, or when the message points at something that is not there ("make it two" with an empty cart). The model makes this choice from the prompt, and each turn it gets the actual cart and last options as context.

## Guardrails

| Risk | What stops it |
| --- | --- |
| Allergen or diet | `why_unsafe` runs in search, menu, add, preview and place. Dish names are also scanned, in case an allergen list is incomplete |
| "No peanuts" said only in chat | Code reads it from the message and adds it to every tool call |
| Budget said in chat | Code caps the search price and the preview total |
| Prompt injection in descriptions | Tools never return descriptions, so no model sees them |
| Another user's data | The user comes only from the token, never from a tool argument |

## Trade-offs

- **One service instead of three.** Simpler to deploy and debug. Genie still talks to MCP over HTTP, so it could be split later.
- **Our own signed tokens instead of OAuth.** Works with every client that can send a header. Hosted assistants that require an OAuth login would need more work.
- **Tokens cannot be revoked** before they expire. A real product would store them.
- **Regex for chat limits.** Predictable and testable, but it misses unusual wording. The prompt is the second layer, and profile rules always apply.
- **Orders advance from timestamps**, so a sleeping free server catches up when it wakes.
