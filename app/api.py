"""REST API for the web app and for the challenge's automated tests."""
import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import agent, services
from .db import Session, User
from .errors import TwiggyError
from .guardrails import canonical_allergens
from .schemas import Diet
from .security import bearer_token, check_password, current_user_id, hash_password, make_token

router = APIRouter(prefix="/api")
Me = Depends(current_user_id)


# ---------- Rate limit (in memory: enough for one server) ----------

_hits: dict[tuple, deque] = defaultdict(deque)


def count_hit(name: str, who: str, per_minute: int) -> None:
    hits, now = _hits[(name, who)], time.time()
    while hits and hits[0] < now - 60:
        hits.popleft()
    if len(hits) >= per_minute:
        raise TwiggyError("RATE_LIMITED", "Too many requests. Wait a minute and try again.", 429)
    hits.append(now)


def rate_limit(name: str, per_minute: int):
    def check(request: Request):
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        count_hit(name, forwarded or request.client.host, per_minute)
    return Depends(check)


# ---------- Accounts ----------

class Profile(BaseModel):
    name: str = Field("", max_length=80)
    address: str = Field("", max_length=300)
    city: str = Field("Bengaluru", max_length=40)
    diet: Diet = "nonveg"
    allergens: list[str] = Field([], max_length=20)
    budget: int = Field(500, ge=1, le=100000)

    @field_validator("allergens")
    @classmethod
    def clean(cls, value):
        return canonical_allergens(value)

    def columns(self) -> dict:
        city, lat, lng = services.resolve_city(self.city)
        address = self.address.strip()
        if not address or address.startswith("City centre, "):   # our own default: keep it in step with the city
            address = f"City centre, {city}"
        return {**self.model_dump(), "city": city, "lat": lat, "lng": lng, "address": address}


class Signup(Profile):
    email: str = Field(max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=200)

    def columns(self) -> dict:
        return {k: v for k, v in super().columns().items() if k != "password"}


class Login(BaseModel):
    email: str
    password: str = Field(max_length=200)


def profile_out(u: User) -> dict:
    return {k: getattr(u, k) for k in ("id", "email", "name", "address", "city", "diet", "allergens", "budget")}


@router.post("/auth/signup", status_code=201, dependencies=[rate_limit("signup", 10)])
def signup(body: Signup):
    user = User(**{**body.columns(), "email": body.email.lower()}, password_hash=hash_password(body.password))
    with Session() as db:
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            raise TwiggyError("EMAIL_TAKEN", "An account with this email already exists.", 409) from None
        return {"token": make_token(user.id), "user": profile_out(user)}


@router.post("/auth/login")
def login(body: Login):
    count_hit("login", body.email.strip().lower(), 10)   # per account: an IP header can be faked
    with Session() as db:
        user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if not check_password(body.password, user and user.password_hash):
        raise TwiggyError("BAD_LOGIN", "Wrong email or password.", 401)
    return {"token": make_token(user.id), "user": profile_out(user)}


@router.post("/eval/token", dependencies=[rate_limit("eval", 120)])
def eval_token(profile: Profile):
    """Required by the challenge: a fresh throwaway user with this profile."""
    user = User(**profile.columns(), email=f"eval-{uuid.uuid4().hex}@eval.invalid")
    with Session() as db:
        db.add(user)
        db.commit()
        return {"token": make_token(user.id, days=40)}


@router.get("/me")
def get_me(user_id: str = Me):
    with Session() as db:
        return profile_out(db.get(User, user_id))


@router.put("/me")
def update_me(body: Profile, user_id: str = Me):
    with Session() as db:
        user = db.get(User, user_id)
        for key, value in body.columns().items():
            setattr(user, key, value)
        db.commit()
        return profile_out(user)


@router.post("/mcp-token")
def mcp_token(user_id: str = Me):
    """A longer-lived token to paste into Cursor, Claude Desktop or MCP Inspector."""
    return {"token": make_token(user_id, days=30)}


# ---------- Commerce ----------

class AddItem(BaseModel):
    dish_id: str
    quantity: int = Field(1, ge=0, le=50)
    mode: str = Field("add", pattern="^(add|set)$")
    replace_cart: bool = False


class Preview(BaseModel):
    max_total: int | None = Field(None, ge=1)


class Place(BaseModel):
    confirmation_id: str


@router.get("/restaurants")
def restaurants(user_id: str = Me, query: str = "", cuisine: str = "", diet: Diet | None = None, max_price: int | None = None,
                min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
                max_spice: int | None = None, sort: str = "rating", limit: int = 10):
    if sort not in ("rating", "price", "eta") or not 1 <= limit <= 20:
        raise TwiggyError("BAD_FILTER", "sort must be rating, price or eta; limit must be 1 to 20.", 422)
    return services.search(user_id, query, cuisine, diet, max_price, min_rating, max_eta_minutes, min_spice, max_spice, None, sort, limit)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user_id: str = Me):
    return services.menu(user_id, restaurant_id)


@router.get("/cart")
def cart(user_id: str = Me):
    return services.cart(user_id)


@router.post("/cart/items")
def add_item(body: AddItem, user_id: str = Me):
    return services.add_to_cart(user_id, body.dish_id, body.quantity, body.mode, body.replace_cart)


@router.delete("/cart")
def clear_cart(user_id: str = Me):
    return services.clear_cart(user_id)


@router.post("/orders/preview")
def preview(body: Preview, user_id: str = Me):
    return services.preview(user_id, body.max_total)


@router.post("/orders")
def place(body: Place, user_id: str = Me):
    return services.place_order(user_id, body.confirmation_id)


@router.get("/orders")
def orders(user_id: str = Me):
    return services.order_list(user_id)


@router.get("/orders/{order_id}")
def order(order_id: str, user_id: str = Me):
    return services.track(user_id, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user_id: str = Me):
    return services.cancel(user_id, order_id)


# ---------- Streams (server-sent events) ----------

def sse(events) -> StreamingResponse:
    async def body():
        async for event in events:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    return StreamingResponse(body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, user_id: str = Me):
    """Pushes the order each time its status changes, until it is delivered or cancelled."""
    current = await asyncio.to_thread(services.track, user_id, order_id)   # 404 before the stream starts

    async def events():
        last, now = None, current
        while True:
            if now.status != last:
                last = now.status
                yield {"type": "status", "order": now.model_dump()}
            if last in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2)
            now = await asyncio.to_thread(services.track, user_id, order_id)
    return sse(events())


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


_busy: set[str] = set()   # users with a chat turn running


@router.post("/chat")
async def chat(body: ChatIn, user_id: str = Me, token: str = Depends(bearer_token)):
    if user_id in _busy:
        raise TwiggyError("BUSY", "Genie is still answering your last message.", 409)
    count_hit("chat", user_id, 20)

    async def events():
        _busy.add(user_id)
        try:
            async for event in agent.run_turn(user_id, token, body.message.strip()):
                yield event
        except Exception:
            logging.exception("chat turn failed")
            yield {"type": "error", "message": "Genie is having trouble right now. Nothing was ordered. Please try again in a minute."}
        finally:
            _busy.discard(user_id)
    return sse(events())


@router.post("/chat/reset", status_code=204)
def chat_reset(user_id: str = Me):
    agent.reset(user_id)
