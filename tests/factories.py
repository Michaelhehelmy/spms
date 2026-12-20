"""Small test-data factories shared across suites.

Keep these thin wrappers over real services so tests exercise production code
paths (no hand-written SQL fixtures unless a test explicitly needs raw rows).
"""

from __future__ import annotations

from app_core import db, services

from tests.helpers import default_stay


def make_room(number: str = "T1", room_type: str = "Test Room", price: float = 100.0) -> int:
    return int(services.add_room(number, room_type, price))


def make_guest(name: str = "Test Guest", phone: str = "", email: str = "") -> int:
    guest_id, _name, _created = services.find_or_create_guest(name, phone, email)
    return int(guest_id)


def make_reservation(
    rate: float = 100.0,
    ci: str | None = None,
    co: str | None = None,
    room_id: int = 1,
    guest: str = "Test Guest",
    deposit: float = 0.0,
) -> int:
    ci, co = default_stay(ci, co)
    return int(services.create_reservation(guest, "Direct", room_id, None, rate, ci, co, deposit))


def make_payment(reservation_id: int, amount: float = 50.0, method: str = "Cash") -> int:
    result = services.record_payment(reservation_id, amount, method)
    if isinstance(result, dict):
        return int(result.get("payment_id") or result.get("id") or 0)
    return int(result or 0)


def make_product(name: str = "Test Product", price: float = 10.0, **extra) -> int:
    from app_core.services import products

    payload = {
        "type": "product",
        "name": name,
        "base_price": price,
        "is_public": 1,
        "is_active": 1,
        **extra,
    }
    conn = db.connect()
    product_id = products._insert_product(conn, payload)
    conn.commit()
    return int(product_id)


def make_order(items: list[dict] | None = None, customer: dict | None = None, **kwargs) -> dict:
    from app_core.services import web_orders

    if not items:
        items = [{"product_id": make_product(), "quantity": 1}]
    return web_orders.create_web_order(
        customer or {"name": "Test Buyer", "email": "buyer@example.com"},
        items,
        **kwargs,
    )
