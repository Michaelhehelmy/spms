"""Outbound email notifications (SMTP, optional, local-first).

Configuration is environment-only (never stored in the DB):

- ``PM_SMTP_HOST``: SMTP server (unset = email disabled, no network calls)
- ``PM_SMTP_PORT``: default 587 (STARTTLS) / 465 with ``PM_SMTP_SSL=1``
- ``PM_SMTP_USER`` / ``PM_SMTP_PASSWORD``: optional auth
- ``PM_SMTP_FROM``: sender address (defaults to the user or no-reply@localhost)
- ``PM_SMTP_TLS``: ``1``/``0`` to force STARTTLS on/off (default on for 587)
- ``PM_SMTP_SSL``: ``1`` for implicit TLS (port 465)

When unconfigured, :func:`send_email` is a safe no-op returning
``{"sent": False, "reason": "not_configured"}`` so local installs never fail
or open sockets. Order notifications are plain-text summaries of the
persisted order row (see ``services.web_orders``).
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

logger = logging.getLogger(__name__)


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or "").strip()


def is_configured() -> bool:
    return bool(_env("PM_SMTP_HOST"))


def _from_address() -> str:
    return _env("PM_SMTP_FROM") or _env("PM_SMTP_USER") or "no-reply@localhost"


def send_email(to: str, subject: str, text: str, html: str | None = None) -> dict[str, Any]:
    """Send one plain-text (optionally HTML) email; never raises for config gaps."""
    recipient = str(to or "").strip()
    if not recipient:
        return {"sent": False, "reason": "missing_recipient"}
    if not is_configured():
        logger.debug("email: SMTP not configured; skipping %r", subject)
        return {"sent": False, "reason": "not_configured"}
    host = _env("PM_SMTP_HOST")
    use_ssl = _env("PM_SMTP_SSL").lower() in ("1", "true", "yes", "on")
    try:
        port = int(_env("PM_SMTP_PORT", "465" if use_ssl else "587") or (465 if use_ssl else 587))
    except ValueError:
        port = 465 if use_ssl else 587
    user = _env("PM_SMTP_USER")
    password = _env("PM_SMTP_PASSWORD")
    use_tls = _env("PM_SMTP_TLS", "0" if use_ssl else "1").lower() in ("1", "true", "yes", "on")

    msg = EmailMessage()
    msg["From"] = _from_address()
    msg["To"] = recipient
    msg["Subject"] = str(subject or "")
    msg.set_content(str(text or ""))
    if html:
        msg.add_alternative(str(html), subtype="html")

    try:
        # Verified TLS for both implicit TLS (465) and STARTTLS (587): the
        # default context validates the certificate chain and hostname.
        tls_context = ssl.create_default_context()
        if use_ssl:
            client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=20, context=tls_context)
        else:
            client = smtplib.SMTP(host, port, timeout=20)
        with client:
            client.ehlo()
            if use_tls and not use_ssl:
                client.starttls(context=tls_context)
                client.ehlo()
            if user and password:
                client.login(user, password)
            client.send_message(msg)
    except Exception as exc:
        logger.warning("email: send failed to %s: %s", recipient, exc)
        return {"sent": False, "reason": "send_failed", "error": str(exc)}
    return {"sent": True, "to": recipient, "subject": str(subject or "")}


def _money(value: Any, currency: str = "") -> str:
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return f"{amount:.2f} {currency}".strip()


def order_email_body(order: dict[str, Any], *, event: str = "confirmation") -> str:
    """Plain-text summary for order confirmation / status-change emails."""
    currency = str(order.get("currency") or "")
    lines = [
        f"Order {order.get('order_number') or order.get('id')}",
        f"Status: {order.get('order_status')}",
        f"Fulfillment: {order.get('fulfillment_type')}",
        "",
    ]
    for item in order.get("items") or []:
        lines.append(
            f"- {item.get('item_name')} x{item.get('quantity')} @ {_money(item.get('unit_price'), currency)}"
        )
    lines.extend(
        [
            "",
            f"Subtotal: {_money(order.get('subtotal'), currency)}",
            f"Tax: {_money(order.get('tax_total'), currency)}",
            f"Total: {_money(order.get('total'), currency)}",
            "",
        ]
    )
    if event == "confirmation":
        lines.append("We received your order and will contact you about payment and fulfillment.")
    elif event == "status_change":
        lines.append(f"Your order status changed to: {order.get('order_status')}.")
    elif event == "abandoned":
        lines.append("You still have an unpaid order. Reply to this email if you need help completing it.")
    return "\n".join(lines)


def notify_order(order: dict[str, Any], *, event: str = "confirmation") -> dict[str, Any]:
    """Email the order's customer about an event (no-op without an address/config)."""
    to = str((order or {}).get("customer_email") or "").strip()
    if not to:
        return {"sent": False, "reason": "missing_recipient"}
    subject = f"Order {order.get('order_number') or order.get('id')} - {event.replace('_', ' ')}"
    return send_email(to, subject, order_email_body(order, event=event))
