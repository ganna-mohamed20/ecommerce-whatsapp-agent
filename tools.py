"""
Tools bridge between the Gemini agent and the FastAPI e-commerce backend.

Each public function below is one of the 10 required tools. Gemini reads the
type hints and docstrings to build the function-calling schema automatically,
so both are written for the model as much as for humans.

Design rules:
- Every tool calls the real backend over HTTP. Nothing is cached or invented.
- Tools never raise. On failure they return {"success": False, "error": "..."}
  so the agent can explain the problem to the customer (out of stock, empty
  cart, unknown order, backend down) instead of crashing the conversation.
"""

import os
from typing import Any, Optional

import requests
from dotenv import load_dotenv

load_dotenv()

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
REQUEST_TIMEOUT = float(os.getenv("BACKEND_TIMEOUT", "10"))


# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------

def _request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    """Send an HTTP request to the backend and normalise the result.

    Returns {"success": True, "data": <json>} on 2xx, otherwise
    {"success": False, "status_code": int, "error": str}.
    """
    url = f"{BACKEND_URL}{path}"
    try:
        response = requests.request(method, url, timeout=REQUEST_TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        return {
            "success": False,
            "error": f"Store backend is unreachable ({exc.__class__.__name__}). "
                     "Do not guess any product data; ask the customer to try again shortly.",
        }

    try:
        body = response.json()
    except ValueError:
        body = {"detail": response.text}

    if response.ok:
        return {"success": True, "data": body}

    detail = body.get("detail", body) if isinstance(body, dict) else body
    return {"success": False, "status_code": response.status_code, "error": str(detail)}


# ---------------------------------------------------------------------------
# 01 - Categories
# ---------------------------------------------------------------------------

def list_categories() -> dict:
    """List all product categories available in the store.

    Use this when the customer asks what the store sells, which sections exist,
    or before filtering products by category.

    Returns:
        dict: {"success": bool, "categories": [{"id", "name", "description"}]}
              or {"success": False, "error": str}.
    """
    result = _request("GET", "/categories")
    if not result["success"]:
        return result
    return {"success": True, "count": len(result["data"]), "categories": result["data"]}


# ---------------------------------------------------------------------------
# 02 - Product search
# ---------------------------------------------------------------------------

def _search(keyword: Optional[str], category_id: Optional[int], in_stock_only: bool) -> dict:
    params: dict[str, Any] = {"in_stock_only": in_stock_only, "limit": 50}
    if keyword:
        params["search"] = keyword
    if category_id is not None:
        params["category_id"] = category_id
    return _request("GET", "/products", params=params)


def search_products(
    keyword: Optional[str] = None,
    category_id: Optional[int] = None,
    in_stock_only: bool = False,
) -> dict:
    """Search the store catalogue by product name and/or category.

    Always call this before quoting any price or stock level. Use a short
    English keyword taken from the product name (for example "keyboard",
    "mouse", "headphones"), even if the customer wrote in Arabic.

    Args:
        keyword: Part of the product name to search for. Case-insensitive.
            Leave empty to list every product (optionally within a category).
        category_id: Restrict results to one category id from list_categories.
        in_stock_only: If true, return only products with stock greater than 0.

    Returns:
        dict: {"success": bool, "count": int, "products": [{"id", "name",
              "description", "price", "stock", "category_id"}]}
              or {"success": False, "error": str}.
    """
    result = _search(keyword, category_id, in_stock_only)
    if not result["success"]:
        return result
    products = result["data"]

    # Multi-word fallback: "keyboard mechanical" should still find
    # "Mechanical Keyboard". Match products containing every word.
    if not products and keyword and len(keyword.split()) > 1:
        words = [w.lower() for w in keyword.split()]
        broad = _search(None, category_id, in_stock_only)
        if not broad["success"]:
            return broad
        products = [p for p in broad["data"] if all(w in p["name"].lower() for w in words)]
        if not products:  # loosen to any word
            products = [p for p in broad["data"] if any(w in p["name"].lower() for w in words)]

    return {"success": True, "count": len(products), "products": products}


# ---------------------------------------------------------------------------
# 03 - Product details
# ---------------------------------------------------------------------------

def get_product_details(product_id: int) -> dict:
    """Get the full, live details of one product: name, description, price and current stock.

    Args:
        product_id: The numeric product id (from search_products results).

    Returns:
        dict: {"success": True, "product": {...}, "in_stock": bool}
              or {"success": False, "error": str} if the product does not exist.
    """
    result = _request("GET", f"/products/{product_id}")
    if not result["success"]:
        return result
    product = result["data"]
    return {"success": True, "product": product, "in_stock": product["stock"] > 0}


# ---------------------------------------------------------------------------
# 04-07 - Cart
# ---------------------------------------------------------------------------

def get_customer_cart(customer_name: str) -> dict:
    """Show the customer's current shopping cart with line items and totals.

    Each line item has an "id" (the cart line id needed by remove_cart_item),
    product name, unit price, quantity and subtotal.

    Args:
        customer_name: The customer's WhatsApp ID (phone number). Always pass
            the customer ID given in the system instructions.

    Returns:
        dict: {"success": True, "customer_name", "items": [...],
              "total_items": int, "total_price": float, "is_empty": bool}.
    """
    result = _request("GET", f"/cart/{customer_name}")
    if not result["success"]:
        return result
    cart = result["data"]
    return {"success": True, **cart, "is_empty": len(cart["items"]) == 0}


def add_item_to_cart(customer_name: str, product_id: int, quantity: int = 1) -> dict:
    """Add a quantity of a product to the customer's cart.

    The backend checks that the product exists and that enough stock is
    available (including what is already in the cart). If it fails, tell the
    customer the reason and the available stock.

    Args:
        customer_name: The customer's WhatsApp ID (phone number).
        product_id: The numeric product id to add.
        quantity: How many units to add. Must be 1 or more. Defaults to 1.

    Returns:
        dict: {"success": True, "cart_item": {"id", "product_name",
              "unit_price", "quantity", "subtotal"}}
              or {"success": False, "error": str}.
    """
    if quantity < 1:
        return {"success": False, "error": "Quantity must be at least 1."}
    payload = {"customer_name": customer_name, "product_id": product_id, "quantity": quantity}
    result = _request("POST", "/cart/items", json=payload)
    if not result["success"]:
        return result
    return {"success": True, "cart_item": result["data"]}


def remove_cart_item(item_id: int) -> dict:
    """Remove one line item from the cart using its cart line id.

    The cart line id is the "id" field of an item returned by
    get_customer_cart. It is NOT the product id.

    Args:
        item_id: The cart line id to delete.

    Returns:
        dict: {"success": True, "message": str} or {"success": False, "error": str}.
    """
    result = _request("DELETE", f"/cart/items/{item_id}")
    if not result["success"]:
        return result
    return {"success": True, "message": result["data"].get("message", "Item removed from cart")}


def clear_customer_cart(customer_name: str) -> dict:
    """Empty the customer's entire cart so they can start over.

    Args:
        customer_name: The customer's WhatsApp ID (phone number).

    Returns:
        dict: {"success": True, "message": str} or {"success": False, "error": str}.
    """
    result = _request("DELETE", f"/cart/{customer_name}")
    if not result["success"]:
        return result
    return {"success": True, "message": result["data"].get("message", "Cart cleared")}


# ---------------------------------------------------------------------------
# 08-10 - Orders
# ---------------------------------------------------------------------------

def checkout_cart(customer_name: str, shipping_address: str) -> dict:
    """Place an order from everything in the customer's cart.

    This confirms the purchase, permanently deducts stock, empties the cart and
    returns a new order number. Only call it after the customer has clearly
    asked to check out / confirm the order and has given a shipping address.

    Args:
        customer_name: The customer's WhatsApp ID (phone number).
        shipping_address: Full delivery address, for example "Cairo - Maadi".

    Returns:
        dict: {"success": True, "order": {"id", "total_price", "status",
              "shipping_address", "items": [...]}}
              or {"success": False, "error": str} (e.g. empty cart, not enough stock).
    """
    if not shipping_address or not shipping_address.strip():
        return {"success": False, "error": "A shipping address is required before checkout."}
    payload = {
        "customer_name": customer_name,
        "customer_phone": customer_name,
        "shipping_address": shipping_address.strip(),
    }
    result = _request("POST", "/orders/checkout", json=payload)
    if not result["success"]:
        return result
    return {"success": True, "order": result["data"]}


def track_order(order_id: int) -> dict:
    """Look up the live status and contents of an order by its order number.

    Args:
        order_id: The numeric order number (e.g. 104 for order #104).

    Returns:
        dict: {"success": True, "order": {"id", "status", "total_price",
              "shipping_address", "items": [...]}}
              or {"success": False, "error": str} if not found.
    """
    result = _request("GET", f"/orders/{order_id}")
    if not result["success"]:
        return result
    return {"success": True, "order": result["data"]}


def cancel_order(order_id: int) -> dict:
    """Cancel an order and automatically return its quantities to stock.

    Only call this when the customer explicitly asks to cancel a specific order.
    Cancelling an order that is already cancelled has no further effect.

    Args:
        order_id: The numeric order number to cancel.

    Returns:
        dict: {"success": True, "order": {...status: "cancelled"...}}
              or {"success": False, "error": str}.
    """
    current = _request("GET", f"/orders/{order_id}")
    if not current["success"]:
        return current
    if current["data"]["status"] == "cancelled":
        return {"success": False, "error": f"Order #{order_id} is already cancelled."}

    result = _request("PUT", f"/orders/{order_id}/cancel")
    if not result["success"]:
        return result
    return {"success": True, "order": result["data"], "message": "Order cancelled and stock restored."}


ALL_TOOLS = [
    list_categories,
    search_products,
    get_product_details,
    get_customer_cart,
    add_item_to_cart,
    remove_cart_item,
    clear_customer_cart,
    checkout_cart,
    track_order,
    cancel_order,
]
