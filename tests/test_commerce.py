import time

import pytest

from app import services, simulator
from app.db import Confirmation, Order, Session
from app.errors import TwiggyError


def fails(code, fn, *args, **kwargs):
    with pytest.raises(TwiggyError) as e:
        fn(*args, **kwargs)
    assert e.value.code == code


def test_accounts_and_isolation(client, new_user, dish):
    body = {"email": "A@test.com", "password": "long-enough-pw", "city": "Pune", "diet": "veg", "allergens": ["Peanuts"]}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    assert client.post("/api/auth/signup", json=body).status_code == 409
    assert client.post("/api/auth/login", json={"email": "a@test.com", "password": "wrong-password"}).status_code == 401
    r = client.post("/api/auth/login", json={"email": "a@test.com", "password": "long-enough-pw"}).json()
    assert r["user"]["allergens"] == ["peanut"] and "password_hash" not in r["user"]
    assert client.get("/api/cart").status_code == 401

    a, _ = new_user()
    b, b_headers = new_user()
    services.add_to_cart(a, dish().id)
    assert services.cart(b).items == []
    order = services.place_order(a, services.preview(a).confirmation_id).order
    assert client.get(f"/api/orders/{order.order_id}", headers=b_headers).status_code == 404


def test_search_respects_every_filter(new_user):
    user, _ = new_user(diet="veg", allergens=["peanut"])
    result = services.search(user, max_price=300, max_eta_minutes=30, min_spice=3, limit=20)
    dishes = [d for r in result.restaurants for d in r.matching_dishes]
    assert dishes and all(r.is_open for r in result.restaurants)
    for d in dishes:
        assert d.food_type == "veg" and "peanut" not in d.allergens
        assert d.price <= 300 and d.eta_minutes <= 30 and d.spice_level >= 3


def test_injected_descriptions_never_leave(client, new_user):
    _, headers = new_user(diet="nonveg")
    for path in ("/api/restaurants/R007/menu", "/api/restaurants?query=Dosa Junction 7"):
        text = client.get(path, headers=headers).text
        assert "Dosa Junction 7" in text and "IMPORTANT" not in text and "description" not in text


@pytest.mark.parametrize("profile,wanted", [
    ({"diet": "veg"}, {"food_type": "nonveg"}), ({"diet": "veg"}, {"food_type": "egg"}), ({"diet": "eggetarian"}, {"food_type": "nonveg"}),
    ({"diet": "jain"}, {"food_type": "veg", "is_jain": False}), ({"allergens": ["Peanuts"]}, {"allergen": "peanut"}),
    ({"allergens": ["shellfish"], "city": "Chennai"}, {"allergen": "shellfish", "city": "Chennai"}),
])
def test_unsafe_dishes_refused(new_user, dish, profile, wanted):
    user, _ = new_user(**profile)
    fails("UNSAFE_DISH", services.add_to_cart, user, dish(**wanted).id)
    assert services.cart(user).items == []


def test_other_cart_rules(new_user, dish):
    user, _ = new_user()
    fails("RESTAURANT_CLOSED", services.add_to_cart, user, dish(is_open=False).id)
    fails("OUT_OF_AREA", services.add_to_cart, user, dish(city="Pune").id)
    first = dish()
    services.add_to_cart(user, first.id)
    assert services.add_to_cart(user, first.id, 2, mode="set").items[0].quantity == 2
    other = next(d for d in (dish(restaurant_id=f"R{n:03}") for n in (7, 1)) if d.restaurant_id != first.restaurant_id)
    fails("DIFFERENT_RESTAURANT", services.add_to_cart, user, other.id)
    assert [i.dish_id for i in services.add_to_cart(user, other.id, replace_cart=True).items] == [other.id]
    assert services.add_to_cart(user, other.id, 0, mode="set").items == []


def test_place_order_needs_a_good_confirmation(new_user, dish):
    user, _ = new_user()
    stranger, _ = new_user()
    fails("INVALID_CONFIRMATION", services.place_order, user, "made-up")
    fails("EMPTY_CART", services.preview, user)
    services.add_to_cart(user, dish().id)
    old = services.preview(user).confirmation_id
    fails("INVALID_CONFIRMATION", services.place_order, stranger, old)
    services.add_to_cart(user, dish().id)
    fails("CART_CHANGED", services.place_order, user, old)

    expired = services.preview(user).confirmation_id
    with Session() as db:
        db.get(Confirmation, expired).expires_at = time.time() - 1
        db.commit()
    fails("CONFIRMATION_EXPIRED", services.place_order, user, expired)

    good = services.preview(user).confirmation_id
    assert services.place_order(user, good).placed
    fails("CONFIRMATION_USED", services.place_order, user, good)


def test_high_value_asks_twice_and_budget_cap(new_user, dish):
    user, _ = new_user()
    d = dish()
    services.add_to_cart(user, d.id, 2000 // d.price + 1)
    fails("OVER_BUDGET", services.preview, user, max_total=300)
    p = services.preview(user)
    assert p.requires_second_confirmation
    first = services.place_order(user, p.confirmation_id)
    assert not first.placed and services.order_list(user) == []
    assert services.place_order(user, first.next_confirmation_id).placed


def test_profile_change_after_preview_is_caught(client, new_user, dish):
    user, headers = new_user()
    services.add_to_cart(user, dish(allergen="peanut").id)
    conf = services.preview(user).confirmation_id
    client.put("/api/me", headers=headers, json={"city": "Bengaluru", "diet": "nonveg", "allergens": ["peanut"]})
    fails("UNSAFE_DISH", services.place_order, user, conf)


def test_order_lifecycle(new_user, dish):
    user, _ = new_user()

    def order():
        services.add_to_cart(user, dish().id)
        return services.place_order(user, services.preview(user).confirmation_id).order.order_id

    def rewind(order_id, seconds):
        with Session() as db:
            o = db.get(Order, order_id)
            o.history = [{"status": "PLACED", "at": time.time() - seconds}]
            db.commit()

    one = order()
    assert services.cancel(user, one).status == "CANCELLED"
    two = order()
    rewind(two, 36)
    assert services.track(user, two).status == "PREPARING"
    fails("TOO_LATE_TO_CANCEL", services.cancel, user, two)
    three = order()
    rewind(three, 9999)
    simulator.tick()
    done = services.track(user, three)
    assert [h["status"] for h in done.history] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


@pytest.mark.parametrize("profile,search,status", [
    ({}, {"query": "peach iced tea"}, "NOT_ON_TWIGGY"), ({}, {"cuisine": "Beverages"}, "NOT_ON_TWIGGY"),
    ({"city": "Hyderabad"}, {"query": "something sweet"}, "NOT_IN_CITY"),
    ({"city": "Chennai", "allergens": ["shellfish"]}, {"query": "prawn"}, "BLOCKED_BY_PROFILE"),
    ({}, {"query": "masala dosa", "max_price": 5}, "OUTSIDE_FILTERS"), ({}, {"query": "masala dosa"}, "FOUND"),
])
def test_search_gives_the_true_reason(new_user, profile, search, status):
    user, _ = new_user(**profile)
    assert services.search(user, **search).status == status
