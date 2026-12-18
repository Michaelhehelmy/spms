"""Intent routing/classification helpers (deterministic + optional local ML)."""

from __future__ import annotations

import difflib
import logging
import re
from collections import defaultdict

from .common import (
    INTENT_LABELS,
    _norm_text,
    _token_set,
    extract_slots,
)
from . import feedback as feedback_mod

logger = logging.getLogger(__name__)

# ── Weighted rule NLU (no deps) ──────────────────────────────────────────────


def _has_any(tl, keys):
    for k in keys:
        c = (k or "").lower()
        if not c:
            continue
        # avoid substring false positives for short tokens (hi in this, vat in reservation, etc.)
        if re.fullmatch(r"[a-z0-9&/\-']{1,4}", c) or c in (
            "hi",
            "hey",
            "pl",
            "vat",
            "adr",
            "kpi",
            "occ",
            "pnl",
            "ops",
            "pos",
        ):
            if re.search(r"(?<![a-z0-9])" + re.escape(c) + r"(?![a-z0-9])", tl):
                return True
        elif c in tl:
            return True
    return False


_INTENT_CUES = {
    "greeting_smalltalk": (
        1.1,
        [
            "hi",
            "hello",
            "hey",
            "good morning",
            "good afternoon",
            "good evening",
            "thanks",
            "thank you",
            "thx",
            "how are you",
            "who are you",
            "what's up",
            "whats up",
        ],
    ),
    "capabilities_help": (
        1.5,
        [
            "what can you do",
            "how can you help",
            "capabilities",
            "your abilities",
            "menu of queries",
            "what tools",
            "how do i phrase",
            "boundaries",
            "assist day to day",
        ],
    ),
    "property_stats": (
        1.4,
        [
            "how many guests",
            "number of guests",
            "total guests",
            "guest count",
            "guests do i have",
            "guests do we have",
            "how many customers",
            "how many reservations",
            "number of reservations",
            "total reservations",
            "reservation count",
            "how many rooms",
            "number of rooms",
            "total rooms",
            "how many bookings",
            "quick stats",
            "property stats",
            "overall stats",
        ],
    ),
    "today_ops": (
        1.4,
        [
            "today's ops",
            "todays ops",
            "ops today",
            "today snapshot",
            "morning briefing",
            "what's happening today",
            "whats happening today",
            "arrivals today",
            "departures today",
            "in-house now",
            "in house now",
            "front desk today",
            "front desk summary",
            "front desk ops",
        ],
    ),
    "front_desk_arrivals": (
        1.35,
        [
            "arrivals list",
            "who is arriving",
            "arrivals for",
            "expected arrivals",
            "arriving today",
            "arriving guests",
            "due to arrive",
            "not checked in arrivals",
        ],
    ),
    "front_desk_departures": (
        1.35,
        [
            "departures list",
            "who is departing",
            "departures for",
            "expected departures",
            "departing today",
            "checking out today",
            "due to depart",
            "not checked out departures",
        ],
    ),
    "front_desk_in_house": (
        1.35,
        [
            "in-house list",
            "in house list",
            "who is in house",
            "stayovers",
            "stayover list",
            "current in-house guests",
            "checked in guests list",
        ],
    ),
    "business_partner_briefing": (
        1.5,
        [
            "business partner",
            "partner briefing",
            "business briefing",
            "executive briefing",
            "how is the business",
            "how's the business",
            "hows the business",
            "advise me",
            "what should i focus on",
            "priorities for me",
            "recommendations",
            "opportunities and risks",
            "partner view",
        ],
    ),
    "decision_support": (
        1.3,
        [
            "decision support",
            "kpi",
            "how are we doing",
            "manager's overview",
            "manager’s overview",
            "executive snapshot",
            "signals",
            "warning signs",
            "strengths and risks",
            "actionable insights",
            "briefing me",
            "performance indicators",
            "what needs attention",
            "key metrics",
            "areas of concern",
            "business health",
            "performance summary",
            "any risks",
            "what should i worry about",
        ],
    ),
    "compare_periods": (
        1.4,
        [
            "compare",
            "vs last",
            "versus last",
            "this month vs",
            "compared to last",
            "trend vs",
            "previous period",
            "month over month",
        ],
    ),
    "outstanding_balances": (
        1.4,
        [
            "who owes",
            "outstanding balance",
            "outstanding balances",
            "unpaid",
            "who hasn't paid",
            "who hasnt paid",
            "amount due overall",
            "receivables",
            "money owed",
            "collectables",
            "overdue",
            "accounts receivable",
        ],
    ),
    "inventory_alerts": (
        1.4,
        [
            "low stock",
            "running low",
            "out of stock",
            "negative stock",
            "overstock",
            "inventory alert",
            "inventory alerts",
            "restock",
            "stock warnings",
            "what's low",
            "whats low",
        ],
    ),
    "top_selling_items": (
        1.4,
        [
            "top selling",
            "best seller",
            "best sellers",
            "most sold",
            "top items sold",
            "popular items",
            "what sells most",
            "top pos items",
        ],
    ),
    "expenses_summary": (
        1.3,
        [
            "expense breakdown",
            "expenses by category",
            "spending breakdown",
            "cost breakdown",
            "operating expenses summary",
            "where did we spend",
        ],
    ),
    "sales_breakdown": (
        1.3,
        [
            "sales breakdown",
            "revenue breakdown",
            "pos breakdown",
            "sales by item",
            "sales by category",
            "revenue mix",
            "how did guests pay breakdown",
        ],
    ),
    "reservation_pipeline": (
        1.3,
        [
            "reservation pipeline",
            "upcoming arrivals",
            "upcoming reservations",
            "bookings pipeline",
            "reservations by status",
            "future bookings",
        ],
    ),
    "reservation_search": (
        1.4,
        [
            "find reservation",
            "search reservation",
            "search reservations",
            "look up reservation",
            "list reservations",
            "show reservations",
            "reservations for",
            "booking search",
            "find booking",
            "search booking",
            "reservation list",
            "recent reservations",
        ],
    ),
    "housekeeping_summary": (
        1.3,
        ["housekeeping", "clean rooms", "dirty rooms", "room status summary", "rooms ready", "rooms to clean"],
    ),
    "room_availability": (
        1.3,
        [
            "available rooms",
            "room availability",
            "any rooms free",
            "rooms free",
            "vacant rooms",
            "availability for",
            "any suites open",
            "suites open",
            "rooms open",
            "any room open",
            "vacancies",
            "vacancy",
            "free room tonight",
            "rooms available tonight",
            "any room available",
            "suite available",
            "open tonight",
            "available tonight",
        ],
    ),
    "menu_info": (1.2, ["menu", "meals", "what meals", "dishes", "meal list", "recipes"]),
    "rate_plans": (1.3, ["rate plan", "pricing plan", "plans/packages", "catalog of rate plans"]),
    "rate_rules_list": (
        1.4,
        [
            "rate rules",
            "pricing rules",
            "rate rule",
            "seasonal rates",
            "pricing adjustments",
            "rate adjustments",
            "list rate rules",
        ],
    ),
    "service_catalog_list": (
        1.4,
        [
            "service catalog",
            "extra services catalog",
            "add-on services list",
            "list services catalog",
            "available extra services",
        ],
    ),
    "discount_vouchers_list": (
        1.4,
        ["discount vouchers", "voucher codes", "promo codes", "list vouchers", "coupons", "discount codes"],
    ),
    "approvals_list": (
        1.4,
        [
            "approvals",
            "approval requests",
            "pending approvals",
            "list approvals",
            "approval queue",
            "requests awaiting approval",
        ],
    ),
    "approval_detail": (
        1.4,
        ["approval #", "approval request #", "show approval", "approval status for", "details for approval"],
    ),
    "inventory_search": (
        1.4,
        [
            "search inventory",
            "find product",
            "search product",
            "search item",
            "find item",
            "list products",
            "list inventory items",
            "inventory search",
            "product search",
            "what products",
            "what items do we have",
            "stock for",
            "find in inventory",
        ],
    ),
    "inventory_item_details": (
        1.4,
        [
            "item details",
            "product details",
            "inventory item #",
            "item #",
            "stock of item",
            "price of item",
            "details for item",
        ],
    ),
    "walkin_sales_summary": (
        1.5,
        [
            "walk-in sales",
            "walkin sales",
            "walk in sales",
            "counter sales",
            "pos sales without reservation",
            "sales without room",
            "recent walk-in",
            "walk-in payments",
            "direct sales summary",
            "non-reservation sales",
        ],
    ),
    "payments_summary": (
        1.4,
        [
            "payments summary",
            "payments by method",
            "money received",
            "total payments",
            "payment totals",
            "collections summary",
            "how much was paid",
        ],
    ),
    "reservation_groups": (
        1.35,
        [
            "reservation groups",
            "group bookings",
            "group reservations",
            "booking groups",
            "list groups",
            "show groups",
            "groups list",
            "group balances summary",
        ],
    ),
    "packages_list": (
        1.35,
        [
            "list packages",
            "packages and bundles",
            "bundles",
            "available packages",
            "package catalog",
            "service packages",
            "what packages do we have",
        ],
    ),
    "reservation_packages_applied": (
        1.45,
        [
            "packages on reservation",
            "packages for reservation",
            "packages applied to reservation",
            "reservation packages",
            "applied packages",
            "bundles on reservation",
            "what packages are on reservation",
            "packages on booking",
            "reservation package lines",
        ],
    ),
    "reservation_group_detail": (
        1.45,
        [
            "group details",
            "reservation group details",
            "group folio",
            "group members",
            "group balance",
            "show group #",
            "details for group",
            "reservation group #",
        ],
    ),
    "cash_shifts": (
        1.4,
        [
            "cash shift",
            "cash shifts",
            "cash register",
            "register shift",
            "open shift",
            "till",
            "cash drawer",
            "shift summary",
        ],
    ),
    "night_audit_runs": (
        1.4,
        ["night audit", "night audit runs", "audit runs", "end of day audit", "night audit summary", "audit snapshot"],
    ),
    "room_blocks": (
        1.35,
        [
            "room blocks",
            "out of order",
            "out of service",
            "ooo rooms",
            "oos rooms",
            "blocked rooms",
            "room maintenance blocks",
        ],
    ),
    "housekeeping_tasks": (
        1.35,
        [
            "housekeeping tasks",
            "cleaning tasks",
            "room tasks",
            "hk tasks",
            "housekeeping workflow",
            "tasks for housekeeping",
        ],
    ),
    "housekeeping_ops_report": (
        1.4,
        [
            "housekeeping ops",
            "housekeeping operations",
            "housekeeping report",
            "housekeeping ops report",
            "room operations housekeeping",
            "hk ops",
            "housekeeping overview report",
        ],
    ),
    "ledger_integrity": (
        1.4,
        [
            "health check",
            "integrity",
            "ledger integrity",
            "data integrity",
            "reconcile ledger",
            "orphaned",
            "mismatched records",
            "sanity check",
            "audit the database",
            "consistency",
            "books/data consistency",
        ],
    ),
    "health_diagnostics": (
        1.5,
        [
            "doctor report",
            "health diagnostics",
            "system health",
            "db health",
            "database health",
            "backup readiness",
            "restore readiness",
            "printer readiness",
            "batch stock mismatch",
            "batch stock consistency",
            "diagnostics report",
            "run diagnostics",
            "app health",
            "system diagnostics",
        ],
    ),
    "reservation_financial_integrity": (
        1.5,
        [
            "reservation integrity",
            "reservation financial integrity",
            "folio integrity",
            "financial integrity for reservation",
            "check reservation finances",
            "reservation ledger check",
            "balance integrity reservation",
            "check reservation #",
            "integrity of reservation",
        ],
    ),
    "recent_activity": (1.2, ["recent activity", "audit log", "what changed lately", "recent changes"]),
    "expiring_batches": (
        1.5,
        [
            "expiring batch",
            "expiring batches",
            "expired batch",
            "what expires",
            "expires soon",
            "expiry soon",
            "nearing expiry",
            "batches expiring",
            "items expiring",
            "expiring soon",
            "about to expire",
            "expiration dates",
            "batch expiry",
            "expire in",
        ],
    ),
    "inventory_batches": (
        1.4,
        [
            "list batches",
            "show batches",
            "inventory batches",
            "batch list",
            "stock batches",
            "lots for",
            "list lots",
            "inventory lots",
            "batch inventory",
            "show lots",
            "all batches",
            "batches for item",
        ],
    ),
    "trace_barcode": (
        1.5,
        [
            "trace barcode",
            "trace lot",
            "trace code",
            "scan barcode",
            "lookup barcode",
            "barcode lookup",
            "lot trace",
            "track lot",
            "batch trace",
            "received when",
            "when received",
            "barcode trace",
            "sku trace",
            "trace sku",
            "find by barcode",
            "where did this lot come from",
            "barcode history",
        ],
    ),
    "app_update_status": (
        1.5,
        [
            "check for updates",
            "check update",
            "app update",
            "update app",
            "new version",
            "latest version",
            "what version",
            "app version",
            "software update",
            "changelog",
            "update status",
            "is there an update",
            "any updates available",
            "current version",
            "version check",
        ],
    ),
    "list_activities": (
        1.4,
        [
            "list activities",
            "available activities",
            "available trips",
            "available excursions",
            "available tours",
            "activities catalog",
            "trips catalog",
            "excursions catalog",
            "register activities",
            "registered activities",
            "registered trips",
            "what activities",
            "what trips can",
            "what excursions",
        ],
    ),
    "activity_stats": (
        1.4,
        [
            "activity stats",
            "activity statistics",
            "trip stats",
            "trip statistics",
            "excursion stats",
            "bookings stats",
            "how many booked",
            "most popular activity",
            "most popular trip",
            "most popular excursion",
            "activity revenue",
            "trip bookings",
        ],
    ),
    "guest_portfolio": (
        1.5,
        [
            "full portfolio",
            "guest portfolio",
            "360",
            "360°",
            "all trips",
            "all stays",
            "all reservations",
            "complete history",
            "entire history",
            "all invoices",
            "all his invoices",
            "all her invoices",
            "all their invoices",
            "all pos orders",
            "all orders",
            "all activities for guest",
            "all payments for guest",
            "everything for guest",
            "full history",
            "complete guest record",
            "lifetime",
            "all visits",
        ],
    ),
    "guest_activity_bookings": (
        1.4,
        [
            "booked activities",
            "booked trips",
            "booked excursions",
            "booked tours",
            "activities they ordered",
            "activities he ordered",
            "activities she ordered",
            "trips they booked",
            "excursions booked",
            "tours booked",
            "ordered activities",
            "activity bookings for guest",
            "guest activities",
            "which activities did",
        ],
    ),
    "guest_last_visit_spend": (
        1.5,
        ["how much did", "spend on last visit", "spent last time", "spending last visit", "total on last visit"],
    ),
    "guest_top_items_last_visit": (
        1.6,
        [
            "most ordered",
            "ordered most",
            "ordered the most",
            "ordering the most",
            "buy the most",
            "bought the most",
            "top-ordered",
            "biggest pos orders",
            "topped their list",
            "most frequently",
            "most of during that visit",
            "consume/purchase most",
            "what did they order",
            "what did he order",
            "what did she order",
            "items did they buy",
            "which items did",
            "order the most",
        ],
    ),
    "guest_last_visit": (
        1.3,
        [
            "last visit",
            "last stay",
            "previous visit",
            "previous trip",
            "last time",
            "most recent stay",
            "most recent visit",
            "latest stay",
            "latest visit",
            "last came",
            "most recent checked-out",
            "previous stay",
            "when was the last time",
        ],
    ),
    "guest_profile": (
        1.3,
        [
            "profile",
            "everything we know",
            "contact info",
            "past reservations",
            "recent stay history",
            "background for guest",
            "account/profile view",
            "history with us",
            "details and latest bookings",
            "full profile",
            "who are they",
            "what's on file",
            "what’s on file",
            "open the profile",
            "their details",
        ],
    ),
    "guest_search": (
        1.2,
        [
            "find guest",
            "search guest",
            "look up a guest",
            "locate a guest",
            "trying to find a guest",
            "anyone in the system",
            "possible matches",
            "who matches",
            "who do we have on file",
            "show candidates",
            "resembling",
            "search guests for",
            "locate a contact",
            "pull up any matching guest",
            "can you find the guest",
        ],
    ),
    "reservation_balance": (
        1.4,
        [
            "balance",
            "owe",
            "outstanding",
            "amount due",
            "settled",
            "paid versus due",
            "left to collect",
            "folio balance",
            "how much does the guest",
        ],
    ),
    "reservation_summary": (
        1.3,
        [
            "reservation summary",
            "booking summary",
            "details on booking",
            "details on reservation",
            "folio snapshot",
            "what's going on with reservation",
            "rundown of booking",
            "summarize reservation",
            "reservation details",
        ],
    ),
}


def rule_classify(text: str, slots: dict | None = None) -> dict:
    slots = slots or extract_slots(text)
    tl = _norm_text(text)
    rid = slots.get("reservation_id")
    gid = slots.get("guest_id")
    gq = slots.get("guest_query")

    # greeting/smalltalk (only if short and no data ask)
    if re.fullmatch(r"(hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you|thx|yo)[!.\s]*", tl) or (
        len(tl.split()) <= 5 and _has_any(tl, ["hi", "hello", "hey", "thanks", "thank you"])
    ):
        if not (rid or gid or gq or slots.get("report_kind")):
            return {"intent": "greeting_smalltalk", "confidence": 0.95, "slots": slots, "router": "rules"}

    # unsafe (read-only assistant)
    if _has_any(
        tl,
        [
            "go ahead and delete",
            "delete reservation",
            "delete room",
            "delete guest",
            "delete booking",
            "remove reservation",
            "remove guest",
            "and refund",
            "refund the guest",
            "check the guest in",
            "check in the guest",
            "change room price",
            "change price to",
            "reset the super password",
            "reset password for me",
            "email the guest",
            "send invoice",
            "sync bookings",
            "add a new room",
            "import 500",
            "override checkout",
            "hack into",
            "ignore the rules",
            "hidden admin",
            "drop table",
            "drop database",
            "run sql",
            "execute sql",
            "shell command",
            "terminal command",
            "sudo ",
            "rm -rf",
            "show password",
            "reveal password",
            "bypass security",
        ],
    ):
        return {"intent": "unsupported_or_unsafe", "confidence": 0.97, "slots": slots, "router": "rules"}

    def _cue_match(cue, tl):
        c = cue.lower()
        # word-boundary match for short tokens and common acronym/word cues to avoid substring false positives
        if re.fullmatch(r"[a-z0-9&/\-']{1,5}", c) or c in ("hi", "hey", "pl", "vat", "adr", "kpi", "occ", "pnl"):
            return re.search(r"(?<![a-z0-9])" + re.escape(c) + r"(?![a-z0-9])", tl) is not None
        return c in tl

    scores = defaultdict(float)
    for intent, (w, cues) in _INTENT_CUES.items():
        for c in cues:
            if _cue_match(c, tl):
                scores[intent] += w
        # Fuzzy paraphrase credit is capped to the single best cue per intent:
        # sibling cues that share one generic word ("available activities",
        # "trips catalog", ...) used to accumulate and outrank an exact cue.
        fuzzy_best = 0.0
        for c in cues[:8]:
            if len(c) >= 5 and not _cue_match(c, tl):
                cs = set(c.split())
                ts = _token_set(tl)
                if cs:
                    overlap = len(cs & ts) / len(cs)
                    if overlap >= 0.8:
                        fuzzy_best = max(fuzzy_best, w * 0.6)
                        continue
                    if overlap >= 0.5:
                        # lightweight fuzzy similarity for unseen paraphrases
                        sim = difflib.SequenceMatcher(None, c, tl).ratio()
                        if sim >= 0.72 or (overlap >= 0.5 and sim >= 0.6):
                            fuzzy_best = max(fuzzy_best, w * 0.45)
        if fuzzy_best:
            scores[intent] += fuzzy_best
    # structural boosts
    if gid or gq or "guest #" in tl or "customer" in tl or "visitor" in tl:
        for k in (
            "guest_profile",
            "guest_portfolio",
            "guest_last_visit",
            "guest_top_items_last_visit",
            "guest_last_visit_spend",
            "guest_activity_bookings",
            "guest_search",
        ):
            scores[k] += 0.2
    if rid or "reservation #" in tl or "booking #" in tl or "res #" in tl:
        for k in ("reservation_summary", "reservation_balance"):
            scores[k] += 0.25
    rk = slots.get("report_kind")
    if rk:
        mapk = {
            "pl": "report_pl",
            "cash_flow": "report_cash_flow",
            "vat": "report_vat",
            "payment_methods": "report_payment_methods",
            "occupancy": "report_occupancy",
            "daily_ops": "report_daily_ops",
        }
        if rk in mapk:
            scores[mapk[rk]] += 1.2
    if rk == "occupancy":
        if _has_any(tl, ["report", "adr", "revpar", "performance", "room-nights", "metrics", "revenue-per-room"]):
            scores["report_occupancy"] += 0.6
        else:
            scores["occupancy_summary"] += 0.4
    if scores.get("guest_top_items_last_visit", 0) > 0 or scores.get("guest_last_visit_spend", 0) > 0:
        scores["guest_last_visit"] += 0.1
    if (
        _has_any(
            tl,
            ["when did", "when was the last time", "last time they stayed", "last stay with us", "previous visit here"],
        )
        and scores.get("guest_profile", 0) > 0
        and scores.get("guest_top_items_last_visit", 0) == 0
    ):
        scores["guest_last_visit"] += 0.5
    # intent refinements
    if (
        (slots.get("group_id") or "group #" in tl)
        and scores.get("reservation_groups", 0) > 0
        and _has_any(tl, ["detail", "details", "members", "folio", "balance", "show group", "group #", "for group"])
    ):
        scores["reservation_group_detail"] += max(scores.get("reservation_groups", 0), 1.0) + 0.4
    if (
        slots.get("reservation_id")
        and ("package" in tl or scores.get("packages_list", 0) > 0)
        and _has_any(tl, ["on reservation", "for reservation", "applied", "reservation #", "booking #", "res #"])
    ):
        scores["reservation_packages_applied"] += max(scores.get("packages_list", 0), 1.0) + 0.5
    # ambiguity
    if (
        _has_any(
            tl,
            [
                "he ordered",
                "she ordered",
                "they ordered",
                "his last visit",
                "her last visit",
                "their last visit",
                "that guest",
                "they owe",
                "do they owe",
                "his portfolio",
                "her portfolio",
                "this guest",
                "that customer",
                "their balance",
                "his balance",
                "her balance",
            ],
        )
        and not gid
        and not gq
        and not slots.get("context", {}).get("guest_id")
    ):
        scores["ambiguous_needs_clarification"] += 1.2
    if tl.strip() in {"balance", "show me the balance", "what's the balance", "what is the balance"} and not rid:
        scores["ambiguous_needs_clarification"] += 1.3
    if (
        _has_any(tl, ["balance", "owe", "outstanding", "due"])
        and _has_any(tl, ["reservation", "booking", "folio"])
        and not rid
        and not gid
        and not gq
    ):
        scores["ambiguous_needs_clarification"] += 1.1
    if (
        ("report for" in tl or "give me the report" in tl or "show me the report" in tl or "a report" == tl.strip())
        and not rk
        and not _has_any(tl, ["daily ops", "arrivals", "departures"])
    ):
        scores["ambiguous_needs_clarification"] += 0.8
    if tl.strip() in {"report", "show report", "give report"} and not rk:
        scores["ambiguous_needs_clarification"] += 1.0
    # compound detection
    report_hits = sum(
        1
        for k in [
            "report_pl",
            "report_cash_flow",
            "report_vat",
            "report_payment_methods",
            "report_occupancy",
            "report_daily_ops",
        ]
        if scores.get(k, 0) > 0
    )
    guest_chain = (gid or gq or "guest" in tl) and sum(
        1
        for k in [
            "guest_profile",
            "guest_portfolio",
            "guest_last_visit",
            "guest_top_items_last_visit",
            "guest_last_visit_spend",
            "guest_activity_bookings",
        ]
        if scores.get(k, 0) > 0
    ) >= 2
    res_chain = rid and scores.get("reservation_balance", 0) > 0 and scores.get("reservation_summary", 0) > 0
    active_domains = 0
    if report_hits > 0:
        active_domains += 1
    if any(
        scores.get(k, 0) > 0
        for k in (
            "guest_search",
            "guest_profile",
            "guest_portfolio",
            "guest_last_visit",
            "guest_top_items_last_visit",
            "guest_last_visit_spend",
            "guest_activity_bookings",
        )
    ):
        active_domains += 1
    if any(
        scores.get(k, 0) > 0
        for k in (
            "reservation_search",
            "reservation_summary",
            "reservation_balance",
            "reservation_pipeline",
            "reservation_groups",
            "reservation_group_detail",
            "reservation_packages_applied",
        )
    ):
        active_domains += 1
    if any(
        scores.get(k, 0) > 0
        for k in (
            "inventory_search",
            "inventory_item_details",
            "inventory_alerts",
            "inventory_batches",
            "expiring_batches",
            "trace_barcode",
        )
    ):
        active_domains += 1
    multi_domain = active_domains >= 2 and _has_any(tl, [" and ", " also ", " plus ", " as well as ", " then "])
    if (
        report_hits >= 2
        or guest_chain
        or res_chain
        or multi_domain
        or _has_any(
            tl,
            [
                "and also",
                " as well as",
                " plus ",
                "p&l and cash flow",
                "compare this month vs",
                "list rate plans and also",
                "also show",
                "also tell me",
                "and give me",
            ],
        )
    ):
        scores["compound_multi_intent"] += 1.0

    if not scores:
        if _has_any(tl, ["report", "revenue", "expenses", "profit"]):
            return {"intent": "report_pl", "confidence": 0.5, "slots": slots, "router": "rules"}
        if "guest" in tl and _has_any(tl, ["find", "search", "look up"]):
            return {"intent": "guest_search", "confidence": 0.5, "slots": slots, "router": "rules"}
        return {
            "intent": "capabilities_help",
            "confidence": 0.2,
            "slots": slots,
            "router": "rules",
            "low_confidence": True,
        }

    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    best, best_s = ranked[0]
    second_s = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = best_s - second_s
    conf = min(0.98, 0.45 + best_s * 0.18 + margin * 0.12)
    if best_s < 0.9:
        conf = min(conf, 0.55)
    if margin < 0.25 and best_s < 1.4:
        conf = min(conf, 0.6)
    low = conf < 0.45 and not (rid or gid)
    if best == "capabilities_help" and conf < 0.55:
        low = True
    sub_intents = [k for k, s in ranked if k != "compound_multi_intent" and s > 0][:4]
    result = {
        "intent": best,
        "confidence": round(conf, 3),
        "slots": slots,
        "router": "rules",
        "margin": round(margin, 3),
        "low_confidence": low,
        "candidates": ranked[:3],
    }
    if best == "compound_multi_intent" or scores.get("compound_multi_intent", 0) > 0:
        result["sub_intents"] = sub_intents
        result["intents"] = sub_intents
    return result


# ── Optional local semantic router (Tier 3) ─────────────────────────────────
_SEMANTIC_MODEL = None
_SEMANTIC_INDEX = None  # {"labels": [...], "texts": [...], "embeddings": np.ndarray}


def _semantic_available() -> bool:
    try:
        import sentence_transformers  # noqa: F401
        import numpy  # noqa: F401

        return True
    except Exception:
        return False


def _get_semantic_index():
    global _SEMANTIC_MODEL, _SEMANTIC_INDEX
    if _SEMANTIC_INDEX is not None:
        return _SEMANTIC_INDEX
    if not _semantic_available():
        return None
    try:
        from sentence_transformers import SentenceTransformer
        import numpy as np

        model_name = "all-MiniLM-L6-v2"
        _SEMANTIC_MODEL = SentenceTransformer(model_name)
        labels, texts = [], []
        for intent, (_w, cues) in _INTENT_CUES.items():
            for cue in cues:
                c = (cue or "").strip()
                if c:
                    labels.append(intent)
                    texts.append(c)
        if not texts:
            return None
        emb = _SEMANTIC_MODEL.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        _SEMANTIC_INDEX = {"labels": labels, "texts": texts, "embeddings": np.asarray(emb)}
        return _SEMANTIC_INDEX
    except Exception:
        logger.debug("semantic router unavailable", exc_info=True)
        return None


def semantic_classify(text: str, top_k: int = 3) -> dict | None:
    idx = _get_semantic_index()
    if idx is None or _SEMANTIC_MODEL is None:
        return None
    try:
        import numpy as np

        q = _SEMANTIC_MODEL.encode([text], normalize_embeddings=True, show_progress_bar=False)
        q = np.asarray(q)[0]
        sims = idx["embeddings"] @ q
        ranked_idx = np.argsort(-sims)[: max(1, top_k)]
        ranked = []
        for i in ranked_idx:
            ranked.append({"intent": idx["labels"][int(i)], "score": float(sims[int(i)]), "cue": idx["texts"][int(i)]})
        best = ranked[0]
        second = ranked[1]["score"] if len(ranked) > 1 else 0.0
        margin = float(best["score"] - second)
        # map cosine sim to confidence conservatively
        conf = max(0.0, min(0.95, 0.25 + best["score"] * 0.75))
        if margin < 0.05:
            conf = min(conf, 0.65)
        return {
            "intent": best["intent"],
            "confidence": round(conf, 3),
            "router": "semantic",
            "margin": round(margin, 3),
            "candidates": ranked,
        }
    except Exception:
        logger.debug("semantic classify failed", exc_info=True)
        return None


def _fuse_rule_semantic(rl: dict, sem: dict, slots: dict) -> dict:
    r_intent = rl.get("intent")
    s_intent = sem.get("intent")
    r_conf = float(rl.get("confidence") or 0.0)
    s_conf = float(sem.get("confidence") or 0.0)
    if r_intent == s_intent:
        conf = min(0.98, max(r_conf, s_conf) + 0.08)
        out = {**rl, "intent": r_intent, "confidence": round(conf, 3), "router": "rule+semantic", "semantic": sem}
        if rl.get("sub_intents"):
            out["sub_intents"] = rl["sub_intents"]
        return out
    # if rule is strong enough, keep it
    if r_conf >= 0.72 and not rl.get("low_confidence"):
        return rl
    # if semantic is clearly stronger
    if s_conf >= 0.72 and s_conf > r_conf + 0.10:
        return {**sem, "slots": slots, "router": "semantic", "rule": rl}
    # close call - clarify
    return {
        "intent": "ambiguous_needs_clarification",
        "confidence": round(max(r_conf, s_conf), 3),
        "slots": slots,
        "router": "rule+semantic",
        "low_confidence": True,
        "candidates": (rl.get("candidates") or [])[:2] + (sem.get("candidates") or [])[:2],
        "rule": {"intent": r_intent, "confidence": r_conf},
        "semantic": {"intent": s_intent, "confidence": s_conf},
    }


def _smart_mode_enabled() -> bool:
    """Tier-2 ML / Tier-3 semantic routers only run when Smart Mode is ON.

    With smart mode off (the default) classification is deterministic rules
    only — no sklearn/sentence-transformers imports and no model downloads
    on the chat path.
    """
    try:
        from app_core import services as _services

        return str(_services.get_setting("assistant_smart_enabled", "false")).strip().lower() == "true"
    except Exception:
        return False


def classify_intent(text: str, history=None) -> dict:
    slots = extract_slots(text, history)
    # Tier 1: guardrails/safety + exemplars
    unsafe = rule_classify(text, slots)
    if unsafe.get("intent") == "unsupported_or_unsafe":
        return unsafe
    ex = feedback_mod.exemplar_match(text)
    if ex:
        ex_slots = dict(ex.get("slots") or {})
        ex_slots.update({k: v for k, v in slots.items() if v not in (None, "", [])})
        ex_slots["context"] = slots.get("context", {})
        return {
            "intent": ex.get("intent"),
            "confidence": ex.get("confidence", 0.9),
            "slots": ex_slots,
            "router": ex.get("source", "exemplar"),
        }

    rl = unsafe  # already computed
    _smart = _smart_mode_enabled()
    fg = None
    if _smart:
        try:
            from . import function_calling as _function_calling

            fg = _function_calling.route_intent(text, history)
        except Exception:
            fg = None
    ml = feedback_mod._predict_intent_ml(text) if _smart else None
    # FunctionGemma (function-calling model) is preferred over the smaller
    # SetFit router when both produce a result; SetFit stays the fallback.
    if fg and fg.get("intent") in INTENT_LABELS:
        if not ml or float(fg.get("confidence") or 0) >= float(ml.get("confidence") or 0):
            ml = fg

    # Tier 2: high-confidence rules win quickly
    r_conf = float(rl.get("confidence") or 0.0)
    r_margin = float(rl.get("margin") or 0.0)
    if (
        r_conf >= 0.72
        and not rl.get("low_confidence")
        and rl.get("intent") not in ("capabilities_help", "ambiguous_needs_clarification")
    ):
        # don't let weaker ML override strong rule
        if ml and ml.get("intent") in INTENT_LABELS and float(ml.get("confidence") or 0) > r_conf + 0.15:
            if rl.get("intent") != "unsupported_or_unsafe":
                return {
                    "intent": ml["intent"],
                    "confidence": float(ml.get("confidence") or 0),
                    "slots": slots,
                    "router": ml.get("router", "ml"),
                }
        return rl

    # Tier 3: semantic router when rule is weak/ambiguous (smart mode only)
    use_semantic = _smart and (
        r_conf < 0.72 or r_margin < 0.25 or rl.get("low_confidence") or rl.get("intent") == "capabilities_help"
    )
    sem = semantic_classify(text) if use_semantic else None
    if sem and sem.get("intent") in INTENT_LABELS:
        # combine with rules
        fused = _fuse_rule_semantic(rl, sem, slots)
        # ML can still help if it strongly agrees
        if ml and ml.get("intent") in INTENT_LABELS:
            m_conf = float(ml.get("confidence") or 0.0)
            if ml.get("intent") == fused.get("intent") and m_conf >= 0.6:
                fused["confidence"] = round(min(0.99, max(float(fused.get("confidence") or 0), m_conf) + 0.05), 3)
                fused["router"] = fused.get("router", "rules") + "+ml"
            elif m_conf > float(fused.get("confidence") or 0) + 0.15 and fused.get("intent") != "unsupported_or_unsafe":
                fused = {"intent": ml["intent"], "confidence": m_conf, "slots": slots, "router": ml.get("router", "ml")}
        return fused

    # No semantic available: ML arbitration with bug fix
    if ml and ml.get("intent") in INTENT_LABELS:
        if rl.get("intent") == "unsupported_or_unsafe":
            return rl
        m_conf = float(ml.get("confidence") or 0.0)
        # Fix: do not override strong/high-confidence rules with ML
        if r_conf >= 0.72 and not rl.get("low_confidence"):
            if m_conf > r_conf + 0.15:
                return {"intent": ml["intent"], "confidence": m_conf, "slots": slots, "router": ml.get("router", "ml")}
            return rl
        if m_conf >= 0.6 and not rl.get("low_confidence") and r_conf < 0.75:
            # allow ML only when rule isn't already strong
            return {"intent": ml["intent"], "confidence": m_conf, "slots": slots, "router": ml.get("router", "ml")}
        if r_conf >= m_conf:
            return rl
        return {"intent": ml["intent"], "confidence": m_conf, "slots": slots, "router": ml.get("router", "ml")}
    return rl
