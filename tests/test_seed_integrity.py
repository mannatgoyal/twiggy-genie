"""Phase 1 schema migration, seeding, and data fidelity integrity tests."""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.db import get_engine, get_session_factory  # noqa: E402
from app.models.catalog import Allergen, Dish, Intent, Restaurant, dish_allergens  # noqa: E402
from scripts.seed import seed_database  # noqa: E402

DATA_DIR = REPO_ROOT / "data"
ALEMBIC_INI = REPO_ROOT / "backend" / "alembic.ini"

EXPECTED_PHASE1_TABLES = {
    "allergens",
    "restaurants",
    "dishes",
    "dish_allergens",
    "intents",
    "users",
    "user_allergens",
    "user_addresses",
    "carts",
    "cart_items",
    "order_previews",
    "orders",
    "order_items",
    "order_status_events",
    "conversations",
    "messages",
}


def _alembic_config() -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(REPO_ROOT / "backend" / "alembic"))
    return cfg


def test_source_json_and_csv_are_equivalent():
    r_json = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    with (DATA_DIR / "restaurants.csv").open(encoding="utf-8", newline="") as f:
        r_csv = list(csv.DictReader(f))
    assert len(r_json) == len(r_csv) == 120
    for j, c in zip(r_json, r_csv):
        for k, jv in j.items():
            if isinstance(jv, bool):
                assert jv == (c[k].lower() == "true")
            elif isinstance(jv, int):
                assert jv == int(c[k])
            elif isinstance(jv, float):
                assert jv == float(c[k])
            else:
                assert jv == c[k]

    d_json = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
    with (DATA_DIR / "dishes.csv").open(encoding="utf-8", newline="") as f:
        d_csv = list(csv.DictReader(f))
    assert len(d_json) == len(d_csv) == 3000
    for j, c in zip(d_json, d_csv):
        for k, jv in j.items():
            if isinstance(jv, bool):
                assert jv == (c[k].lower() == "true")
            elif isinstance(jv, int):
                assert jv == int(c[k])
            elif isinstance(jv, float):
                assert jv == float(c[k])
            elif isinstance(jv, list):
                assert jv == ([x for x in c[k].split(";") if x] if c[k] else [])
            else:
                assert jv == c[k]


def test_seeder_fails_loudly_on_malformed_data(tmp_path: Path):
    # Copy valid files first
    for name in ("restaurants.json", "dishes.json", "intents.json"):
        (tmp_path / name).write_text((DATA_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")

    # 1. Duplicate restaurant ID
    restaurants = json.loads((tmp_path / "restaurants.json").read_text(encoding="utf-8"))
    restaurants[1]["id"] = restaurants[0]["id"]
    (tmp_path / "restaurants.json").write_text(json.dumps(restaurants), encoding="utf-8")
    session = get_session_factory()()
    try:
        with pytest.raises(ValueError, match="duplicate restaurant id"):
            seed_database(session, data_dir=tmp_path)
    finally:
        session.close()

    # Restore valid restaurants and corrupt dish FK
    (tmp_path / "restaurants.json").write_text(
        (DATA_DIR / "restaurants.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    dishes = json.loads((tmp_path / "dishes.json").read_text(encoding="utf-8"))
    dishes[0]["restaurant_id"] = "R999"
    (tmp_path / "dishes.json").write_text(json.dumps(dishes), encoding="utf-8")
    session = get_session_factory()()
    try:
        with pytest.raises(ValueError, match="unknown restaurant_id"):
            seed_database(session, data_dir=tmp_path)
    finally:
        session.close()

    # Restore valid dishes and corrupt intent nested profile
    (tmp_path / "dishes.json").write_text(
        (DATA_DIR / "dishes.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    intents = json.loads((tmp_path / "intents.json").read_text(encoding="utf-8"))
    intents[0]["profile"] = "not-an-object"
    (tmp_path / "intents.json").write_text(json.dumps(intents), encoding="utf-8")
    session = get_session_factory()()
    try:
        with pytest.raises(ValueError, match="'profile' must be a JSON object"):
            seed_database(session, data_dir=tmp_path)
    finally:
        session.close()


@pytest.mark.integration
def test_migration_upgrade_downgrade_empty_seed_and_fidelity():
    cfg = _alembic_config()
    engine = get_engine()

    # 1. Downgrade to base and confirm all Phase 1 tables are dropped
    command.downgrade(cfg, "base")
    tables_after_down = set(inspect(engine).get_table_names())
    assert EXPECTED_PHASE1_TABLES.isdisjoint(tables_after_down)

    # 2. Upgrade to head and confirm empty database
    command.upgrade(cfg, "head")
    tables_after_up = set(inspect(engine).get_table_names())
    assert EXPECTED_PHASE1_TABLES.issubset(tables_after_up)

    session = get_session_factory()()
    try:
        assert session.scalar(select(func.count()).select_from(Restaurant)) == 0
        assert session.scalar(select(func.count()).select_from(Dish)) == 0
        assert session.scalar(select(func.count()).select_from(Intent)) == 0

        # 3. Seed empty database
        first_counts = seed_database(session, data_dir=DATA_DIR)
        assert first_counts["allergens"] == 7
        assert first_counts["restaurants"] == 120
        assert first_counts["dishes"] == 3000
        assert first_counts["intents"] == 40

        # 4. Re-seed to verify strict idempotency
        second_counts = seed_database(session, data_dir=DATA_DIR)
        assert second_counts == first_counts

        # 5. Full record-by-record fidelity against source JSON files
        src_restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
        db_restaurants = {r.id: r for r in session.scalars(select(Restaurant)).all()}
        assert len(db_restaurants) == 120
        assert set(db_restaurants.keys()) == {r["id"] for r in src_restaurants}
        for sr in src_restaurants:
            dr = db_restaurants[sr["id"]]
            assert dr.name == sr["name"]
            assert dr.city == sr["city"]
            assert dr.cuisine == sr["cuisine"]
            assert dr.description == sr["description"]
            assert dr.lat == sr["lat"]
            assert dr.lng == sr["lng"]
            assert dr.rating == Decimal(str(sr["rating"]))
            assert dr.open_hours == sr["open_hours"]
            assert dr.is_open is sr["is_open"]
            assert dr.price_band == sr["price_band"]

        # Price bands 1-3 preserved; closed restaurants preserved
        assert {r.price_band for r in db_restaurants.values()} == {1, 2, 3}
        assert sum(1 for r in db_restaurants.values() if not r.is_open) == 9

        # Dishes fidelity + allergen links + duplicate names + spice levels 0-5
        src_dishes = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
        db_dishes = {d.id: d for d in session.scalars(select(Dish)).all()}
        assert len(db_dishes) == 3000
        assert set(db_dishes.keys()) == {d["id"] for d in src_dishes}

        db_allergen_map: dict[str, set[str]] = {did: set() for did in db_dishes}
        for dish_id, allergen_code in session.execute(select(dish_allergens)).all():
            db_allergen_map[dish_id].add(allergen_code)

        for sd in src_dishes:
            dd = db_dishes[sd["id"]]
            assert dd.restaurant_id == sd["restaurant_id"]
            assert dd.restaurant_id in db_restaurants
            assert dd.name == sd["name"]
            assert dd.veg_type == sd["veg_type"]
            assert dd.jain_friendly is sd["jain_friendly"]
            assert dd.spice_level == sd["spice_level"]
            assert dd.price == sd["price"]
            assert dd.prep_minutes == sd["prep_minutes"]
            assert dd.rating == Decimal(str(sd["rating"]))
            assert db_allergen_map[sd["id"]] == set(sd["allergens"])

        assert {d.spice_level for d in db_dishes.values()} == {0, 1, 2, 3, 4, 5}
        assert sum(1 for d in db_dishes.values() if d.spice_level == 0) == 430

        pair_counts = Counter((d.restaurant_id, d.name) for d in db_dishes.values())
        assert sum(1 for c in pair_counts.values() if c > 1) == 739
        assert all(c == 25 for c in Counter(d.restaurant_id for d in db_dishes.values()).values())

        # Intents fidelity (nested JSONB profile & expect)
        src_intents = json.loads((DATA_DIR / "intents.json").read_text(encoding="utf-8"))
        db_intents = {i.id: i for i in session.scalars(select(Intent)).all()}
        assert len(db_intents) == 40
        assert set(db_intents.keys()) == {i["id"] for i in src_intents}
        for si in src_intents:
            di = db_intents[si["id"]]
            assert di.profile == si["profile"]
            assert di.text == si["text"]
            assert di.expect == si["expect"]

        # Canonical allergen count
        assert session.scalar(select(func.count()).select_from(Allergen)) == 7
    finally:
        session.close()
