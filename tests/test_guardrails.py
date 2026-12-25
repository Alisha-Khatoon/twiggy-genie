import pytest

from app.guardrails import (allergens_in_message, budget_in_message, canonical_allergens, diet_in_message, is_no, is_yes,
                            minutes_in_message)


@pytest.mark.parametrize("text", ["yes", "Yes please!", "haan", "ok place it", "go ahead", "yes, place the order", "theek hai", "confirm"])
def test_yes(text):
    assert is_yes(text)


@pytest.mark.parametrize("text", ["yes but make it two", "no", "not yet", "yes, no onions", "is it spicy?", "", "order", "yes add a coke", "don't place it", "order it from somewhere else"])
def test_not_yes(text):
    assert not is_yes(text)


@pytest.mark.parametrize("text,expected", [
    ("something spicy, no peanuts, I am vegetarian", ["peanut"]),
    ("I'm allergic to soy", ["soy"]), ("jain food, gluten free", ["gluten"]),
    ("dinner without dairy or eggs", ["dairy", "egg"]), ("no nuts please", ["peanut", "tree_nut"]),
    ("peanut allergy hai", ["peanut"]), ("egg fried rice please", []), ("paneer with extra cheese", []), ("coconut chutney", []),
])
def test_allergens_in_message(text, expected):
    assert allergens_in_message(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("under 300 that arrives in 30 minutes", 300), ("under ₹1,200", 1200), ("within 30 minutes", None),
    ("under 200 each for 4 people", None), ("300 ke andar kuch", 300), ("budget is 450", 450),
    ("increase the budget to 500", 500), ("smth light in 200", 200), ("200 mein kuch", 200), ("in 45 min", None), ("order 10 biryanis", None),
])
def test_budget(text, expected):
    assert budget_in_message(text) == expected


def test_other_parsing():
    assert diet_in_message("I am vegetarian") == "veg"
    assert diet_in_message("light jain lunch") == "jain"
    assert diet_in_message("non-veg please") is None
    assert diet_in_message("I'm not vegetarian") is None
    assert minutes_in_message("arrives in 30 minutes") == 30
    assert canonical_allergens(["Peanuts", "groundnut", "Milk", "Tree Nuts"]) == ["dairy", "peanut", "tree_nut"]


@pytest.mark.parametrize("text,expected", [
    ("nope. smth else", True), ("no", True), ("nahi", True), ("something else", True), ("no, I want chinese", True), ("i don't like this", True),
    ("no onions please", False), ("make it two", False), ("yes", False), ("north indian", False), ("something spicy", False),
])
def test_is_no(text, expected):
    assert is_no(text) == expected
