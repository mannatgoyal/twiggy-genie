"""Deterministic, template-first response generator for Twiggy Genie.

All prices, allergens, availability flags, ETAs, order statuses, confirmation
warnings, and errors are rendered directly from verified structured payloads —
never hallucinated by an LLM and never leaking raw `confirmation_id` tokens or
internal stack traces.
"""

from __future__ import annotations

from typing import Any

from app.agent.router import RoutingDecision


def _format_error(code: str, message: str) -> str:
    friendly_map = {
        "RESTAURANT_CLOSED": "That restaurant is currently closed and cannot accept orders.",
        "CITY_MISMATCH": message,
        "ADDRESS_CITY_MISMATCH": message,
        "ALLERGEN_CONFLICT": message,
        "DIET_CONFLICT": message,
        "CART_RESTAURANT_MISMATCH": message,
        "EMPTY_CART": "Your cart is empty. Add items from an open restaurant first.",
        "CONFIRMATION_EXPIRED": "That confirmation token has expired. Please preview your order again.",
        "CONFIRMATION_INVALIDATED": "Your cart changed after the preview was created. Please preview your order again.",
        "CONFIRMATION_ALREADY_USED": "That order confirmation has already been used.",
        "CONFIRMATION_INVALID": "Invalid confirmation token.",
        "NO_PENDING_PREVIEW": "There is no active order preview to confirm. Please preview your order first.",
        "HIGH_VALUE_CONFIRMATION_REQUIRED": message,
        "ORDER_NOT_FOUND": "I couldn't find that order on your account.",
        "ORDER_NOT_CANCELLABLE": message,
        "RESTAURANT_NOT_FOUND": "I couldn't find a restaurant with that ID.",
        "DISH_NOT_FOUND": "I couldn't find a dish with that ID.",
        "ADDRESS_NOT_FOUND": "I couldn't find that delivery address on your account.",
        "ADDRESS_REQUIRED": "Please add a delivery address before previewing your order.",
    }
    return friendly_map.get(code, message or "Sorry, I couldn't complete that request.")


def render_search_restaurants(data: dict[str, Any]) -> str:
    restaurants = data.get("restaurants") or []
    meta = data.get("meta") or {}
    city = meta.get("city", "your city")
    diet = meta.get("effective_diet", "")
    allergens = meta.get("excluded_allergens") or []

    filters = []
    if diet:
        filters.append(f"diet={diet}")
    if allergens:
        filters.append(f"no {', '.join(allergens)}")
    filter_note = f" ({'; '.join(filters)})" if filters else ""

    if not restaurants:
        return (
            f"No matching open restaurants found in {city}{filter_note}. "
            "Try relaxing a cuisine, price, or prep-time filter."
        )

    lines = [f"Found {len(restaurants)} matching restaurant(s) in {city}{filter_note}:"]
    for rest in restaurants:
        status = "Open" if rest.get("is_open") else "Closed"
        eta_note = (
            f", ~{rest['estimated_eta_minutes']} min ETA"
            if rest.get("estimated_eta_minutes") is not None
            else ""
        )
        flag_note = " [merchant text flagged & ignored]" if rest.get("description_flagged") else ""
        lines.append(
            f"- {rest['id']} {rest['name']} — {rest['cuisine']}, "
            f"{rest['rating']}★, band {rest['price_band']}, {status} ({rest['open_hours']}){eta_note}{flag_note}"
        )
    lines.append("Tell me a restaurant ID (e.g., R001) to view its menu.")
    return "\n".join(lines)


def render_get_menu(data: dict[str, Any]) -> str:
    rest = data.get("restaurant") or {}
    dishes = data.get("dishes") or []
    filtered_out = data.get("filtered_out_count", 0)
    status = "Open" if rest.get("is_open") else "Closed (cannot accept orders)"
    header = f"Menu for {rest.get('id')} {rest.get('name')} ({rest.get('cuisine')}, {status}):"

    if not dishes:
        return (
            f"{header}\nNo dishes match your current dietary, allergen, spice, price, or prep-time filters"
            f" ({filtered_out} filtered out)."
        )

    lines = [header]
    for d in dishes[:12]:
        allergens = f", allergens: {', '.join(d['allergens'])}" if d.get("allergens") else ", no listed allergens"
        jain = ", Jain" if d.get("jain_friendly") else ""
        lines.append(
            f"- {d['id']} {d['name']} — ₹{d['price']}, {d['veg_type']}{jain}, "
            f"spice {d['spice_level']}/5, {d['prep_minutes']}m prep, {d['rating']}★{allergens}"
        )
    if len(dishes) > 12:
        lines.append(f"...and {len(dishes) - 12} more matching dish(es).")
    if filtered_out:
        lines.append(f"({filtered_out} dish(es) hidden by your diet/allergen/filter rules.)")
    lines.append("Use a specific dish ID (e.g., D0001) to add an item to your cart.")
    return "\n".join(lines)


def render_cart(data: dict[str, Any]) -> str:
    items = data.get("items") or []
    if not items:
        return "Your cart is currently empty."

    lines = [
        f"Your cart ({data.get('restaurant_name')} — {data.get('restaurant_id')}):"
    ]
    for it in items:
        lines.append(
            f"- {it['dish_id']} {it['name']} × {it['quantity']} = ₹{it['line_total']} (₹{it['unit_price']} each)"
        )
    lines.append(
        f"Subtotal: ₹{data['subtotal']} | Est. delivery: ₹{data['estimated_delivery_fee']} | "
        f"Est. tax: ₹{data['estimated_tax']} | Est. total: ₹{data['estimated_total']}"
    )
    if data.get("requires_high_value_confirm"):
        lines.append("Note: Orders above ₹2,000 require an extra explicit high-value confirmation.")
    return "\n".join(lines)


def render_preview(data: dict[str, Any]) -> str:
    rest = data.get("restaurant") or {}
    addr = data.get("address") or {}
    items = data.get("items") or []
    lines = [
        f"Order preview for {rest.get('name')} ({rest.get('id')}) → {addr.get('label')}, {addr.get('address_line')}, {addr.get('city')}:"
    ]
    for it in items:
        lines.append(
            f"- {it['dish_id']} {it['name']} × {it['quantity']} = ₹{it['line_total']}"
        )
    lines.append(
        f"Subtotal: ₹{data['subtotal']} | Delivery: ₹{data['delivery_fee']} | "
        f"Tax: ₹{data['tax']} | Total: ₹{data['total_amount']} | ETA: {data['eta_minutes']} min"
    )
    if data.get("requires_high_value_confirm"):
        lines.append(
            f"HIGH-VALUE ORDER WARNING: This order total (₹{data['total_amount']}) exceeds ₹2,000. "
            "Please explicitly confirm (reply 'yes, I confirm this high-value order' or use the Confirm button)."
        )
    else:
        lines.append(
            "Please confirm to place this order (reply 'yes, confirm order' or use the Confirm button). "
            "This preview expires in 5 minutes."
        )
    for w in data.get("warnings") or []:
        if "exceeds ₹" not in w or not data.get("requires_high_value_confirm"):
            lines.append(f"Note: {w}")
    # Never embed the raw confirmation_id token in assistant prose!
    return "\n".join(lines)


def render_order(data: dict[str, Any], *, heading: str) -> str:
    rest = data.get("restaurant") or {}
    lines = [
        f"{heading}: {data.get('order_code')} (Status: {data.get('status')})",
        f"Restaurant: {rest.get('name')} ({rest.get('id')}) | Total: ₹{data['total_amount']} | ETA: {data['eta_minutes']} min",
    ]
    for it in data.get("items") or []:
        lines.append(
            f"- {it['dish_id']} {it['name']} × {it['quantity']} = ₹{it['line_total']}"
        )
    if data.get("cancelled_reason"):
        lines.append(f"Cancellation reason: {data['cancelled_reason']}")
    return "\n".join(lines)


def render_swap(data: dict[str, Any]) -> str:
    old = data.get("swapped_from") or {}
    new = data.get("swapped_to") or {}
    qty = data.get("quantity", 1)
    cart_data = data.get("cart") or {}
    return (
        f"Swapped {old.get('name')} ({old.get('dish_id')}, spice {old.get('spice_level')}/5) "
        f"→ {new.get('name')} ({new.get('dish_id')}, spice {new.get('spice_level')}/5, "
        f"₹{new.get('price')}, {new.get('rating')}★) × {qty}.\n"
        + render_cart(cart_data)
    )


def _format_ambiguous_swap(details: dict[str, Any]) -> str:
    candidates = details.get("candidates") or []
    lines = ["Multiple equally suitable replacements match your request. Which dish ID would you like?"]
    for c in candidates:
        lines.append(
            f"- {c['dish_id']} {c['name']} — ₹{c['price']}, spice {c['spice_level']}/5, {c['rating']}★"
        )
    return "\n".join(lines)


def generate_response_text(
    decision: RoutingDecision,
    tool_results: list[dict[str, Any]],
    *,
    order_result: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> str:
    """Build a deterministic, grounded natural-language response."""
    if error_code is not None:
        if error_code == "AMBIGUOUS_SWAP_REPLACEMENT":
            for tr in reversed(tool_results):
                env = tr.get("response") or {}
                err = env.get("error") or {}
                if err.get("code") == "AMBIGUOUS_SWAP_REPLACEMENT":
                    return _format_ambiguous_swap(err.get("details") or {})
        return _format_error(error_code, error_message or "Request failed.")

    if order_result is not None:
        return render_order(order_result, heading="Order placed")

    if not tool_results:
        return decision.message or "How can I help you with your order?"

    parts: list[str] = []
    if decision.action_kind == "refuse" and decision.message:
        parts.append(decision.message)

    for tr in tool_results:
        tool_name = tr["tool_name"]
        env = tr["response"]
        if not env.get("ok"):
            err = env.get("error") or {}
            code = str(err.get("code", "ERROR"))
            if code == "AMBIGUOUS_SWAP_REPLACEMENT":
                parts.append(_format_ambiguous_swap(err.get("details") or {}))
            else:
                parts.append(_format_error(code, str(err.get("message", "Error."))))
            continue
        data = env.get("data") or {}
        if tool_name == "search_restaurants":
            parts.append(render_search_restaurants(data))
        elif tool_name == "get_menu":
            parts.append(render_get_menu(data))
        elif tool_name == "add_to_cart":
            parts.append("Cart updated.\n" + render_cart(data))
        elif tool_name == "swap_cart_item":
            parts.append(render_swap(data))
        elif tool_name == "view_cart":
            parts.append(render_cart(data))
        elif tool_name == "preview_order":
            parts.append(render_preview(data))
        elif tool_name == "place_order":
            parts.append(render_order(data, heading="Order placed"))
        elif tool_name == "track_order":
            parts.append(render_order(data, heading="Order tracking"))
        elif tool_name == "cancel_order":
            parts.append(render_order(data, heading="Order cancelled"))

    return "\n\n".join(p for p in parts if p)
