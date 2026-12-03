"""
The agent's reasoning layer: Gemini 2.5 + automatic multi-tool calling + per-customer sessions.

How one WhatsApp message is handled:
1. The bot calls `handle_message(phone, text)`.
2. We fetch (or create) that phone's chat session from `customer_sessions[phone]`.
   Each session has its own Gemini chat history and its own copy of the tools,
   bound to that phone number so it can only touch its own cart and orders.
3. `chat.send_message(text)` runs Gemini's Automatic Function Calling loop:
   the model may request several tools (in parallel or one after another),
   the SDK executes the Python functions, feeds results back, and repeats
   until the model writes a final text answer - all in a single turn.
"""

import functools
import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Callable

from dotenv import load_dotenv
from google import genai
from google.genai import types

import tools

load_dotenv()

logger = logging.getLogger("agent")

MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MAX_TOOL_CALLS_PER_TURN = int(os.getenv("MAX_TOOL_CALLS_PER_TURN", "20"))

SYSTEM_PROMPT = """You are the WhatsApp sales assistant for an online electronics store.
You serve exactly one customer in this chat. Their customer ID is: {customer_id}

TOOLS AND TRUTH (zero hallucination)
- Never state a price, stock quantity, product, order status or total that you did not get
  from a tool result in this conversation. If you have not checked, call a tool first.
- Re-check live data with tools instead of trusting older messages; stock changes.
- If a tool returns success=false, explain the reason plainly. Never pretend an action worked.
- For any tool that takes customer_name, always pass "{customer_id}".
- Prices are in EGP. Show them exactly as returned, e.g. *89.99 EGP*.

MULTI-STEP REQUESTS
- A single message may contain several requests (check availability, add to cart, checkout,
  track, cancel). Handle ALL of them in this one turn by calling every tool needed, in order.
  Do not ask the customer to split their message.
- Search with short English keywords from product names ("keyboard", "mouse",
  "headphones", "speaker"), even when the customer writes in Arabic.
- To add an item you need its product_id: search first, then add_item_to_cart.
- If the customer wants to check out, add the requested items first, then call checkout_cart.
  If no shipping address was given, ask for it instead of checking out.
- To remove one item, call get_customer_cart to find the cart line "id", then remove_cart_item.
- Only cancel or clear when the customer clearly asks for it.

EDGE CASES
- Out of stock (stock 0) or not enough stock: say so, give the available quantity, do not add
  it, and suggest an in-stock alternative from the same category if one exists. Still complete
  the other parts of the request that are possible.
- Empty cart at checkout: tell the customer and offer to add products.
- Ambiguous product (several matches): list the matches with prices and ask which one.
- Product not found: say the store does not carry it and offer list_categories.

STYLE
- Reply in the same language the customer used (Egyptian/Arabic or English).
- WhatsApp formatting: *bold* for product names, prices, totals and order numbers.
  No markdown headers, no tables, at most one emoji.
- Be short and clear: one combined reply that summarises every action you took.
"""


# ---------------------------------------------------------------------------
# Per-customer tool binding (session isolation at the tool level)
# ---------------------------------------------------------------------------

def _bind_tools(customer_id: str) -> list[Callable]:
    """Return copies of the 10 tools locked to one customer.

    functools.wraps keeps each tool's name, docstring and signature, so Gemini
    sees the exact same schema. Inside, we force customer_name to the session's
    phone number and verify that cart lines and orders belong to this customer.
    That way one WhatsApp user can never read or change another user's data,
    even if the model passes a wrong ID.
    """

    def scoped(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            kwargs["customer_name"] = customer_id
            return fn(*args, **kwargs)
        return wrapper

    def owned_cart_item(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(item_id: int):
            cart = tools.get_customer_cart(customer_id)
            if not cart.get("success"):
                return cart
            if all(item["id"] != item_id for item in cart["items"]):
                return {"success": False,
                        "error": f"Cart line {item_id} is not in this customer's cart. "
                                 "Call get_customer_cart to see the valid line ids."}
            return fn(item_id)
        return wrapper

    def owned_order(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(order_id: int):
            order = tools.track_order(order_id)
            if not order.get("success"):
                return order
            if order["order"]["customer_name"] != customer_id:
                return {"success": False, "error": f"Order #{order_id} was not found for this customer."}
            return order if fn is tools.track_order else fn(order_id)
        return wrapper

    return [
        tools.list_categories,
        tools.search_products,
        tools.get_product_details,
        scoped(tools.get_customer_cart),
        scoped(tools.add_item_to_cart),
        owned_cart_item(tools.remove_cart_item),
        scoped(tools.clear_customer_cart),
        scoped(tools.checkout_cart),
        owned_order(tools.track_order),
        owned_order(tools.cancel_order),
    ]


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

@dataclass
class CustomerSession:
    customer_id: str
    chat: "genai.chats.Chat"
    lock: threading.Lock = field(default_factory=threading.Lock)


_client: genai.Client | None = None
customer_sessions: dict[str, CustomerSession] = {}
_sessions_lock = threading.Lock()


def get_client() -> genai.Client:
    """Create the Gemini client once. v1beta is required for function calling."""
    global _client
    if _client is None:
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is missing. Copy .env.example to .env and set it.")
        _client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    return _client


def _new_session(customer_id: str) -> CustomerSession:
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT.format(customer_id=customer_id),
        tools=_bind_tools(customer_id),
        temperature=0.2,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(
            maximum_remote_calls=MAX_TOOL_CALLS_PER_TURN,
        ),
    )
    chat = get_client().chats.create(model=MODEL_NAME, config=config)
    return CustomerSession(customer_id=customer_id, chat=chat)


def get_session(customer_id: str) -> CustomerSession:
    """Return the session for this phone number, creating it on first contact."""
    with _sessions_lock:
        if customer_id not in customer_sessions:
            customer_sessions[customer_id] = _new_session(customer_id)
            logger.info("New session for %s", customer_id)
        return customer_sessions[customer_id]


def reset_session(customer_id: str) -> None:
    """Forget the chat history for this customer (cart and orders stay in the database)."""
    with _sessions_lock:
        customer_sessions.pop(customer_id, None)


def _tool_calls_in_last_turn(chat) -> list[str]:
    """Names and args of the tools Gemini called while answering the last message."""
    calls = []
    for content in reversed(chat.get_history(curated=False)):
        if content.role == "user" and any(p.text for p in content.parts or []):
            break
        for part in content.parts or []:
            if part.function_call:
                args = ", ".join(f"{k}={v!r}" for k, v in (part.function_call.args or {}).items())
                calls.append(f"{part.function_call.name}({args})")
    return list(reversed(calls))


def handle_message(customer_id: str, text: str, return_tool_calls: bool = False):
    """Process one customer message and return the agent's reply.

    Messages from the same customer are processed one at a time (per-session
    lock) so their history and cart stay consistent; different customers run
    in parallel.

    Args:
        customer_id: WhatsApp phone number, used as session key and cart owner.
        text: The customer's message.
        return_tool_calls: If true, return (reply, [tool calls]) for debugging.
    """
    session = get_session(customer_id)
    with session.lock:
        try:
            response = session.chat.send_message(text)
            reply = (response.text or "").strip()
        except Exception as exc:  # network / quota / model errors
            logger.exception("Gemini error for %s", customer_id)
            reply = ("Sorry, I'm having a technical problem right now. Please try again in a minute.\n"
                     "عذراً، في مشكلة تقنية حالياً. حاول تاني بعد دقيقة.")
            calls = []
            return (reply, calls) if return_tool_calls else reply

        if not reply:
            reply = "Sorry, I didn't get that. Could you rephrase? / ممكن توضح طلبك؟"
        calls = _tool_calls_in_last_turn(session.chat)
        for call in calls:
            logger.info("[%s] tool -> %s", customer_id, call)
    return (reply, calls) if return_tool_calls else reply
