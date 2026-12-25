"""Typed shapes returned by the commerce layer. The MCP output schemas are generated from these."""
from typing import Literal

from pydantic import BaseModel, Field

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
Status = Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]


class DishOut(BaseModel):
    dish_id: str
    name: str
    food_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(description="0 (none) to 5 (very hot)")
    allergens: list[str]
    price: int = Field(description="Rupees")
    rating: float
    eta_minutes: int = Field(description="Prep time plus travel time to the user's address")


class RestaurantOut(BaseModel):
    restaurant_id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    open_hours: str
    distance_km: float


class RestaurantHit(RestaurantOut):
    matching_dishes: list[DishOut]


class SearchResult(BaseModel):
    status: Literal["FOUND", "CLOSEST_MATCHES", "NOT_ON_TWIGGY", "NOT_IN_CITY", "CLOSED_NOW", "BLOCKED_BY_PROFILE", "OUTSIDE_FILTERS"] = Field(
        description="Why the search came out this way. Tell the user this reason and no other")
    restaurants: list[RestaurantHit]
    total_matching_dishes: int
    note: str


class MenuResult(BaseModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]
    hidden_unsafe_count: int = Field(description="Dishes left out because of the user's diet or allergens")


class CartLine(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int


class CartOut(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[CartLine]
    total: int
    eta_minutes: int | None


class PreviewOut(BaseModel):
    confirmation_id: str = Field(description="Pass to place_order, only after the user says yes to this preview")
    expires_in_seconds: int
    cart: CartOut
    delivery_address: str
    requires_second_confirmation: bool
    warnings: list[str]


class OrderOut(BaseModel):
    order_id: str
    status: Status
    restaurant_name: str
    items: list[CartLine]
    total: int
    eta_minutes: int
    history: list[dict]


class PlaceResult(BaseModel):
    placed: bool = Field(description="True only if an order now exists")
    order: OrderOut | None = None
    next_confirmation_id: str | None = Field(None, description="Set when the user must be asked a second time")
    message: str
