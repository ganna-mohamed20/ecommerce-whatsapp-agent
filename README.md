# Autonomous WhatsApp AI Agent for E-Commerce

CodeMZ Internships — AI Agents Development with Python — Capstone Project

A WhatsApp sales agent for an electronics store, built with **Gemini 2.5** and connected to a **FastAPI + SQLite** store backend. Customers chat in Arabic or English. The agent can check stock, manage the cart, check out, track orders and cancel them. It handles **several requests in one message** by calling multiple tools in a single turn. Every price and stock number it states comes from a live backend call.

**Author:** Ganna Mohamed (24102639). **GitHub:** [ganna-mohamed20](https://github.com/ganna-mohamed20)

---

## Architecture

```
WhatsApp user
     │  text message
     ▼
┌─────────────┐   phone, text   ┌──────────────────┐   function calls   ┌─────────────┐   HTTP   ┌────────────────┐
│ 01 INGRESS  │ ──────────────▶ │ 02 REASONER      │ ─────────────────▶ │ 03 TOOLS    │ ───────▶ │ 04 BACKEND     │
│ bot.py      │                 │ agent.py         │ ◀───────────────── │ tools.py    │ ◀─────── │ FastAPI+SQLite │
│ neonize     │ ◀────────────── │ Gemini 2.5 + AFC │   JSON results     │ 10 functions│   JSON   │ backend/       │
└─────────────┘   final reply   └──────────────────┘                    └─────────────┘          └────────────────┘
                                 sessions[phone]
```

| Layer | File | Responsibility |
|---|---|---|
| Ingress | `bot.py` | Connects to WhatsApp with neonize (QR login), filters private text messages, and routes each one to the agent using the sender's phone number. A thread pool lets customers be served in parallel. |
| Reasoner | `agent.py` | One Gemini chat session per phone number (`customer_sessions[phone]`). Uses Automatic Function Calling, so the model can call many tools before it replies. |
| Tools | `tools.py` | The 10 required tools. Each one has type hints and a docstring, which Gemini turns into the function schema. Each one calls the real backend. |
| Backend | `backend/` | The provided FastAPI store: categories, products, cart, checkout with stock deduction, and cancellation with stock restore. |

### How multi-tool calling works in one turn

`chat.send_message(text)` runs the google-genai Automatic Function Calling (AFC) loop:

1. Gemini receives the message and the 10 tool schemas. It replies with one or more `function_call`s, which can be parallel (for example, two searches at once).
2. The SDK runs those Python functions and sends their results back to Gemini.
3. Gemini decides on the next calls based on those results (for example, add to cart using the `product_id` it just found), and this repeats.
4. When nothing more is needed, Gemini writes one combined reply.

Example: *"Check if the mechanical keyboard and gaming mouse are available, add one of each, and check out to Cairo - Maadi."*

```
[tool 1] search_products(keyword='Mechanical Keyboard')
[tool 2] search_products(keyword='Gaming Mouse')
[tool 3] add_item_to_cart(customer_name='2010…', product_id=1, quantity=1)
[tool 4] add_item_to_cart(customer_name='2010…', product_id=2, quantity=1)
[tool 5] checkout_cart(customer_name='2010…', shipping_address='القاهرة - المعادي')
Agent: Both are in stock: *Mechanical Keyboard* (*89.99 EGP*) and *Wireless Gaming Mouse* (*49.99 EGP*).
       Your order *#1* is confirmed, total *139.98 EGP*, shipping to *القاهرة - المعادي*.
```

The limit is `MAX_TOOL_CALLS_PER_TURN` (default 20 model rounds per message).

---

## The 10 tools

| # | Tool | Endpoint | Parameters | Purpose |
|---|---|---|---|---|
| 01 | `list_categories()` | `GET /categories` | none | List all store categories |
| 02 | `search_products()` | `GET /products` | `keyword: str`, `category_id: int`, `in_stock_only: bool` (all optional) | Search by name and/or category, optionally only in-stock items |
| 03 | `get_product_details()` | `GET /products/{id}` | `product_id: int` | Live price, description and stock |
| 04 | `get_customer_cart()` | `GET /cart/{name}` | `customer_name: str` | Cart lines and total |
| 05 | `add_item_to_cart()` | `POST /cart/items` | `customer_name: str`, `product_id: int`, `quantity: int = 1` | Add to cart (backend checks stock) |
| 06 | `remove_cart_item()` | `DELETE /cart/items/{id}` | `item_id: int` | Remove one cart line |
| 07 | `clear_customer_cart()` | `DELETE /cart/{name}` | `customer_name: str` | Empty the cart |
| 08 | `checkout_cart()` | `POST /orders/checkout` | `customer_name: str`, `shipping_address: str` | Place the order, deduct stock, return order number |
| 09 | `track_order()` | `GET /orders/{id}` | `order_id: int` | Order status and items |
| 10 | `cancel_order()` | `PUT /orders/{id}/cancel` | `order_id: int` | Cancel the order and return stock |

Every tool returns a dict and never raises. On failure it returns `{"success": false, "error": "..."}`, for example when stock is too low, the cart is empty, the order is unknown, or the backend is down. The agent then explains the problem to the customer.

`search_products` also handles reordered or partial wording. If `"keyboard mechanical"` returns nothing, it matches products whose names contain all of the words, and then any of them.

---

## Engineering rules (governance)

| Rule | Implementation |
|---|---|
| **v1beta API** | `genai.Client(api_key=..., http_options={"api_version": "v1beta"})` in `agent.get_client()` |
| **Zero hallucination** | The system prompt forbids stating any price, stock, total or status that did not come from a tool result in this conversation, and asks the model to re-check instead of trusting old messages. Tool errors are reported as errors, never as success. |
| **Session isolation per phone** | `customer_sessions[phone]` holds a separate Gemini chat and history for each customer. Isolation is also enforced in code: each session gets its own copy of the tools, bound to its phone number. `customer_name` is always overridden with the session's number, and `remove_cart_item`, `track_order` and `cancel_order` first check that the cart line or order belongs to that customer. One customer can't read or change another customer's cart or orders, even if the model passes a wrong ID. |
| **Language and formatting** | The agent replies in the customer's language (Arabic or English) and uses WhatsApp `*bold*` for products, prices, totals and order numbers, with at most one emoji. `bot.py` also converts any leftover Markdown (`**x**`, `#` headers) to WhatsApp style. |
| **Edge cases** | Out-of-stock items: say so, give the available quantity, suggest an in-stock alternative, and still finish the rest of the request. Empty cart at checkout: say so and offer to add products. No address: ask for it. Ambiguous product: list the matches. Gemini or network errors: send a friendly bilingual message instead of crashing. |
| **Concurrency** | Messages from the same phone are processed in order (per-session lock). Different customers run in parallel (thread pool). |

---

## Project layout

```
ecommerce-whatsapp-agent/
├── backend/                 # Provided FastAPI store server
│   ├── main.py              # Endpoints: Categories, Products, Cart, Checkout, Orders
│   ├── models.py            # SQLAlchemy tables
│   ├── database.py          # SQLite connection
│   ├── schemas.py           # Pydantic validation models
│   └── seed_data.py         # Seeds 3 categories + 7 products (creates ecommerce.db)
├── tools.py                 # The 10 tools (type hints + docstrings)
├── agent.py                 # Gemini agent, system prompt, per-customer sessions
├── bot.py                   # Live WhatsApp bot (neonize, QR login)
├── simulate_chat.py         # Terminal simulator to test without a phone
├── tests/                   # Pytest: tools + full multi-tool turn
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

**Change to the provided backend:** the spec requires `checkout_cart(customer_name, shipping_address)`, but the starter's checkout had no address field. I added an optional `shipping_address` to the `Order` model, the `CheckoutRequest` and `OrderResponse` schemas, and the checkout/order responses. `database.py` also accepts an `ECOMMERCE_DB_PATH` environment variable so tests can use a throwaway database. Nothing else changed.

---

## Setup

**Requirements:** Python 3.10+, a Gemini API key ([Google AI Studio](https://aistudio.google.com/apikey)), and a WhatsApp account on a phone (only for the live bot).

```bash
# 1. Clone and enter the project
git clone https://github.com/ganna-mohamed20/ecommerce-whatsapp-agent.git
cd ecommerce-whatsapp-agent

# 2. Virtual environment
python -m venv venv
# Windows:  venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

# 3. Dependencies
pip install -r requirements.txt

# 4. Environment variables
cp .env.example .env        # Windows: copy .env.example .env
# then open .env and set GEMINI_API_KEY
```

## Running

You need two terminals, both with the virtual environment activated.

**Terminal 1: store backend**

```bash
cd backend
python seed_data.py          # first time only: creates ecommerce.db with products
uvicorn main:app --reload    # http://127.0.0.1:8000  (Swagger UI at /docs)
```

**Terminal 2: choose one of the following**

```bash
# A) Terminal simulator (no phone needed)
python simulate_chat.py                 # interactive chat
python simulate_chat.py --demo          # scripted multi-tool scenario
python simulate_chat.py --phone 201112223334

# B) Live WhatsApp bot
python bot.py
```

### Simulator commands

| Command | Effect |
|---|---|
| `/phone <number>` | Switch to another customer, which shows that carts are isolated |
| `/cart` | Print the real cart straight from the backend |
| `/reset` | Clear this customer's chat history (the cart and orders stay in the database) |
| `/tools` | Turn the per-turn tool-call trace on or off |
| `/quit` | Exit |

### Live WhatsApp bot

1. Run `python bot.py`. A QR code appears in the terminal.
2. On the phone that will act as the store number, open WhatsApp → **Settings → Linked devices → Link a device** and scan the code.
3. From a **different** phone, send a message to that number. The bot replies to private chats and ignores groups, broadcasts and its own messages.
4. The login is saved in `whatsapp_session.sqlite3`, so later runs reconnect without a QR. Delete that file to link another number.
5. Optional: set `ALLOWED_NUMBERS` in `.env` (for example `201001234567`) so the bot only replies to your test phones.
6. Sending `/reset` (or `ابدأ من جديد`) on WhatsApp restarts that customer's conversation.

The terminal logs every message and the tool calls it triggered:

```
[201001234567] <- شوفلي الكيبورد والماوس وضيفهم للسلة واعمل تشيك أوت للمعادي
[201001234567] 5 tool call(s): search_products(...) | search_products(...) | add_item_to_cart(...) | add_item_to_cart(...) | checkout_cart(...)
```

---

## Tests

```bash
python -m pytest -q
```

The tests start a real backend on a temporary database. They don't need a Gemini key.

- `tests/test_tools.py` runs all 10 tools against the backend. It covers search with reordered words, `in_stock_only`, adding an out-of-stock item, checkout totals and stock deduction, cancel restoring stock with no double restock, checkout with an empty cart, removing and clearing cart lines, and the backend being down.
- `tests/test_agent_flow.py` runs the full multi-tool turn through the real google-genai AFC loop, with Gemini replaced by a scripted fake. It checks the order of the 5 calls, the database changes, that a wrong `customer_name` is overridden, that a customer can't cancel someone else's order, session isolation, and the friendly reply when the model errors.

---

## Demo scenarios (for the video)

1. **Multi-tool (Arabic):** `مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ؟ وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي.` Then show the stock dropping in Swagger at `GET /products`.
2. **Out of stock (English):** `Add the Bluetooth speaker and a USB-C cable to my cart.` The speaker has 0 stock, so the agent explains that and still adds the cable.
3. **Track and cancel:** `What's the status of order 1? Actually cancel it.` Then show the stock restored.
4. **Isolation:** in the simulator, `/phone 201999999999` then `/cart` shows an empty cart for the new customer.
5. **Empty-cart checkout:** `Checkout to Giza.` with an empty cart. The agent explains the cart is empty.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `GEMINI_API_KEY is missing` | Create `.env` from `.env.example` and set the key |
| Function calling errors from Google | Make sure `http_options={"api_version": "v1beta"}` is set (it already is in `agent.py`) and that `google-genai` is up to date |
| `Backend not reachable` | Start the backend first (`uvicorn main:app` inside `backend/`) and check `BACKEND_URL` |
| `429 RESOURCE_EXHAUSTED` | Free-tier quota reached. Wait a minute, or set `GEMINI_MODEL=gemini-2.5-flash-lite` |
| QR code not shown or expired | Stop the bot, delete `whatsapp_session.sqlite3`, and run again |
| Bot doesn't reply | Message from a different phone than the linked one. Check `ALLOWED_NUMBERS`, and check the terminal logs |
| Products start with wrong stock | Stop the backend, delete `backend/ecommerce.db`, run `python seed_data.py` again |
