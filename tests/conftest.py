import os
import socket
import tempfile
import threading
import time

# Set before the app is imported, so tests never touch your real database.
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-1234"
os.environ["LLM_API_KEY"] = "test"

import httpx
import pytest
import uvicorn

from app import config
from app.main import app


@pytest.fixture(scope="session")
def url():
    """One real server on a free port, shared by every test."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config.MCP_URL = f"http://127.0.0.1:{port}/mcp"
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive(), "the server failed to start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(5)


@pytest.fixture(scope="session")
def client(url):
    with httpx.Client(base_url=url) as c:
        yield c


@pytest.fixture
def new_user(client):
    """new_user(diet="veg", allergens=["peanut"]) -> (user id, auth headers)"""
    from app.security import read_token

    def make(**profile):
        profile = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
        r = client.post("/api/eval/token", json=profile)
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        return read_token(token)["sub"], {"Authorization": f"Bearer {token}"}
    return make


@pytest.fixture
def dish(client):
    """dish(city="Bengaluru", food_type="veg") -> one matching Dish from an open restaurant"""
    from sqlalchemy import select

    from app.db import Dish, Restaurant, Session

    def find(city="Bengaluru", is_open=True, allergen=None, **columns):
        with Session() as db:
            stmt = select(Dish).join(Dish.restaurant).where(Restaurant.city == city, Restaurant.is_open == is_open)
            for key, value in columns.items():
                stmt = stmt.where(getattr(Dish, key) == value)
            for d in db.scalars(stmt.order_by(Dish.id)):
                if allergen is None or allergen in d.allergens:
                    return d
        raise LookupError(columns)
    return find
