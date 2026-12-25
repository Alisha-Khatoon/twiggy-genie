"""Moves orders through PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED."""
import asyncio
import logging
import time

from sqlalchemy import select, update

from .config import SIM_SPEED, SIM_STEPS
from .db import Order, Session

NEXT = {"PLACED": "ACCEPTED", "ACCEPTED": "PREPARING", "PREPARING": "OUT_FOR_DELIVERY", "OUT_FOR_DELIVERY": "DELIVERED"}
_active = True   # start True so orders left over from before a restart are picked up


def wake() -> None:
    global _active
    _active = True


def advance(order: Order, now: float) -> bool:
    """Apply every step that is due. Works from timestamps, so nothing is lost if the server slept."""
    history = list(order.history)
    status = order.status
    while status in NEXT and now >= (due := history[-1]["at"] + SIM_STEPS[status] / SIM_SPEED):
        status = NEXT[status]
        history.append({"status": status, "at": due})
    changed = status != order.status
    if changed:
        order.status, order.history = status, history
    return changed


def tick() -> int:
    """Advance all live orders once. Returns how many are still live."""
    with Session() as db:
        live = 0
        for order in db.scalars(select(Order).where(Order.status.in_(NEXT))):
            before = order.status
            changed = advance(order, time.time())
            values = {"status": order.status, "history": order.history}
            live += order.status in NEXT
            db.expunge(order)
            if changed:   # only if nobody (e.g. a cancel) changed it meanwhile
                db.execute(update(Order).where(Order.id == order.id, Order.status == before).values(**values))
        db.commit()
        return live


async def run() -> None:
    """Background loop. Touches the database only while an order is live, so a free Neon DB can sleep."""
    global _active
    while True:
        if _active:
            _active = False
            try:
                if await asyncio.to_thread(tick):
                    _active = True
            except Exception:
                logging.exception("simulator tick failed")
                _active = True
        await asyncio.sleep(2)
