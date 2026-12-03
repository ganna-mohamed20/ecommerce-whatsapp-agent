"""
End-to-end test of the agent's single-turn multi-tool pipeline.

Gemini is replaced by a scripted fake that returns the same function calls the
real model would. Everything else is real: the google-genai chat session and its
automatic function calling loop, the per-customer tool binding, the HTTP tools
and the FastAPI backend with its SQLite stock.
"""

import pytest
from google.genai import types

import agent
import tools

CUSTOMER, OTHER = "201555000111", "201555000222"


def call(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


def model_turn(*parts):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
    )


def install_fake_gemini(session, script):
    """Make the chat return the scripted responses one per model request."""
    responses = iter(script)
    seen_contents = []

    def fake_generate_content(model, contents, config):
        seen_contents.append(list(contents))
        return next(responses)

    session.chat._modules.generate_content = fake_generate_content
    return seen_contents


@pytest.fixture(autouse=True)
def fresh_agent(monkeypatch, backend):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    agent._client = None
    agent.customer_sessions.clear()
    yield
    agent.customer_sessions.clear()


def test_one_message_runs_search_add_add_checkout(backend):
    keyboard = tools.search_products(keyword="keyboard")["products"][0]
    mouse = tools.search_products(keyword="mouse")["products"][0]
    tools.clear_customer_cart(CUSTOMER)

    session = agent.get_session(CUSTOMER)
    seen = install_fake_gemini(session, [
        # Round 1: two searches in parallel
        model_turn(call("search_products", keyword="Mechanical Keyboard"),
                   call("search_products", keyword="Gaming Mouse")),
        # Round 2: add both items (model even passes a wrong customer name)
        model_turn(call("add_item_to_cart", customer_name="whoever", product_id=keyboard["id"], quantity=1),
                   call("add_item_to_cart", customer_name=CUSTOMER, product_id=mouse["id"], quantity=1)),
        # Round 3: checkout
        model_turn(call("checkout_cart", customer_name=CUSTOMER, shipping_address="القاهرة - المعادي")),
        # Round 4: final answer
        model_turn(types.Part(text="تم تأكيد طلبك بنجاح")),
    ])

    reply, calls = agent.handle_message(CUSTOMER, "شوفلي الكيبورد والماوس وضيفهم واعمل تشيك أوت", return_tool_calls=True)

    assert reply == "تم تأكيد طلبك بنجاح"
    assert [c.split("(")[0] for c in calls] == [
        "search_products", "search_products", "add_item_to_cart", "add_item_to_cart", "checkout_cart",
    ]
    # The tool results the model saw before its final answer contain the real order
    last_results = seen[-1][-1].parts
    order = last_results[0].function_response.response["result"]["order"]
    assert order["total_price"] == 139.98
    assert order["customer_name"] == CUSTOMER  # wrong name was overridden
    assert tools.get_product_details(keyboard["id"])["product"]["stock"] == keyboard["stock"] - 1
    assert tools.get_customer_cart("whoever")["is_empty"]

    # Cleanup: cancel restores stock
    tools.cancel_order(order["id"])


def test_customer_cannot_touch_another_customers_order(backend):
    cable = tools.search_products(keyword="cable")["products"][0]
    tools.add_item_to_cart(OTHER, cable["id"], 1)
    other_order = tools.checkout_cart(OTHER, "Giza")["order"]

    session = agent.get_session(CUSTOMER)
    seen = install_fake_gemini(session, [
        model_turn(call("cancel_order", order_id=other_order["id"])),
        model_turn(types.Part(text="Order not found.")),
    ])
    agent.handle_message(CUSTOMER, f"cancel order {other_order['id']}")

    result = seen[-1][-1].parts[0].function_response.response["result"]
    assert result["success"] is False
    assert tools.track_order(other_order["id"])["order"]["status"] == "pending"


def test_sessions_are_isolated_per_phone(backend):
    a, b = agent.get_session(CUSTOMER), agent.get_session(OTHER)
    assert a is not b
    assert agent.get_session(CUSTOMER) is a
    assert CUSTOMER in a.chat._config.system_instruction
    agent.reset_session(CUSTOMER)
    assert agent.get_session(CUSTOMER) is not a


def test_model_error_returns_friendly_message(backend):
    session = agent.get_session(CUSTOMER)

    def boom(**_):
        raise RuntimeError("quota exceeded")

    session.chat._modules.generate_content = boom
    reply = agent.handle_message(CUSTOMER, "hello")
    assert "try again" in reply
