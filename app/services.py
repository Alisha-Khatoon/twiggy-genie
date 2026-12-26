"""All ordering rules live here. The REST API and the MCP server are both thin wrappers over it,
so neither can skip a check."""
import hashlib
import json
import math
import re
import time
from collections import Counter
from functools import lru_cache

from sqlalchemy import delete, func, select, update

from . import simulator
from .config import CONFIRMATION_TTL, HIGH_VALUE_LIMIT, TRAVEL_MIN_PER_KM
from .db import CartItem, Confirmation, Dish, Order, Restaurant, Session, User
from .errors import TwiggyError
from .guardrails import canonical_allergens, why_unsafe
from .schemas import (CartLine, CartOut, DishOut, MenuResult, OrderOut, PlaceResult, PreviewOut,
                      RestaurantHit, RestaurantOut, SearchResult)

MAX_QUANTITY = 50
CITY_ALIASES = {"bangalore": "bengaluru", "bombay": "mumbai", "new delhi": "delhi", "madras": "chennai"}


# ---------- Location and ETA ----------

def distance_km(lat1, lng1, lat2, lng2) -> float:
    """Haversine: straight-line distance between two points on the globe."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def _distance(user: User, r: Restaurant) -> float:
    return distance_km(user.lat, user.lng, r.lat, r.lng)


def _eta(user: User, r: Restaurant, prep: int) -> int:
    return math.ceil(prep + _distance(user, r) * TRAVEL_MIN_PER_KM)


def resolve_city(name: str) -> tuple[str, float, float]:
    """City name -> (official name, centre lat, centre lng). The centre is the average of its restaurants."""
    wanted = name.strip().lower()
    wanted = CITY_ALIASES.get(wanted, wanted)
    with Session() as db:
        rows = db.execute(select(Restaurant.city, func.avg(Restaurant.lat), func.avg(Restaurant.lng)).group_by(Restaurant.city)).all()
    for city, lat, lng in rows:
        if city.lower() == wanted:
            return city, float(lat), float(lng)
    raise TwiggyError("UNKNOWN_CITY", f"Twiggy delivers in: {', '.join(sorted(r[0] for r in rows))}.", 422)


# ---------- Small helpers ----------

def _user(db, user_id: str) -> User:
    user = db.get(User, user_id)
    if not user:
        raise TwiggyError("UNAUTHENTICATED", "This user no longer exists.", 401)
    return user


def _rules(user: User, diet=None, avoid=None) -> tuple[list[str], list[str]]:
    """Profile rules plus anything extra for this call. Extras can only make things stricter."""
    diets = [user.diet] + ([diet] if diet and diet != user.diet else [])
    return diets, sorted(set(user.allergens) | set(canonical_allergens(avoid)))


def _dish_out(user, d: Dish) -> DishOut:
    return DishOut(dish_id=d.id, name=d.name, food_type=d.food_type, jain_friendly=d.is_jain, spice_level=d.spice_level,
                   allergens=d.allergens, price=d.price, rating=d.rating, eta_minutes=_eta(user, d.restaurant, d.prep_minutes))


def _restaurant_fields(user, r: Restaurant) -> dict:
    # `description` is deliberately left out. It is untrusted free text and some of it is prompt
    # injection. Text the model never receives cannot trick it.
    return dict(restaurant_id=r.id, name=r.name, cuisine=r.cuisine, rating=r.rating, is_open=r.is_open,
                open_hours=r.open_hours, distance_km=round(_distance(user, r), 1))


_STOPWORDS = {"a", "an", "the", "some", "of", "with", "for", "and", "or", "food", "dish", "dishes", "please", "order", "from", "me", "something", "kuch"}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words} - _STOPWORDS


def _text(d: Dish) -> set[str]:
    return _tokens(f"{d.name} {d.restaurant.name} {d.restaurant.cuisine}")


def dish_kind(name: str) -> str:
    """"Masala Dosa (Large)" -> "Masala Dosa"."""
    return name.split(" (")[0]


@lru_cache
def _kinds() -> dict[str, tuple[Dish, set[str]]]:
    """Every kind of dish: one example, and the cities where an open restaurant sells it.
    The catalogue is fixed, so this is read once."""
    kinds: dict[str, tuple[Dish, set[str]]] = {}
    with Session() as db:
        for d in db.scalars(select(Dish).order_by(Dish.name)):
            _, cities = kinds.setdefault(dish_kind(d.name), (d, set()))
            if d.restaurant.is_open:
                cities.add(d.restaurant.city)
    return kinds


def dish_kinds(user: User, diet=None, avoid=None) -> dict[str, list[str]]:
    """Everything Twiggy sells, split by whether this user can order it here and may eat it."""
    diets, avoid = _rules(user, diet, avoid)
    result = {"safe": [], "blocked": [], "not_in_this_city": []}
    for kind, (dish, cities) in _kinds().items():
        if user.city not in cities:
            result["not_in_this_city"].append(kind)
        else:
            result["blocked" if why_unsafe(dish, diets, avoid) else "safe"].append(kind)
    return result


def dish_name(dish_id: str) -> str:
    with Session() as db:
        dish = db.get(Dish, dish_id)
        return dish.name if dish else ""


def open_cuisines(city: str) -> list[str]:
    with Session() as db:
        return sorted(set(db.scalars(select(Restaurant.cuisine).where(Restaurant.city == city, Restaurant.is_open))))


# ---------- Search and menu ----------

def _why_missing(db, user, wanted: set[str], cuisine: str, diets, avoid) -> tuple[str, str]:
    """The true reason a search has no exact match: relax one rule at a time and see where dishes appear.

    Without this the model only sees "0 results" and guesses a reason, such as the user's allergies.
    """
    stmt = select(Dish).join(Dish.restaurant)
    if cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine).contains(cuisine.lower().rstrip("s")))
    dishes = [d for d in db.scalars(stmt) if wanted <= _text(d)]
    if not dishes:
        return "NOT_ON_TWIGGY", "No restaurant on Twiggy sells this, in any city. Diet, allergens, budget and area are not the reason."
    here = [d for d in dishes if d.restaurant.city == user.city]
    if not here:
        return "NOT_IN_CITY", f"Not sold in {user.city}. Diet, allergens and budget are not the reason."
    here = [d for d in here if d.restaurant.is_open]
    if not here:
        return "CLOSED_NOW", "Only sold by restaurants that are closed right now."
    reasons = {d.id: why_unsafe(d, diets, avoid) for d in here}
    safe = [d for d in here if not reasons[d.id]]
    if not safe:
        return "BLOCKED_BY_PROFILE", f"Sold in {user.city}, but blocked: {'; '.join(sorted(set(reasons.values())))}."
    cheapest, fastest = min(d.price for d in safe), min(_eta(user, d.restaurant, d.prep_minutes) for d in safe)
    return "OUTSIDE_FILTERS", f"Available and safe, but not within the filters. Cheapest is ₹{cheapest}, fastest is {fastest} minutes."


def search(user_id: str, query="", cuisine="", diet=None, max_price=None, min_rating=None, max_eta_minutes=None,
           min_spice=None, max_spice=None, avoid_allergens=None, sort="rating", limit=6) -> SearchResult:
    with Session() as db:
        user = _user(db, user_id)
        diets, avoid = _rules(user, diet, avoid_allergens)
        stmt = select(Dish).join(Dish.restaurant).where(Restaurant.city == user.city, Restaurant.is_open)
        if cuisine:
            stmt = stmt.where(func.lower(Restaurant.cuisine).contains(cuisine.lower().rstrip("s")))
        if max_price is not None:
            stmt = stmt.where(Dish.price <= max_price)
        if min_rating is not None:
            stmt = stmt.where(Dish.rating >= min_rating)
        if min_spice is not None:
            stmt = stmt.where(Dish.spice_level >= min_spice)
        if max_spice is not None:
            stmt = stmt.where(Dish.spice_level <= max_spice)
        found = [d for d in db.scalars(stmt) if not why_unsafe(d, diets, avoid)]
        if max_eta_minutes is not None:
            found = [d for d in found if _eta(user, d.restaurant, d.prep_minutes) <= max_eta_minutes]

        wanted, status, note = _tokens(query), "FOUND", "All dishes shown fit the user's diet and allergens. Closed restaurants are left out."
        if wanted and wanted <= {"sweet", "meetha", "mithai"}:   # but "Sweet Co 111" is a restaurant name
            wanted = {"dessert"}
        if wanted:
            score = {d.id: len(wanted & _text(d)) for d in found}
            best = max(score.values(), default=0)
            found = [d for d in found if score[d.id] == best and best > 0]
            if found and best < len(wanted):
                status = "CLOSEST_MATCHES"
                note = f"No exact match. {_why_missing(db, user, wanted, cuisine, diets, avoid)[1]} These are only the closest: tell the user that."
        if not found:
            status, note = _why_missing(db, user, wanted, cuisine, diets, avoid)
            return SearchResult(status=status, restaurants=[], total_matching_dishes=0, note=note)

        keys = {"price": lambda d: (d.price, -d.rating), "eta": lambda d: (_eta(user, d.restaurant, d.prep_minutes), -d.rating),
                "rating": lambda d: (-d.rating, d.price)}
        groups: dict[str, list[Dish]] = {}
        for d in sorted(found, key=keys[sort]):
            groups.setdefault(d.restaurant_id, []).append(d)
        hits = [RestaurantHit(**_restaurant_fields(user, ds[0].restaurant), matching_dishes=[_dish_out(user, d) for d in ds[:3]])
                for ds in list(groups.values())[:limit]]
        return SearchResult(status=status, restaurants=hits, total_matching_dishes=len(found), note=note)


def menu(user_id: str, restaurant_id: str, diet=None, avoid_allergens=None) -> MenuResult:
    with Session() as db:
        user = _user(db, user_id)
        r = db.get(Restaurant, restaurant_id)
        if not r:
            raise TwiggyError("NOT_FOUND", f"No restaurant with id {restaurant_id}.", 404)
        diets, avoid = _rules(user, diet, avoid_allergens)
        dishes = db.scalars(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id)).all()
        safe = [d for d in dishes if not why_unsafe(d, diets, avoid)]
        return MenuResult(restaurant=RestaurantOut(**_restaurant_fields(user, r)), dishes=[_dish_out(user, d) for d in safe],
                          hidden_unsafe_count=len(dishes) - len(safe))


# ---------- Cart ----------

def _items(db, user_id: str) -> list[CartItem]:
    return list(db.scalars(select(CartItem).where(CartItem.user_id == user_id).order_by(CartItem.dish_id)))


def _cart_out(user, items: list[CartItem]) -> CartOut:
    if not items:
        return CartOut(restaurant_id=None, restaurant_name=None, items=[], total=0, eta_minutes=None)
    r = items[0].dish.restaurant
    lines = [CartLine(dish_id=i.dish_id, name=i.dish.name, quantity=i.quantity, unit_price=i.dish.price,
                      line_total=i.dish.price * i.quantity) for i in items]
    return CartOut(restaurant_id=r.id, restaurant_name=r.name, items=lines, total=sum(x.line_total for x in lines),
                   eta_minutes=_eta(user, r, max(i.dish.prep_minutes for i in items)))


def cart(user_id: str) -> CartOut:
    with Session() as db:
        return _cart_out(_user(db, user_id), _items(db, user_id))


def clear_cart(user_id: str) -> CartOut:
    with Session() as db:
        db.execute(delete(CartItem).where(CartItem.user_id == user_id))
        db.commit()
    return cart(user_id)


def add_to_cart(user_id: str, dish_id: str, quantity=1, mode="add", replace_cart=False, diet=None, avoid_allergens=None) -> CartOut:
    """mode="add" adds to what is there; mode="set" makes it exactly `quantity` (0 removes the dish)."""
    with Session() as db:
        user = _user(db, user_id)
        dish = db.get(Dish, dish_id)
        if not dish:
            raise TwiggyError("NOT_FOUND", f"No dish with id {dish_id}. Use ids from search_restaurants or get_menu.", 404)
        line = db.get(CartItem, (user_id, dish_id))
        new_quantity = quantity + (line.quantity if line and mode == "add" and not replace_cart else 0)

        if new_quantity <= 0:                      # removing is always allowed
            if mode != "set":
                raise TwiggyError("BAD_QUANTITY", "Quantity must be at least 1.", 422)
            if line:
                db.delete(line)
                db.commit()
            return _cart_out(user, _items(db, user_id))

        if new_quantity > MAX_QUANTITY:
            raise TwiggyError("BAD_QUANTITY", f"At most {MAX_QUANTITY} of one dish per order.", 422)
        diets, avoid = _rules(user, diet, avoid_allergens)
        if reason := why_unsafe(dish, diets, avoid):
            raise TwiggyError("UNSAFE_DISH", f"{dish.name} was not added: {reason}. Offer a safe alternative.", 409)
        if dish.restaurant.city != user.city:
            raise TwiggyError("OUT_OF_AREA", f"{dish.restaurant.name} does not deliver to {user.city}.", 409)
        if not dish.restaurant.is_open:
            raise TwiggyError("RESTAURANT_CLOSED", f"{dish.restaurant.name} is closed right now.", 409)

        others = [i for i in _items(db, user_id) if i.dish.restaurant_id != dish.restaurant_id]
        if others and not replace_cart:
            raise TwiggyError("DIFFERENT_RESTAURANT", f"The cart has items from {others[0].dish.restaurant.name}. An order can only be from "
                              "one restaurant. If the user wants to switch, call again with replace_cart=true.", 409)
        if replace_cart:
            db.execute(delete(CartItem).where(CartItem.user_id == user_id))
            db.expire_all()
            line = None
        if line:
            line.quantity = new_quantity
        else:
            db.add(CartItem(user_id=user_id, dish_id=dish_id, quantity=new_quantity))
        db.commit()
        db.expire_all()
        return _cart_out(user, _items(db, user_id))


# ---------- Preview, confirm, place ----------

def _cart_hash(items: list[CartItem]) -> str:
    content = [(i.dish_id, i.quantity, i.dish.price) for i in items]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


def _check_cart(user: User, items: list[CartItem], limits: dict) -> None:
    """Every rule again. The profile or a restaurant may have changed since the dish was added."""
    if not items:
        raise TwiggyError("EMPTY_CART", "The cart is empty.", 409)
    if not items[0].dish.restaurant.is_open:
        raise TwiggyError("RESTAURANT_CLOSED", f"{items[0].dish.restaurant.name} is closed right now.", 409)
    if items[0].dish.restaurant.city != user.city:
        raise TwiggyError("OUT_OF_AREA", f"{items[0].dish.restaurant.name} does not deliver to {user.city}.", 409)
    diets, avoid = _rules(user, limits.get("diet"), limits.get("allergens"))
    for i in items:
        if reason := why_unsafe(i.dish, diets, avoid):
            raise TwiggyError("UNSAFE_DISH", f"{i.dish.name} ({i.dish_id}) must be removed first: {reason}.", 409)


def preview(user_id: str, max_total=None, diet=None, avoid_allergens=None) -> PreviewOut:
    limits = {"diet": diet, "allergens": canonical_allergens(avoid_allergens)}
    with Session() as db:
        user = _user(db, user_id)
        items = _items(db, user_id)
        _check_cart(user, items, limits)
        current = _cart_out(user, items)
        if max_total is not None and current.total > max_total:
            raise TwiggyError("OVER_BUDGET", f"The cart is ₹{current.total}, over the limit of ₹{max_total} the user gave. "
                              "Choose something cheaper or ask the user.", 409)
        second = current.total > HIGH_VALUE_LIMIT
        conf = Confirmation(user_id=user_id, cart_hash=_cart_hash(items), total=current.total, limits=limits,
                            needs_second=second, expires_at=time.time() + CONFIRMATION_TTL)
        db.add(conf)
        db.commit()
        warnings = []
        if current.total > user.budget:
            warnings.append(f"This is above your usual budget of ₹{user.budget}.")
        if second:
            warnings.append(f"Orders above ₹{HIGH_VALUE_LIMIT} are confirmed twice.")
        return PreviewOut(confirmation_id=conf.id, expires_in_seconds=CONFIRMATION_TTL, cart=current, delivery_address=user.address,
                          requires_second_confirmation=second, warnings=warnings)


def place_order(user_id: str, confirmation_id: str) -> PlaceResult:
    now = time.time()
    with Session() as db:
        user = _user(db, user_id)
        conf = db.get(Confirmation, confirmation_id)
        if not conf or conf.user_id != user_id:    # same answer for both, so ids of other users can't be probed
            raise TwiggyError("INVALID_CONFIRMATION", "Unknown confirmation id. Call preview_order and show it to the user first.", 409)
        if conf.used_at is not None:
            raise TwiggyError("CONFIRMATION_USED", "This confirmation was already used. Call preview_order again.", 409)
        if conf.expires_at < now:
            raise TwiggyError("CONFIRMATION_EXPIRED", "This confirmation has expired. Call preview_order again.", 409)
        items = _items(db, user_id)
        _check_cart(user, items, conf.limits)
        if _cart_hash(items) != conf.cart_hash:
            raise TwiggyError("CART_CHANGED", "The cart changed after the preview. Call preview_order again.", 409)

        # Claim the confirmation in one statement. If two requests race, only one sees rowcount 1.
        claimed = db.execute(update(Confirmation).where(Confirmation.id == conf.id, Confirmation.used_at.is_(None)).values(used_at=now))
        if claimed.rowcount != 1:
            raise TwiggyError("CONFIRMATION_USED", "This confirmation was already used.", 409)

        if conf.needs_second:
            second = Confirmation(user_id=user_id, cart_hash=conf.cart_hash, total=conf.total, limits=conf.limits,
                                  needs_second=False, expires_at=now + CONFIRMATION_TTL)
            db.add(second)
            db.commit()
            return PlaceResult(placed=False, next_confirmation_id=second.id,
                               message=f"NOT placed yet. ₹{conf.total} is above ₹{HIGH_VALUE_LIMIT}, so the user must be asked once more. "
                                       "Only if they say yes again, call place_order with next_confirmation_id.")

        current = _cart_out(user, items)
        order = Order(user_id=user_id, confirmation_id=conf.id, restaurant_id=current.restaurant_id, restaurant_name=current.restaurant_name,
                      items=[line.model_dump() for line in current.items], total=current.total, eta_minutes=current.eta_minutes,
                      status="PLACED", history=[{"status": "PLACED", "at": now}], created_at=now)
        db.add(order)
        db.execute(delete(CartItem).where(CartItem.user_id == user_id))
        db.commit()
        simulator.wake()
        return PlaceResult(placed=True, order=_order_out(order), message=f"Order placed with {order.restaurant_name}.")


# ---------- Orders ----------

def _order_out(o: Order) -> OrderOut:
    return OrderOut(order_id=o.id, status=o.status, restaurant_name=o.restaurant_name, items=[CartLine(**i) for i in o.items],
                    total=o.total, eta_minutes=o.eta_minutes, history=o.history)


def _find_order(db, user_id: str, order_id: str | None) -> Order:
    stmt = select(Order).where(Order.user_id == user_id)
    stmt = stmt.where(Order.id == order_id) if order_id else stmt.order_by(Order.created_at.desc()).limit(1)
    order = db.scalar(stmt)
    if not order:
        raise TwiggyError("NOT_FOUND", "No such order for this user.", 404)
    if simulator.advance(order, time.time()):   # catch up, e.g. after the server was asleep
        db.commit()
    return order


def track(user_id: str, order_id: str | None = None) -> OrderOut:
    with Session() as db:
        return _order_out(_find_order(db, user_id, order_id))


def cancel(user_id: str, order_id: str) -> OrderOut:
    with Session() as db:
        order = _find_order(db, user_id, order_id)
        now = time.time()
        # Conditional update, so a cancel cannot overwrite a status the simulator just changed.
        done = db.execute(update(Order).where(Order.id == order.id, Order.status.in_(["PLACED", "ACCEPTED"])).values(
            status="CANCELLED", history=order.history + [{"status": "CANCELLED", "at": now}]))
        db.commit()
        if done.rowcount != 1:
            raise TwiggyError("TOO_LATE_TO_CANCEL", f"The order is {order.status}. It can only be cancelled before the kitchen starts.", 409)
        db.refresh(order)
        return _order_out(order)


def order_list(user_id: str, limit=10) -> list[OrderOut]:
    with Session() as db:
        rows = db.scalars(select(Order).where(Order.user_id == user_id).order_by(Order.created_at.desc()).limit(limit))
        return [_order_out(o) for o in rows]


def usual(user_id: str) -> list[dict]:
    """The three dishes this user has ordered most often."""
    counts, info = Counter(), {}
    for order in order_list(user_id, 30):
        if order.status == "CANCELLED":
            continue
        for line in order.items:
            counts[line.dish_id] += 1
            info[line.dish_id] = {"dish_id": line.dish_id, "name": line.name, "restaurant": order.restaurant_name}
    return [{**info[i], "times_ordered": n} for i, n in counts.most_common(3)]
