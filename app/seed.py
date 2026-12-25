"""Loads data/restaurants.json and data/dishes.json into the database.

Runs at startup and does nothing if the tables already have data.
"""
import json

from sqlalchemy import func, insert, select

from .config import DATA_DIR
from .db import Base, Dish, Restaurant, Session, engine
from .guardrails import canonical_allergens

RESTAURANT_FIELDS = ("id", "name", "city", "cuisine", "description", "lat", "lng", "rating", "open_hours", "is_open", "price_band")
DISH_FIELDS = ("id", "restaurant_id", "name", "spice_level", "price", "prep_minutes", "rating")


def _read(name: str) -> list[dict]:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _dish(row: dict) -> dict:
    return {
        **{field: row[field] for field in DISH_FIELDS},
        "food_type": row["veg_type"],
        "is_jain": row["jain_friendly"],
        "allergens": canonical_allergens(row["allergens"]),
    }


def seed() -> None:
    Base.metadata.create_all(engine)
    with Session() as db:
        if db.scalar(select(func.count()).select_from(Dish)):
            return
        restaurants = [{f: r[f] for f in RESTAURANT_FIELDS} for r in _read("restaurants.json")]
        dishes = [_dish(d) for d in _read("dishes.json")]
        db.execute(insert(Restaurant), restaurants)
        db.execute(insert(Dish), dishes)
        db.commit()
        print(f"Seeded {len(restaurants)} restaurants and {len(dishes)} dishes")


if __name__ == "__main__":
    seed()
