"""Catalog and evaluation intent models (restaurants, dishes, allergens, intents)."""

from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Double,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

dish_allergens = Table(
    "dish_allergens",
    Base.metadata,
    Column(
        "dish_id",
        String(16),
        ForeignKey("dishes.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "allergen_code",
        String(32),
        ForeignKey("allergens.code", ondelete="RESTRICT"),
        primary_key=True,
    ),
    Index("ix_dish_allergens_allergen_code_dish_id", "allergen_code", "dish_id"),
)


class Allergen(Base):
    """Canonical allergen lookup table."""

    __tablename__ = "allergens"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)

    dishes: Mapped[list["Dish"]] = relationship(
        secondary=dish_allergens,
        back_populates="allergens",
    )


class Restaurant(Base):
    """Supplied restaurant record preserving original ID and verbatim fields."""

    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("rating >= 0 AND rating <= 5", name="ck_restaurants_rating_range"),
        CheckConstraint(
            "price_band >= 1 AND price_band <= 4",
            name="ck_restaurants_price_band_range",
        ),
        Index("ix_restaurants_city_is_open_cuisine", "city", "is_open", "cuisine"),
        Index("ix_restaurants_city_rating", "city", "rating"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(Text, nullable=False)
    cuisine: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    lat: Mapped[float] = mapped_column(Double, nullable=False)
    lng: Mapped[float] = mapped_column(Double, nullable=False)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1), nullable=False)
    open_hours: Mapped[str] = mapped_column(String(32), nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price_band: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    dishes: Mapped[list["Dish"]] = relationship(
        back_populates="restaurant",
        order_by="Dish.id",
    )


class Dish(Base):
    """Supplied dish record.

    Identity is strictly dishes.id (D0001-D3000); no uniqueness is imposed on
    (restaurant_id, name) because the source dataset contains 739 duplicate pairs.
    """

    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint(
            "veg_type IN ('veg', 'egg', 'nonveg')",
            name="ck_dishes_veg_type",
        ),
        CheckConstraint(
            "spice_level >= 0 AND spice_level <= 5",
            name="ck_dishes_spice_level_range",
        ),
        CheckConstraint("price > 0", name="ck_dishes_price_positive"),
        CheckConstraint("prep_minutes > 0", name="ck_dishes_prep_minutes_positive"),
        CheckConstraint("rating >= 0 AND rating <= 5", name="ck_dishes_rating_range"),
        Index(
            "ix_dishes_restaurant_veg_jain_price",
            "restaurant_id",
            "veg_type",
            "jain_friendly",
            "price",
        ),
        Index("ix_dishes_restaurant_spice_level", "restaurant_id", "spice_level"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False)
    spice_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1), nullable=False)

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")
    allergens: Mapped[list[Allergen]] = relationship(
        secondary=dish_allergens,
        back_populates="dishes",
        order_by="Allergen.code",
    )


class Intent(Base):
    """Supplied evaluation intent preserving nested profile and expect JSON objects."""

    __tablename__ = "intents"
    __table_args__ = (
        CheckConstraint(
            "jsonb_typeof(profile) = 'object'",
            name="ck_intents_profile_is_object",
        ),
        CheckConstraint(
            "jsonb_typeof(expect) = 'object'",
            name="ck_intents_expect_is_object",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    profile: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    expect: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
