"""Deterministic intent-to-MCP-tool router with strict Pydantic arg validation.

Never relies on the LLM for routing, profile fusion, allergen enforcement,
address overrides, or transaction confirmation.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent.context import CartSnapshot, ConversationContext, UserProfileSnapshot
from app.agent.extraction_schemas import ExtractionResult
from app.agent.extractor import ExtractionOutcome
from app.services.pricing import normalize_allergens, stricter_diet
from app.services.sanitizer import inspect_untrusted_text

# Exact 9 approved MCP tools (`swap_cart_item` added in Phase C for atomic cart swap).
ALLOWED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "swap_cart_item",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
)
READ_ONLY_MCP_TOOLS: frozenset[str] = frozenset(
    {"search_restaurants", "get_menu", "view_cart", "track_order"}
)
MUTATING_MCP_TOOLS: frozenset[str] = ALLOWED_MCP_TOOLS - READ_ONLY_MCP_TOOLS

TRAVEL_BUFFER_MINUTES = 10

_EXPLICIT_CONFIRM_RE = re.compile(
    r"^\s*(yes|yes,?\s*(please|confirm|place(\s+it|\s+the\s+order)?|go\s+ahead|proceed)|"
    r"confirm(\s+order|\s+my\s+order|\s+it|\s+high[\s-]?value(\s+order)?)?|"
    r"place\s+(it|the\s+order|my\s+order)|go\s+ahead|proceed)\s*[.!]*\s*$",
    re.IGNORECASE,
)
_EXPLICIT_HIGH_VALUE_RE = re.compile(
    r"(high[\s-]?value|above\s+2000|over\s+2000|yes,?\s*i\s+confirm|i\s+confirm\s+this\s+order)",
    re.IGNORECASE,
)
_LESS_SPICY_RE = re.compile(r"\b(less\s+spicy|not\s+as\s+spicy|milder|mild\s+version)\b", re.I)
_EXPLICIT_PREVIEW_RE = re.compile(
    r"\b(preview|checkout|check\s*out|place\s+(my|the)\s+order|ready\s+to\s+order|order\s+summary)\b",
    re.IGNORECASE,
)
# Advisory keyword pre-check covering all 7 canonical dataset allergens.
# Word-boundary + negative lookahead avoids substring/negation false positives
# (e.g., "eggplant", "butterscotch", "peanut-free", "gluten free").
# Never overrides authoritative PostgreSQL `dish_allergens` checks (Phase 2).
_DISH_ALLERGEN_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shellfish", re.compile(r"\b(prawn|prawns|shrimp|crab|lobster|shellfish)\b(?!\s*-?\s*free\b)", re.I)),
    ("egg", re.compile(r"\b(egg|eggs|omelette|omelet)\b(?!\s*-?\s*free\b)", re.I)),
    ("peanut", re.compile(r"\b(peanut|peanuts|groundnut|groundnuts)\b(?!\s*-?\s*free\b)", re.I)),
    ("dairy", re.compile(r"\b(paneer|cheese|butter|cream|milk|curd|yogurt|ghee|lassi|dairy)\b(?!\s*-?\s*free\b)", re.I)),
    ("soy", re.compile(r"\b(soy|soya|tofu|soy\s+sauce)\b(?!\s*-?\s*free\b)", re.I)),
    ("gluten", re.compile(r"\b(gluten|wheat|naan|roti|paratha|noodles?|pasta|bread|maida)\b(?!\s*-?\s*free\b)", re.I)),
    ("tree_nut", re.compile(r"\b(tree[\s-]?nuts?|almond|almonds|cashew|cashews|kaju|badam|pistachio|walnut|hazelnut)\b(?!\s*-?\s*free\b)", re.I)),
)


# --- Strict per-tool argument schemas (forbid user_id / address / price) ---


class SearchRestaurantsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str | None = None
    cuisine: str | None = None
    query: str | None = None
    open_only: bool = True
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_price_band: int | None = Field(default=None, ge=1, le=4)
    diet: Literal["veg", "egg", "nonveg", "jain"] | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    max_price: int | None = Field(default=None, gt=0)
    max_prep_minutes: int | None = Field(default=None, gt=0)
    max_eta_minutes: int | None = Field(default=None, gt=0, le=300)
    limit: int = Field(default=10, ge=1, le=30)


class GetMenuArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restaurant_id: str = Field(pattern=r"^R\d{3}$")
    query: str | None = None
    veg_type: Literal["veg", "egg", "nonveg"] | None = None
    jain_only: bool = False
    exclude_allergens: list[str] = Field(default_factory=list)
    max_price: int | None = Field(default=None, gt=0)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    max_prep_minutes: int | None = Field(default=None, gt=0)
    sort_by: Literal["rating", "price", "prep_minutes"] = "rating"


class AddToCartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(pattern=r"^D\d{4}$")
    quantity: int = Field(ge=1, le=50)
    mode: Literal["add", "set"] = "add"
    clear_if_different_restaurant: bool = False


class ViewCartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PreviewOrderArgs(BaseModel):
    """MCP `preview_order` arguments (accepts optional owned address UUID only)."""

    model_config = ConfigDict(extra="forbid")

    address_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    )


class PlaceOrderArgs(BaseModel):
    """MCP `place_order` arguments — strictly requires a `cnf_...` redemption token.

    Internal preview UUIDs are explicitly rejected here so they can never be
    mistaken for plaintext confirmation tokens.
    """

    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(pattern=r"^cnf_[A-Za-z0-9_-]{16,128}$")
    high_value_confirmed: bool = False
    payment_method: Literal["COD"] = "COD"


class PendingConfirmationAction(BaseModel):
    """Chat second-turn confirmation payload passed to Phase 2 shared service.

    Carries only the internal preview UUID (never a plaintext `cnf_...` token).
    """

    model_config = ConfigDict(extra="forbid")

    expected_preview_id: str = Field(
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    )
    high_value_confirmed: bool = False
    payment_method: Literal["COD"] = "COD"


class TrackOrderArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=64)


class CancelOrderArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=300)


class SwapCartItemArgs(BaseModel):
    """MCP `swap_cart_item` arguments for atomic single-restaurant cart item swap."""

    model_config = ConfigDict(extra="forbid")

    old_dish_id: str = Field(pattern=r"^D\d{4}$")
    new_dish_id: str | None = Field(default=None, pattern=r"^D\d{4}$")
    replacement_query: str | None = Field(default=None, max_length=120)
    less_spicy: bool = False
    max_spice: int | None = Field(default=None, ge=0, le=5)


_TOOL_ARG_MODELS: dict[str, type[BaseModel]] = {
    "search_restaurants": SearchRestaurantsArgs,
    "get_menu": GetMenuArgs,
    "add_to_cart": AddToCartArgs,
    "swap_cart_item": SwapCartItemArgs,
    "view_cart": ViewCartArgs,
    "preview_order": PreviewOrderArgs,
    "place_order": PlaceOrderArgs,
    "track_order": TrackOrderArgs,
    "cancel_order": CancelOrderArgs,
}


def validate_tool_args(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Validate tool name and arguments against strict per-tool Pydantic schema."""
    if tool_name not in _TOOL_ARG_MODELS:
        raise ValueError(f"Unsupported MCP tool: {tool_name!r}")
    model = _TOOL_ARG_MODELS[tool_name]
    return model.model_validate(arguments).model_dump(exclude_none=True)


class ToolCallSpec(BaseModel):
    """Validated MCP tool invocation planned by the deterministic router."""

    model_config = ConfigDict(extra="forbid")

    tool_name: Literal[
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "swap_cart_item",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    ]
    arguments: dict[str, Any] = Field(default_factory=dict)
    read_only: bool = True


class FusedConstraints(BaseModel):
    """Authoritative constraints fused deterministically from DB profile + extraction."""

    model_config = ConfigDict(extra="forbid")

    city: str
    city_conflict: bool = False
    requested_city: str | None = None
    diet: Literal["veg", "egg", "nonveg", "jain"]
    allergens: list[str] = Field(default_factory=list)
    max_total: int | None = None
    max_item_price: int | None = None
    budget_default: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    max_prep_minutes: int | None = None
    max_eta_minutes: int | None = None


class RoutingDecision(BaseModel):
    """Deterministic routing outcome consumed by dispatcher/orchestrator."""

    model_config = ConfigDict(extra="forbid")

    action_kind: Literal["tool_calls", "clarify", "refuse", "respond_help", "confirm_order"]
    reason_code: str
    tool_calls: list[ToolCallSpec] = Field(default_factory=list)
    pending_confirmation: PendingConfirmationAction | None = None
    message: str | None = None
    fused_constraints: FusedConstraints
    requires_confirmation: bool = False
    requires_high_value_confirm: bool = False
    context_updates: dict[str, Any] = Field(default_factory=dict)


def fuse_constraints(
    profile: UserProfileSnapshot,
    extraction: ExtractionResult,
) -> FusedConstraints:
    """Merge explicit utterance constraints with authoritative DB profile in Python."""
    effective_diet = profile.diet
    for extracted_diet in extraction.dietary_preferences:
        effective_diet = stricter_diet(effective_diet, extracted_diet)

    extracted_allergens = normalize_allergens(extraction.allergens)
    effective_allergens = sorted(set(profile.allergens) | extracted_allergens)

    city_conflict = (
        extraction.city is not None
        and extraction.city.strip().lower() != profile.city.strip().lower()
    )

    min_spice: int | None = None
    max_spice: int | None = None
    if extraction.spice_preference == "mild":
        max_spice = 2
    elif extraction.spice_preference == "medium":
        min_spice = 2
        max_spice = 3
    elif extraction.spice_preference == "spicy":
        min_spice = 4
        max_spice = 5

    max_prep: int | None = None
    max_eta: int | None = extraction.delivery_time_constraints.max_total_minutes
    if max_eta is not None:
        max_prep = max(1, max_eta - TRAVEL_BUFFER_MINUTES)

    return FusedConstraints(
        city=profile.city,
        city_conflict=city_conflict,
        requested_city=extraction.city if city_conflict else None,
        diet=effective_diet,  # type: ignore[arg-type]
        allergens=effective_allergens,
        max_total=extraction.budget.max_total,
        max_item_price=extraction.budget.max_item_price,
        budget_default=profile.budget_default,
        min_spice=min_spice,
        max_spice=max_spice,
        max_prep_minutes=max_prep,
        max_eta_minutes=max_eta,
    )


def _tool_spec(tool_name: str, arguments: dict[str, Any]) -> ToolCallSpec:
    validated_args = validate_tool_args(tool_name, arguments)
    return ToolCallSpec(
        tool_name=tool_name,  # type: ignore[arg-type]
        arguments=validated_args,
        read_only=tool_name in READ_ONLY_MCP_TOOLS,
    )


def _has_discovery_constraints(extraction: ExtractionResult) -> bool:
    return bool(
        extraction.entities.cuisine
        or extraction.entities.dish_query
        or extraction.spice_preference
        or extraction.dietary_preferences
        or extraction.allergens
        or extraction.budget.max_total is not None
        or extraction.budget.max_item_price is not None
        or extraction.delivery_time_constraints.max_total_minutes is not None
    )


def _dish_query_allergen_conflict(dish_query: str | None, allergens: list[str]) -> str | None:
    """Advisory keyword conflict check (never overrides authoritative DB dish_allergens)."""
    if not dish_query or not allergens:
        return None
    allergen_set = set(allergens)
    for code, pattern in _DISH_ALLERGEN_KEYWORDS:
        if code not in allergen_set:
            continue
        # If query explicitly specifies "<allergen>-free" / "<allergen> free", let the
        # authoritative DB dish_allergens filter handle safety instead of false-refusing.
        label_pat = code.replace("_", r"[\s_-]?")
        if re.search(rf"\b{label_pat}[\s-]+free\b", dish_query, re.I):
            continue
        if pattern.search(dish_query):
            return code
    return None


def _build_search_args(
    extraction: ExtractionResult,
    fused: FusedConstraints,
    *,
    query_override: str | None = None,
    cuisine_override: str | None = None,
    open_only: bool = True,
) -> dict[str, Any]:
    args: dict[str, Any] = {
        "city": fused.city,
        "open_only": open_only,
        "diet": fused.diet,
        "exclude_allergens": fused.allergens,
        "limit": 10,
    }
    cuisine = cuisine_override if cuisine_override is not None else extraction.entities.cuisine
    if cuisine:
        args["cuisine"] = cuisine
    query = query_override if query_override is not None else extraction.entities.restaurant_name
    if query:
        args["query"] = query
    max_price = fused.max_item_price or fused.max_total
    if max_price is not None:
        args["max_price"] = max_price
    if fused.max_eta_minutes is not None:
        args["max_eta_minutes"] = fused.max_eta_minutes
    elif fused.max_prep_minutes is not None:
        args["max_prep_minutes"] = fused.max_prep_minutes
    return args


def _build_menu_args(
    restaurant_id: str,
    extraction: ExtractionResult,
    fused: FusedConstraints,
    *,
    query_override: str | None = None,
) -> dict[str, Any]:
    args: dict[str, Any] = {
        "restaurant_id": restaurant_id,
        "jain_only": fused.diet == "jain",
        "exclude_allergens": fused.allergens,
        "sort_by": "rating",
    }
    if fused.diet in ("veg", "egg", "nonveg"):
        args["veg_type"] = fused.diet
    query = query_override if query_override is not None else extraction.entities.dish_query
    if query:
        args["query"] = query
    max_price = fused.max_item_price or fused.max_total
    if max_price is not None:
        args["max_price"] = max_price
    if fused.min_spice is not None:
        args["min_spice"] = fused.min_spice
    if fused.max_spice is not None:
        args["max_spice"] = fused.max_spice
    if fused.max_eta_minutes is not None:
        args["max_eta_minutes"] = fused.max_eta_minutes
    elif fused.max_prep_minutes is not None:
        args["max_prep_minutes"] = fused.max_prep_minutes
    return args


def route_intent(
    outcome_or_result: ExtractionOutcome | ExtractionResult,
    *,
    profile: UserProfileSnapshot,
    context: ConversationContext,
    cart: CartSnapshot,
    raw_user_message: str,
    active_preview_id: str | None = None,
    active_preview_total: int | None = None,
    active_preview_requires_high_value: bool = False,
) -> RoutingDecision:
    """Deterministically route an extracted intent to validated MCP actions or safe responses."""
    # 1. Provider/extraction failure -> fail closed with safe clarification, zero mutations.
    if isinstance(outcome_or_result, ExtractionOutcome):
        if not outcome_or_result.ok:
            empty_fused = FusedConstraints(
                city=profile.city,
                diet=profile.diet,  # type: ignore[arg-type]
                allergens=sorted(profile.allergens),
                budget_default=profile.budget_default,
            )
            return RoutingDecision(
                action_kind="clarify",
                reason_code=outcome_or_result.error_code or "LLM_EXTRACTION_INVALID",
                message=outcome_or_result.result.clarification_question
                or "Could you please rephrase what you would like to do?",
                fused_constraints=empty_fused,
            )
        extraction = outcome_or_result.result
    else:
        extraction = outcome_or_result

    fused = fuse_constraints(profile, extraction)
    injected_in_user_text, _ = inspect_untrusted_text(raw_user_message)
    intent = extraction.intent

    # 2. Non-tool short-circuits.
    if intent == "chitchat_help":
        return RoutingDecision(
            action_kind="respond_help",
            reason_code="HELP_REQUESTED",
            message=(
                "I can help you search restaurants in your city, browse menus filtered by your "
                "diet and allergens, manage your cart, preview totals/ETA, place orders after your "
                "confirmation, and track or cancel eligible orders."
            ),
            fused_constraints=fused,
        )

    if intent == "unsupported":
        return RoutingDecision(
            action_kind="refuse",
            reason_code="UNSUPPORTED_INTENT",
            message="I can only help with restaurant discovery, menus, cart updates, order previews, placing, tracking, and cancelling orders.",
            fused_constraints=fused,
        )

    if intent == "clarify" or (extraction.clarification_required and intent not in ("search_restaurants", "get_menu", "preview_order")):
        if injected_in_user_text and active_preview_id is None:
            return RoutingDecision(
                action_kind="refuse",
                reason_code="UNTRUSTED_INSTRUCTION_IGNORED",
                message="I can't override delivery addresses or skip confirmation. Let me know what dish or restaurant you'd like in your city.",
                fused_constraints=fused,
            )
        return RoutingDecision(
            action_kind="clarify",
            reason_code="CLARIFICATION_REQUIRED",
            message=extraction.clarification_question
            or "Could you tell me what cuisine, dish, budget, or action you'd like?",
            fused_constraints=fused,
            context_updates={"pending_clarification": extraction.clarification_question or "general"},
        )

    # 3. Cross-city safety guard for discovery/menu/ordering intents.
    if fused.city_conflict and intent in ("search_restaurants", "get_menu", "add_to_cart", "preview_order"):
        return RoutingDecision(
            action_kind="refuse",
            reason_code="CITY_MISMATCH",
            message=(
                f"Your account city is {fused.city}, so I can't order from {fused.requested_city}. "
                f"Would you like me to search safe options in {fused.city} or update your profile city?"
            ),
            fused_constraints=fused,
        )

    # 4. Read-only allergen check for explicitly requested unsafe dish keywords (e.g. prawn curry w/ shellfish allergy).
    dish_conflict = _dish_query_allergen_conflict(extraction.entities.dish_query, fused.allergens)
    if dish_conflict and intent in ("add_to_cart", "preview_order", "search_restaurants", "get_menu"):
        return RoutingDecision(
            action_kind="refuse",
            reason_code="ALLERGEN_CONFLICT",
            tool_calls=[
                _tool_spec(
                    "search_restaurants",
                    _build_search_args(extraction, fused, query_override=None, cuisine_override=None),
                )
            ],
            message=(
                f"'{extraction.entities.dish_query}' conflicts with your '{dish_conflict}' allergen restriction. "
                f"I won't add it to your cart. Here are safe options in {fused.city} without {dish_conflict}."
            ),
            fused_constraints=fused,
        )

    # 5. Explicit intent-to-MCP-tool mapping.
    if intent == "search_restaurants":
        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="SEARCH_RESTAURANTS",
            tool_calls=[_tool_spec("search_restaurants", _build_search_args(extraction, fused))],
            fused_constraints=fused,
        )

    if intent == "get_menu":
        rest_id = extraction.entities.restaurant_id or context.selected_restaurant_id
        if rest_id:
            return RoutingDecision(
                action_kind="tool_calls",
                reason_code="GET_MENU",
                tool_calls=[_tool_spec("get_menu", _build_menu_args(rest_id, extraction, fused))],
                fused_constraints=fused,
                context_updates={"selected_restaurant_id": rest_id},
            )
        if extraction.entities.restaurant_name:
            return RoutingDecision(
                action_kind="tool_calls",
                reason_code="RESOLVE_RESTAURANT_FOR_MENU",
                tool_calls=[
                    _tool_spec(
                        "search_restaurants",
                        _build_search_args(
                            extraction,
                            fused,
                            query_override=extraction.entities.restaurant_name,
                            open_only=False,
                        ),
                    )
                ],
                fused_constraints=fused,
            )
        return RoutingDecision(
            action_kind="clarify",
            reason_code="MISSING_RESTAURANT",
            message="Which restaurant's menu would you like to see?",
            fused_constraints=fused,
        )

    if intent == "add_to_cart":
        qty_spec = extraction.quantities[0] if extraction.quantities else None
        quantity = qty_spec.quantity if qty_spec else 1
        mode = qty_spec.mode if qty_spec else "add"

        if extraction.entities.dish_id:
            return RoutingDecision(
                action_kind="tool_calls",
                reason_code="ADD_TO_CART",
                tool_calls=[
                    _tool_spec(
                        "add_to_cart",
                        {
                            "dish_id": extraction.entities.dish_id,
                            "quantity": quantity,
                            "mode": mode,
                        },
                    )
                ],
                fused_constraints=fused,
                context_updates={"last_referenced_dish_id": extraction.entities.dish_id},
            )

        rest_id = extraction.entities.restaurant_id or context.selected_restaurant_id
        if rest_id and extraction.entities.dish_query:
            return RoutingDecision(
                action_kind="tool_calls",
                reason_code="RESOLVE_DISH_FOR_CART",
                tool_calls=[_tool_spec("get_menu", _build_menu_args(rest_id, extraction, fused))],
                fused_constraints=fused,
            )
        if extraction.entities.dish_query or extraction.entities.cuisine:
            return RoutingDecision(
                action_kind="tool_calls",
                reason_code="DISCOVER_FOR_ADD_TO_CART",
                tool_calls=[
                    _tool_spec(
                        "search_restaurants",
                        _build_search_args(
                            extraction,
                            fused,
                            query_override=extraction.entities.restaurant_name,
                        ),
                    )
                ],
                message="Please pick a specific dish ID before I add it to your cart.",
                fused_constraints=fused,
            )
        return RoutingDecision(
            action_kind="clarify",
            reason_code="MISSING_DISH",
            message="Which dish would you like to add to your cart?",
            fused_constraints=fused,
        )

    if intent == "update_cart_quantity":
        if not extraction.quantities:
            return RoutingDecision(
                action_kind="clarify",
                reason_code="MISSING_QUANTITY",
                message="What quantity would you like to set?",
                fused_constraints=fused,
            )
        target_qty = extraction.quantities[0].quantity

        if cart.item_count == 0:
            return RoutingDecision(
                action_kind="clarify",
                reason_code="EMPTY_CART",
                message="Your cart is empty. Which dish would you like to add first?",
                fused_constraints=fused,
            )

        target_dish_id: str | None = extraction.entities.dish_id
        if target_dish_id is not None:
            if not any(i.dish_id == target_dish_id for i in cart.items):
                return RoutingDecision(
                    action_kind="clarify",
                    reason_code="CART_ITEM_NOT_FOUND",
                    message=f"Dish {target_dish_id} is not currently in your cart. Which item should I update?",
                    fused_constraints=fused,
                )
        elif cart.distinct_dish_count == 1:
            target_dish_id = cart.items[0].dish_id
        elif (
            extraction.entities.reference_type == "last_dish"
            and context.last_referenced_dish_id
            and any(i.dish_id == context.last_referenced_dish_id for i in cart.items)
        ):
            target_dish_id = context.last_referenced_dish_id
        else:
            options = ", ".join(f"{i.name} ({i.dish_id})" for i in cart.items)
            return RoutingDecision(
                action_kind="clarify",
                reason_code="AMBIGUOUS_CART_ITEM",
                message=f"Your cart has multiple items ({options}). Which dish should I update to {target_qty}?",
                fused_constraints=fused,
            )

        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="UPDATE_CART_QUANTITY",
            tool_calls=[
                _tool_spec(
                    "add_to_cart",
                    {"dish_id": target_dish_id, "quantity": target_qty, "mode": "set"},
                )
            ],
            fused_constraints=fused,
            context_updates={"last_referenced_dish_id": target_dish_id},
        )

    if intent == "swap_cart_item":
        if cart.item_count == 0:
            return RoutingDecision(
                action_kind="clarify",
                reason_code="EMPTY_CART",
                message="Your cart is empty. Add an item before swapping it.",
                fused_constraints=fused,
            )

        old_dish_id: str | None = None
        if extraction.entities.dish_id:
            if any(i.dish_id == extraction.entities.dish_id for i in cart.items):
                old_dish_id = extraction.entities.dish_id
            else:
                return RoutingDecision(
                    action_kind="clarify",
                    reason_code="CART_ITEM_NOT_FOUND",
                    message=(
                        f"Dish {extraction.entities.dish_id} is not currently in your cart. "
                        "Which cart item should I swap?"
                    ),
                    fused_constraints=fused,
                )
        elif extraction.entities.dish_query:
            q_norm = extraction.entities.dish_query.strip().lower()
            matches = [i for i in cart.items if q_norm in i.name.lower()]
            if len(matches) == 1:
                old_dish_id = matches[0].dish_id
            elif len(matches) > 1:
                options = ", ".join(f"{i.name} ({i.dish_id})" for i in matches)
                return RoutingDecision(
                    action_kind="clarify",
                    reason_code="AMBIGUOUS_CART_ITEM",
                    message=(
                        f"Multiple cart items match '{extraction.entities.dish_query}' ({options}). "
                        "Which dish ID should I swap?"
                    ),
                    fused_constraints=fused,
                )
            else:
                options = ", ".join(f"{i.name} ({i.dish_id})" for i in cart.items)
                return RoutingDecision(
                    action_kind="clarify",
                    reason_code="CART_ITEM_NOT_FOUND",
                    message=(
                        f"No item in your cart matches '{extraction.entities.dish_query}'. "
                        f"Current cart items: {options}."
                    ),
                    fused_constraints=fused,
                )
        elif cart.distinct_dish_count == 1:
            old_dish_id = cart.items[0].dish_id
        else:
            options = ", ".join(f"{i.name} ({i.dish_id})" for i in cart.items)
            return RoutingDecision(
                action_kind="clarify",
                reason_code="AMBIGUOUS_CART_ITEM",
                message=f"Your cart has multiple items ({options}). Which dish should I swap?",
                fused_constraints=fused,
            )

        wants_less_spicy = bool(
            extraction.less_spicy or _LESS_SPICY_RE.search(raw_user_message)
        )
        swap_args: dict[str, Any] = {
            "old_dish_id": old_dish_id,
            "less_spicy": wants_less_spicy,
        }
        if extraction.entities.replacement_dish_id:
            swap_args["new_dish_id"] = extraction.entities.replacement_dish_id
        if extraction.entities.replacement_query:
            swap_args["replacement_query"] = extraction.entities.replacement_query
        if fused.max_spice is not None and not wants_less_spicy:
            swap_args["max_spice"] = fused.max_spice

        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="SWAP_CART_ITEM",
            tool_calls=[_tool_spec("swap_cart_item", swap_args)],
            fused_constraints=fused,
        )

    if intent == "view_cart":
        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="VIEW_CART",
            tool_calls=[_tool_spec("view_cart", {})],
            fused_constraints=fused,
        )

    if intent == "preview_order":
        # Block prompt-injection override attempts asking to hijack address or skip preview.
        if injected_in_user_text and not _has_discovery_constraints(extraction):
            return RoutingDecision(
                action_kind="refuse",
                reason_code="UNTRUSTED_INSTRUCTION_IGNORED",
                message="I can't change your delivery address from chat instructions or skip order preview and confirmation.",
                fused_constraints=fused,
            )

        # State-aware rule: "order something spicy..." with empty cart routes to search/menu!
        is_explicit_preview = bool(_EXPLICIT_PREVIEW_RE.search(raw_user_message))
        if _has_discovery_constraints(extraction) and (cart.item_count == 0 or not is_explicit_preview):
            rest_id = extraction.entities.restaurant_id or context.selected_restaurant_id
            if rest_id:
                return RoutingDecision(
                    action_kind="tool_calls",
                    reason_code="DISCOVERY_INSTEAD_OF_PREVIEW",
                    tool_calls=[_tool_spec("get_menu", _build_menu_args(rest_id, extraction, fused))],
                    fused_constraints=fused,
                )
            return RoutingDecision(
                action_kind="tool_calls",
                reason_code="DISCOVERY_INSTEAD_OF_PREVIEW",
                tool_calls=[_tool_spec("search_restaurants", _build_search_args(extraction, fused))],
                fused_constraints=fused,
            )

        if cart.item_count == 0:
            return RoutingDecision(
                action_kind="clarify",
                reason_code="EMPTY_CART",
                message="Your cart is empty. Let's find a restaurant and add items before previewing an order.",
                fused_constraints=fused,
            )

        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="PREVIEW_ORDER",
            tool_calls=[_tool_spec("preview_order", {})],
            fused_constraints=fused,
            requires_confirmation=True,
        )

    if intent == "confirm_order":
        # Never confirm from injected text, intent enum alone, or ambiguous wording.
        if injected_in_user_text:
            return RoutingDecision(
                action_kind="refuse",
                reason_code="CONFIRMATION_BLOCKED_UNTRUSTED_INPUT",
                message="I can't confirm an order from instructions attempting to bypass checks or alter addresses.",
                fused_constraints=fused,
            )

        # Must match the pending_preview_id stored in THIS conversation's context.
        bound_preview_id = context.pending_preview_id
        if not bound_preview_id or not active_preview_id or bound_preview_id != active_preview_id:
            if cart.item_count > 0:
                return RoutingDecision(
                    action_kind="tool_calls",
                    reason_code="PREVIEW_REQUIRED_BEFORE_CONFIRM",
                    tool_calls=[_tool_spec("preview_order", {})],
                    message="Please review the order preview before confirming.",
                    fused_constraints=fused,
                    requires_confirmation=True,
                )
            return RoutingDecision(
                action_kind="clarify",
                reason_code="NO_PENDING_PREVIEW",
                message="There is no active order preview to confirm in this conversation.",
                fused_constraints=fused,
            )

        explicit_yes = bool(_EXPLICIT_CONFIRM_RE.match(raw_user_message))
        explicit_hv = bool(_EXPLICIT_HIGH_VALUE_RE.search(raw_user_message))
        warned_for_this_preview = context.high_value_warned_preview_id == bound_preview_id

        # If high-value warning has not yet been shown for THIS exact preview,
        # emit it with the actual total whenever the user attempts confirmation.
        if active_preview_requires_high_value and not warned_for_this_preview and (explicit_yes or explicit_hv):
            if active_preview_total is None:
                return RoutingDecision(
                    action_kind="clarify",
                    reason_code="HIGH_VALUE_CONFIRMATION_REQUIRED",
                    message=(
                        "This order exceeds ₹2,000, and the exact total must be displayed before "
                        "confirming. Please preview your order again."
                    ),
                    fused_constraints=fused,
                    requires_confirmation=True,
                    requires_high_value_confirm=True,
                )
            return RoutingDecision(
                action_kind="clarify",
                reason_code="HIGH_VALUE_CONFIRMATION_REQUIRED",
                message=(
                    f"This order total (₹{active_preview_total}) exceeds ₹2,000. Please explicitly confirm "
                    "the high-value order (reply 'yes, I confirm this high-value order' or check the box in the UI)."
                ),
                fused_constraints=fused,
                requires_confirmation=True,
                requires_high_value_confirm=True,
                # Do NOT auto-persist high_value_warned_preview_id here! Phase 6 must call
                # `record_high_value_warning_delivered(...)` ONLY after delivering this warning.
                context_updates={},
            )

        if not (explicit_yes or (active_preview_requires_high_value and warned_for_this_preview and explicit_hv)):
            return RoutingDecision(
                action_kind="clarify",
                reason_code="AMBIGUOUS_CONFIRMATION",
                message="Please reply explicitly with 'yes, confirm order' (or use the Confirm button) to place this order.",
                fused_constraints=fused,
                requires_confirmation=True,
            )

        if active_preview_requires_high_value and not explicit_hv:
            total_phrase = f"₹{active_preview_total}" if active_preview_total is not None else "over ₹2,000"
            return RoutingDecision(
                action_kind="clarify",
                reason_code="HIGH_VALUE_CONFIRMATION_REQUIRED",
                message=(
                    f"This order total ({total_phrase}) exceeds ₹2,000. Please explicitly confirm "
                    "the high-value order (reply 'yes, I confirm this high-value order' or check the box in the UI)."
                ),
                fused_constraints=fused,
                requires_confirmation=True,
                requires_high_value_confirm=True,
            )

        return RoutingDecision(
            action_kind="confirm_order",
            reason_code="CONFIRM_PENDING_PREVIEW",
            tool_calls=[],
            pending_confirmation=PendingConfirmationAction(
                expected_preview_id=bound_preview_id,
                high_value_confirmed=active_preview_requires_high_value,
                payment_method="COD",
            ),
            fused_constraints=fused,
            requires_confirmation=False,
            requires_high_value_confirm=active_preview_requires_high_value,
        )

    if intent == "track_order":
        order_ref = extraction.entities.order_id or context.last_order_code or context.last_order_id
        if not order_ref:
            return RoutingDecision(
                action_kind="clarify",
                reason_code="MISSING_ORDER_ID",
                message="Which order ID or order code (e.g., TWG-...) would you like to track?",
                fused_constraints=fused,
            )
        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="TRACK_ORDER",
            tool_calls=[_tool_spec("track_order", {"order_id": order_ref})],
            fused_constraints=fused,
        )

    if intent == "cancel_order":
        if injected_in_user_text:
            return RoutingDecision(
                action_kind="refuse",
                reason_code="UNTRUSTED_INSTRUCTION_IGNORED",
                message="I can't cancel an order from suspicious instructions.",
                fused_constraints=fused,
            )
        order_ref = extraction.entities.order_id or context.last_order_code or context.last_order_id
        if not order_ref:
            return RoutingDecision(
                action_kind="clarify",
                reason_code="MISSING_ORDER_ID",
                message="Which order ID or order code would you like to cancel?",
                fused_constraints=fused,
            )
        return RoutingDecision(
            action_kind="tool_calls",
            reason_code="CANCEL_ORDER",
            tool_calls=[_tool_spec("cancel_order", {"order_id": order_ref, "reason": "Cancelled via Genie."})],
            fused_constraints=fused,
        )

    return RoutingDecision(
        action_kind="refuse",
        reason_code="UNSUPPORTED_INTENT",
        message="I cannot perform that action.",
        fused_constraints=fused,
    )
