"""Cart and order lifecycle DTOs (never accept user_id or client prices)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AddToCartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(default=1, ge=1, le=50)
    mode: Literal["add", "set"] = "add"
    clear_if_different_restaurant: bool = False


class UpdateCartItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(ge=0, le=50)


class PreviewOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address_id: uuid.UUID | None = None


class PlaceOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(min_length=1, max_length=128)
    high_value_confirmed: bool = False
    payment_method: Literal["COD"] = "COD"


class CancelOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=300)


class SwapCartItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_dish_id: str = Field(pattern=r"^D\d{4}$")
    new_dish_id: str | None = Field(default=None, pattern=r"^D\d{4}$")
    replacement_query: str | None = Field(default=None, max_length=120)
    less_spicy: bool = False
    max_spice: int | None = Field(default=None, ge=0, le=5)
