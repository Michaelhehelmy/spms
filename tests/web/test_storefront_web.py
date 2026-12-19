"""Storefront (catalog/cart/checkout/order) and orders dashboard web tests."""

from __future__ import annotations

from app_core import db, services
from app_core.services import products
from tests.web.conftest import set_session


def _public_product(name="Trail Snack", price=12.5):
    services.set_setting("public_page_enabled", "true")
    conn = db.connect()
    pid = products._insert_product(
        conn,
        {
            "type": "product",
            "name": name,
            "description": "Tasty snack for the trail",
            "base_price": price,
            "is_public": 1,
            "is_active": 1,
            "track_stock": 1,
            "stock_qty": 10,
            "category": "Snacks",
        },
    )
    conn.commit()
    return pid


def test_public_catalog_and_product_page(client):
    pid = _public_product()
    r = client.get("/public/catalog")
    assert r.status_code == 200
    assert "Trail Snack" in r.text

    api = client.get("/api/public/products")
    assert api.status_code == 200
    body = api.json()
    assert body["ok"] is True
    assert [p["id"] for p in body["products"]] == [pid]

    detail = client.get(f"/public/catalog/{pid}")
    assert detail.status_code == 200
    assert "Trail Snack" in detail.text
    assert client.get("/public/catalog/999999").status_code == 404


def test_public_catalog_filters(client):
    _public_product("Alpha Snack")
    _public_product("Beta Drink")
    r = client.get("/public/catalog", params={"q": "Alpha"})
    assert "Alpha Snack" in r.text and "Beta Drink" not in r.text
    r = client.get("/public/catalog", params={"category": "Snacks"})
    assert "Alpha Snack" in r.text
    r = client.get("/public/catalog", params={"type": "service"})
    assert "Alpha Snack" not in r.text


def test_storefront_cart_and_checkout(client):
    pid = _public_product()
    csrf = set_session(client, unlocked=False)
    add = client.post(
        "/public/cart/add",
        data={"csrf": csrf, "product_id": pid, "qty": 2},
        follow_redirects=False,
    )
    assert add.status_code in (302, 303)
    cart = client.get("/public/cart")
    assert cart.status_code == 200 and "Trail Snack" in cart.text

    upd = client.post("/public/cart/update", data={"csrf": csrf, "product_id": pid, "qty": 3})
    assert upd.status_code in (302, 303)
    assert "Trail Snack" in client.get("/public/cart").text

    checkout = client.get("/public/checkout")
    assert checkout.status_code == 200

    submit = client.post(
        "/public/checkout",
        data={
            "csrf": csrf,
            "customer_name": "Carol",
            "customer_email": "carol@example.com",
            "customer_phone": "555",
            "fulfillment_type": "pickup",
            "notes": "test order",
        },
        follow_redirects=False,
    )
    assert submit.status_code in (302, 303)
    location = submit.headers["location"]
    assert location.startswith("/public/order/WEB-")

    order_page = client.get(location)
    assert order_page.status_code == 200
    assert "Carol" in order_page.text
    # Wrong contact cannot read the order.
    number = location.split("/public/order/")[1].split("?")[0]
    assert client.get(f"/public/order/{number}", params={"contact": "wrong@example.com"}).status_code == 404
    # Cart is cleared after checkout.
    assert "Trail Snack" not in client.get("/public/cart").text

    # Manager dashboard sees it when unlocked.
    assert client.get("/orders", follow_redirects=False).status_code in (302, 303)
    set_session(client, unlocked=True)
    dash = client.get("/orders")
    assert dash.status_code == 200
    assert "WEB-" in dash.text


def test_storefront_cart_remove(client):
    pid = _public_product()
    csrf = set_session(client, unlocked=False)
    client.post("/public/cart/add", data={"csrf": csrf, "product_id": pid, "qty": 1})
    client.post("/public/cart/remove", data={"csrf": csrf, "product_id": pid})
    assert "Trail Snack" not in client.get("/public/cart").text


def test_metrics_endpoint(client):
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "spms_up" in r.text
    assert "spms_http_requests_total" in r.text


def test_traceparent_propagates_through_web(client):
    incoming = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    r = client.get("/metrics", headers={"traceparent": incoming})
    assert r.status_code == 200
    out = r.headers.get("traceparent", "")
    assert out.startswith("00-4bf92f3577b34da6a3ce929d0e0e4736-")
    assert r.headers.get("x-request-id")


def test_catalog_renders_product_images(client):
    services.set_setting("public_page_enabled", "true")
    conn = db.connect()
    pid = products._insert_product(
        conn,
        {
            "type": "product",
            "name": "Photo Item",
            "base_price": 5,
            "is_public": 1,
            "is_active": 1,
            "configuration": {
                "image_path": "tenants/local-default/media/pic.webp",
                "gallery": ["tenants/local-default/media/g1.webp", "tenants/local-default/media/g2.webp"],
            },
        },
    )
    conn.commit()
    listing = client.get("/public/catalog")
    assert listing.status_code == 200
    assert 'src="/media/tenants/local-default/media/pic.webp"' in listing.text
    detail = client.get(f"/public/catalog/{pid}")
    assert "g1.webp" in detail.text and "g2.webp" in detail.text
