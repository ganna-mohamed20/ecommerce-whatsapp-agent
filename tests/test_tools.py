"""Integration tests: every tool against the real backend (no Gemini needed)."""

import tools

ALICE, BOB = "201000000101", "201000000202"


def find(keyword):
    return tools.search_products(keyword=keyword)["products"][0]


def test_list_categories(backend):
    result = tools.list_categories()
    assert result["success"] and result["count"] == 3


def test_search_handles_reordered_words(backend):
    result = tools.search_products(keyword="Keyboard Mechanical")
    assert [p["name"] for p in result["products"]] == ["Mechanical Keyboard"]


def test_search_in_stock_only_hides_sold_out(backend):
    names = [p["name"] for p in tools.search_products(keyword="speaker", in_stock_only=True)["products"]]
    assert names == []


def test_product_details_and_missing_product(backend):
    keyboard = find("keyboard")
    details = tools.get_product_details(keyboard["id"])
    assert details["success"] and details["product"]["price"] == 89.99
    assert tools.get_product_details(9999)["success"] is False


def test_out_of_stock_add_is_rejected(backend):
    speaker = find("speaker")
    result = tools.add_item_to_cart(ALICE, speaker["id"], 1)
    assert result["success"] is False and "stock" in result["error"].lower()


def test_checkout_deducts_stock_and_cancel_restores_it(backend):
    keyboard, mouse = find("keyboard"), find("mouse")
    k0, m0 = keyboard["stock"], mouse["stock"]

    assert tools.add_item_to_cart(ALICE, keyboard["id"], 1)["success"]
    assert tools.add_item_to_cart(ALICE, mouse["id"], 1)["success"]
    order = tools.checkout_cart(ALICE, "Cairo - Maadi")
    assert order["success"]
    assert order["order"]["total_price"] == 139.98
    assert order["order"]["shipping_address"] == "Cairo - Maadi"
    assert tools.get_customer_cart(ALICE)["is_empty"]
    assert tools.get_product_details(keyboard["id"])["product"]["stock"] == k0 - 1

    order_id = order["order"]["id"]
    assert tools.track_order(order_id)["order"]["status"] == "pending"
    assert tools.cancel_order(order_id)["success"]
    assert tools.get_product_details(keyboard["id"])["product"]["stock"] == k0
    assert tools.get_product_details(mouse["id"])["product"]["stock"] == m0
    assert tools.cancel_order(order_id)["success"] is False  # no double restock


def test_empty_cart_checkout_fails(backend):
    tools.clear_customer_cart(BOB)
    result = tools.checkout_cart(BOB, "Alexandria")
    assert result["success"] is False and "empty" in result["error"].lower()


def test_remove_and_clear_cart(backend):
    cable, stand = find("cable"), find("stand")
    tools.add_item_to_cart(BOB, cable["id"], 2)
    tools.add_item_to_cart(BOB, stand["id"], 1)
    cart = tools.get_customer_cart(BOB)
    assert cart["total_items"] == 3

    line = next(i for i in cart["items"] if i["product_id"] == cable["id"])
    assert tools.remove_cart_item(line["id"])["success"]
    assert tools.get_customer_cart(BOB)["total_items"] == 1
    assert tools.clear_customer_cart(BOB)["success"]
    assert tools.get_customer_cart(BOB)["is_empty"]


def test_backend_down_returns_error_not_exception(backend, monkeypatch):
    monkeypatch.setattr(tools, "BACKEND_URL", "http://127.0.0.1:1")
    result = tools.search_products(keyword="mouse")
    assert result["success"] is False and "unreachable" in result["error"]
