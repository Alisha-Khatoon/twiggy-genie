"""Passwords (Argon2) and bearer tokens (signed JWTs)."""
import time

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import JWT_SECRET
from .db import Session, User
from .errors import TwiggyError

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("not-a-real-password")
DAY = 86400


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def check_password(password: str, stored: str | None) -> bool:
    # Always verify something, so a missing account takes as long as a wrong password.
    try:
        _hasher.verify(stored or _DUMMY_HASH, password)
        return stored is not None
    except (Argon2Error, InvalidHashError):
        return False


def make_token(user_id: str, days: int = 7) -> str:
    now = int(time.time())
    return jwt.encode({"sub": user_id, "iat": now, "exp": now + days * DAY}, JWT_SECRET, algorithm="HS256")


def read_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=["HS256"], options={"require": ["sub", "exp"]})
    except jwt.PyJWTError:
        return None


_bearer = HTTPBearer(auto_error=False)


def bearer_token(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    if not creds:
        raise TwiggyError("UNAUTHENTICATED", "Log in first.", 401)
    return creds.credentials


def current_user_id(token: str = Depends(bearer_token)) -> str:
    claims = read_token(token)
    if claims:
        with Session() as db:
            if db.get(User, claims["sub"]):
                return claims["sub"]
    raise TwiggyError("UNAUTHENTICATED", "Your session is invalid or has expired. Log in again.", 401)
