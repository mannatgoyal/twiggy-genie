"""Strict Pydantic v2 contract for LLM intent extraction (no tool-calling schema)."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

IntentType = Literal[
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "update_cart_quantity",
    "swap_cart_item",
    "view_cart",
    "preview_order",
    "confirm_order",
    "track_order",
    "cancel_order",
    "clarify",
    "chitchat_help",
    "unsupported",
]

CityType = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]

CuisineType = Literal[
    "South Indian",
    "Chinese",
    "Street Food",
    "Healthy",
    "North Indian",
    "Seafood",
    "Biryani",
    "Desserts",
]

DietType = Literal["veg", "egg", "nonveg", "jain"]

AllergenType = Literal[
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
]

SpiceType = Literal["mild", "medium", "spicy"]

ReferenceType = Literal[
    "none",
    "last_dish",
    "last_restaurant",
    "cart_item",
    "last_order",
]

QuantityMode = Literal["add", "set"]

_CITY_MAP: dict[str, CityType] = {
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "mumbai": "Mumbai",
    "delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "chennai": "Chennai",
    "pune": "Pune",
}

_CUISINE_MAP: dict[str, CuisineType] = {
    "south indian": "South Indian",
    "chinese": "Chinese",
    "street food": "Street Food",
    "healthy": "Healthy",
    "north indian": "North Indian",
    "seafood": "Seafood",
    "biryani": "Biryani",
    "desserts": "Desserts",
    "dessert": "Desserts",
}

_DIET_MAP: dict[str, DietType] = {
    "veg": "veg",
    "vegetarian": "veg",
    "egg": "egg",
    "eggetarian": "egg",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non veg": "nonveg",
    "non-vegetarian": "nonveg",
    "jain": "jain",
}

_ALLERGEN_MAP: dict[str, AllergenType] = {
    "dairy": "dairy",
    "milk": "dairy",
    "egg": "egg",
    "eggs": "egg",
    "gluten": "gluten",
    "peanut": "peanut",
    "peanuts": "peanut",
    "shellfish": "shellfish",
    "soy": "soy",
    "soya": "soy",
    "tree_nut": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "tree_nuts": "tree_nut",
}

_RESTAURANT_ID_RE = re.compile(r"^R\d{3}$")
_DISH_ID_RE = re.compile(r"^D\d{4}$")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.IGNORECASE | re.DOTALL)


class ExtractionValidationError(ValueError):
    """Raised when raw LLM output cannot be parsed or fails Pydantic validation."""

    def __init__(self, message: str, *, error_details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.error_details = error_details or []


class ExtractedEntities(BaseModel):
    """Entities extracted from a user utterance (IDs validated strictly)."""

    model_config = ConfigDict(extra="forbid")

    restaurant_id: str | None = None
    restaurant_name: str | None = Field(default=None, max_length=120)
    cuisine: CuisineType | None = None
    dish_id: str | None = None
    dish_query: str | None = Field(default=None, max_length=120)
    replacement_dish_id: str | None = None
    replacement_query: str | None = Field(default=None, max_length=120)
    order_id: str | None = Field(default=None, max_length=64)
    reference_type: ReferenceType = "none"

    @field_validator("restaurant_id", mode="before")
    @classmethod
    def normalize_restaurant_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("restaurant_id must be a string or null")
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if not _RESTAURANT_ID_RE.match(cleaned):
            raise ValueError(f"Invalid restaurant_id format: {value!r} (expected e.g. R001)")
        return cleaned

    @field_validator("dish_id", "replacement_dish_id", mode="before")
    @classmethod
    def normalize_dish_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("dish_id must be a string or null")
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if not _DISH_ID_RE.match(cleaned):
            raise ValueError(f"Invalid dish_id format: {value!r} (expected e.g. D0001)")
        return cleaned

    @field_validator("cuisine", mode="before")
    @classmethod
    def normalize_cuisine(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("cuisine must be a string or null")
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned not in _CUISINE_MAP:
            raise ValueError(f"Unsupported cuisine: {value!r}")
        return _CUISINE_MAP[cleaned]

    @field_validator("restaurant_name", "dish_query", "replacement_query", "order_id", mode="before")
    @classmethod
    def strip_optional_text(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("entity text field must be a string or null")
        cleaned = value.strip()
        return cleaned or None


class BudgetConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_total: int | None = Field(default=None, gt=0, le=100000)
    max_item_price: int | None = Field(default=None, gt=0, le=100000)

    @field_validator("max_total", "max_item_price", mode="before")
    @classmethod
    def reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("budget value must be a positive integer, not boolean")
        return value


class DeliveryTimeConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_total_minutes: int | None = Field(default=None, gt=0, le=300)

    @field_validator("max_total_minutes", mode="before")
    @classmethod
    def reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("max_total_minutes must be a positive integer, not boolean")
        return value


class QuantitySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_ref: str | None = Field(default=None, max_length=120)
    quantity: int = Field(ge=1, le=50)
    mode: QuantityMode = "add"

    @field_validator("quantity", mode="before")
    @classmethod
    def reject_bool_or_float(cls, value: Any) -> Any:
        if isinstance(value, bool) or isinstance(value, float):
            raise ValueError("quantity must be an integer between 1 and 50")
        return value

    @field_validator("dish_ref", mode="before")
    @classmethod
    def strip_dish_ref(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("dish_ref must be a string or null")
        cleaned = value.strip()
        return cleaned or None


# Authoritative extraction output contract passed into the deterministic router.
# Intentionally excludes privileged or injectable fields such as user_id,
# delivery_address, confirmation_id, high_value_confirmed, or price overrides.
class ExtractionResult(BaseModel):
    """Structured intent and constraint extraction output."""

    model_config = ConfigDict(extra="forbid")

    intent: IntentType
    entities: ExtractedEntities = Field(default_factory=ExtractedEntities)
    city: CityType | None = None
    dietary_preferences: list[DietType] = Field(default_factory=list)
    allergens: list[AllergenType] = Field(default_factory=list)
    budget: BudgetConstraint = Field(default_factory=BudgetConstraint)
    spice_preference: SpiceType | None = None
    less_spicy: bool = False
    delivery_time_constraints: DeliveryTimeConstraint = Field(
        default_factory=DeliveryTimeConstraint
    )
    quantities: list[QuantitySpec] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    clarification_required: bool = False
    clarification_question: str | None = Field(default=None, max_length=300)

    @field_validator("city", mode="before")
    @classmethod
    def normalize_city(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("city must be a string or null")
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned not in _CITY_MAP:
            raise ValueError(f"Unsupported city: {value!r}")
        return _CITY_MAP[cleaned]

    @field_validator("dietary_preferences", mode="before")
    @classmethod
    def normalize_diets(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("dietary_preferences must be a list")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"Invalid dietary preference: {item!r}")
            cleaned = item.strip().lower()
            if cleaned not in _DIET_MAP:
                raise ValueError(f"Unsupported dietary preference: {item!r}")
            mapped = _DIET_MAP[cleaned]
            if mapped not in out:
                out.append(mapped)
        return sorted(out)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergen_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("allergens must be a list")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"Invalid allergen: {item!r}")
            cleaned = item.strip().lower()
            if cleaned not in _ALLERGEN_MAP:
                raise ValueError(f"Unsupported allergen: {item!r}")
            mapped = _ALLERGEN_MAP[cleaned]
            if mapped not in out:
                out.append(mapped)
        return sorted(out)

    @field_validator("spice_preference", mode="before")
    @classmethod
    def normalize_spice(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("spice_preference must be a string or null")
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned in ("mild", "light", "low"):
            return "mild"
        if cleaned in ("medium", "moderate"):
            return "medium"
        if cleaned in ("spicy", "hot", "very spicy"):
            return "spicy"
        raise ValueError(f"Unsupported spice_preference: {value!r}")

    @field_validator("missing_information", mode="before")
    @classmethod
    def normalize_missing_info(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("missing_information must be a list")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("missing_information entries must be strings")
            cleaned = item.strip()
            if cleaned and cleaned not in out:
                out.append(cleaned)
        return out

    @field_validator("clarification_question", mode="before")
    @classmethod
    def strip_question(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("clarification_question must be a string or null")
        cleaned = value.strip()
        return cleaned or None


def strip_model_wrappers(raw_text: str) -> str:
    """Remove optional <think>...</think> tags and surrounding markdown code fences."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def parse_and_validate_extraction(raw_text: str) -> ExtractionResult:
    """Parse raw model text into a strictly validated ExtractionResult."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ExtractionValidationError("Model returned empty output.")

    cleaned = strip_model_wrappers(raw_text)
    if not cleaned:
        raise ExtractionValidationError("Model output was empty after stripping wrappers.")

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ExtractionValidationError(
            f"Invalid JSON syntax at position {exc.pos}: {exc.msg}."
        ) from exc

    if not isinstance(parsed, dict):
        raise ExtractionValidationError(
            f"Expected a JSON object at top level, got {type(parsed).__name__}."
        )

    try:
        return ExtractionResult.model_validate(parsed)
    except ValidationError as exc:
        compact_errors = [
            {
                "loc": ".".join(str(p) for p in err["loc"]),
                "msg": err["msg"],
                "type": err["type"],
            }
            for err in exc.errors()[:8]
        ]
        summary = "; ".join(f"{e['loc'] or 'root'}: {e['msg']}" for e in compact_errors)
        raise ExtractionValidationError(
            f"Schema validation failed: {summary}",
            error_details=compact_errors,
        ) from exc


def extraction_json_schema() -> dict[str, Any]:
    """Return JSON Schema dictionary with all top-level keys required for complete extraction."""
    schema = ExtractionResult.model_json_schema()
    if "properties" in schema and isinstance(schema["properties"], dict):
        schema["required"] = list(schema["properties"].keys())
    return schema


def build_fallback_clarification(
    question: str = "Could you please clarify what you would like to order or do?",
) -> ExtractionResult:
    """Return a safe non-mutating clarification result when extraction fails."""
    return ExtractionResult(
        intent="clarify",
        clarification_required=True,
        clarification_question=question,
        missing_information=["user_request"],
    )
