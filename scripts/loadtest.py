#!/usr/bin/env python3
"""Self-contained load harness for a running SPMS server (httpx only).

Scenarios
---------
* hot read mix: ``/``, ``/reservations``, ``/pos``, ``/assistant/state``
* authenticated write mix: only with ``--password``. The harness unlocks once
  (``POST /unlock``) and then creates rooms through ``POST /settings/rooms/add``
  - a real SQLite write (the write mix mutates the target: point it at a
  disposable instance).

Examples::

    python scripts/loadtest.py --base-url http://127.0.0.1:8000 --quick
    python scripts/loadtest.py --base-url https://app.example.com --duration 30 --concurrency 16
    python scripts/loadtest.py --base-url http://127.0.0.1:8000 --password secret --requests 200

Output: p50/p95/p99 latency, RPS and error rate. Note that SQLite allows a
single writer: read throughput scales with workers, write throughput is capped
by commit latency, and the app must run with one web worker.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import math
import re
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

try:
    import httpx
except ImportError:  # pragma: no cover - friendly message instead of a traceback
    print("httpx is required: pip install httpx", file=sys.stderr)
    raise SystemExit(2) from None

READ_PATHS = ("/", "/reservations", "/pos", "/assistant/state")
_CSRF_RE = re.compile(r'name="csrf"\s+value="([^"]+)"')


@dataclass
class Scenario:
    name: str
    method: str
    path: str
    form: dict | Callable[[], dict] | None = None


@dataclass
class Results:
    latencies: list[float] = field(default_factory=list)
    statuses: dict[int, int] = field(default_factory=dict)
    errors: dict[str, int] = field(default_factory=dict)
    per_scenario: dict[str, list[float]] = field(default_factory=dict)
    elapsed: float = 0.0

    def record(self, scenario: Scenario, latency: float, status: int | None, error: str | None) -> None:
        self.latencies.append(latency)
        self.per_scenario.setdefault(scenario.name, []).append(latency)
        if error is None and status is not None and status >= 500:
            error = f"HTTP {status}"
        if error is not None:
            self.errors[error] = self.errors.get(error, 0) + 1
        if status is not None:
            self.statuses[status] = self.statuses.get(status, 0) + 1

    @property
    def total(self) -> int:
        return len(self.latencies)

    @property
    def error_count(self) -> int:
        return sum(self.errors.values())

    @property
    def error_rate(self) -> float:
        return (self.error_count / self.total) if self.total else 0.0


def _percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q in [0, 1]) in seconds."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return ordered[rank]


def _ms(seconds: float) -> str:
    return f"{seconds * 1000.0:.1f}"


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="loadtest.py",
        description="Load-test a running SPMS server (hot reads, optional authenticated writes).",
    )
    parser.add_argument("--base-url", required=True, help="server URL, e.g. http://127.0.0.1:8000")
    parser.add_argument("--concurrency", type=int, default=8, help="concurrent workers (default: 8)")
    parser.add_argument("--duration", type=float, default=10.0, help="seconds to run (default: 10)")
    parser.add_argument("--requests", type=int, help="stop after N total requests (overrides --duration)")
    parser.add_argument("--password", help="super password; enables the authenticated write mix")
    parser.add_argument("--timeout", type=float, default=15.0, help="per-request timeout seconds (default: 15)")
    parser.add_argument(
        "--quick",
        action="store_true",
        help="short smoke run (20 requests, 4 workers) for local validation",
    )
    args = parser.parse_args(argv)
    if args.quick:
        args.concurrency = 4
        args.requests = 20
    if args.concurrency < 1:
        parser.error("--concurrency must be >= 1")
    if not args.requests and args.duration <= 0:
        parser.error("--duration must be > 0")
    return args


async def _unlock(client: httpx.AsyncClient, password: str) -> str:
    """Unlock the web session once and return the CSRF token for later writes."""
    page = await client.get("/unlock")
    page.raise_for_status()
    match = _CSRF_RE.search(page.text)
    if match is None:
        raise SystemExit("could not find a CSRF token on /unlock (is this an SPMS server?)")
    csrf = match.group(1)
    response = await client.post(
        "/unlock",
        data={"csrf": csrf, "password": password, "confirm_password": password, "next": "/"},
        follow_redirects=False,
    )
    location = response.headers.get("location", "")
    if response.status_code not in (200, 303) or location.startswith("/unlock"):
        raise SystemExit(
            f"authentication failed (status={response.status_code}, location={location or '-'}); "
            "check --password"
        )
    # The session (and its CSRF token) survives the unlock redirect.
    return csrf


def _scenarios(write_enabled: bool, csrf: str, run_id: str) -> list[Scenario]:
    scenarios = [Scenario(name=f"read {path}", method="GET", path=path) for path in READ_PATHS]
    if write_enabled:
        room_numbers = itertools.count(1)

        def room_form() -> dict:
            return {
                "csrf": csrf,
                "room_number": f"LT-{run_id}-{next(room_numbers)}",
                "room_type": "LoadTest",
                "base_price": "1",
            }

        scenarios.append(
            Scenario(name="write room create", method="POST", path="/settings/rooms/add", form=room_form)
        )
    return scenarios


async def _run(args: argparse.Namespace) -> Results:
    results = Results()
    limits = httpx.Limits(max_connections=args.concurrency * 2, max_keepalive_connections=args.concurrency * 2)
    async with httpx.AsyncClient(
        base_url=args.base_url.rstrip("/"),
        timeout=args.timeout,
        limits=limits,
        follow_redirects=False,
    ) as client:
        csrf = ""
        if args.password:
            csrf = await _unlock(client, args.password)
        scenarios = _scenarios(bool(args.password), csrf, uuid.uuid4().hex[:8])
        cursor = itertools.cycle(range(len(scenarios)))
        remaining = args.requests
        deadline = time.monotonic() + args.duration
        lock = asyncio.Lock()

        async def take() -> Scenario | None:
            nonlocal remaining
            async with lock:
                if remaining is not None:
                    if remaining <= 0:
                        return None
                    remaining -= 1
                elif time.monotonic() >= deadline:
                    return None
                return scenarios[next(cursor)]

        async def worker() -> None:
            while True:
                scenario = await take()
                if scenario is None:
                    return
                started = time.perf_counter()
                status: int | None = None
                error: str | None = None
                try:
                    data = scenario.form() if callable(scenario.form) else scenario.form
                    response = await client.request(scenario.method, scenario.path, data=data)
                    status = response.status_code
                except httpx.HTTPError as exc:
                    error = type(exc).__name__
                latency = time.perf_counter() - started
                async with lock:
                    results.record(scenario, latency, status, error)

        started = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(args.concurrency)))
        elapsed = time.perf_counter() - started
    results.elapsed = elapsed
    return results


def _print_report(args: argparse.Namespace, results: Results) -> None:
    elapsed = results.elapsed or 1e-9
    total = results.total
    print(f"SPMS load test -> {args.base_url}")
    print(f"  concurrency : {args.concurrency}")
    print(f"  requests    : {total} in {elapsed:.2f}s")
    print(f"  RPS         : {total / elapsed:.1f}")
    print(f"  errors      : {results.error_count} ({results.error_rate * 100:.1f}%)")
    if total:
        print(
            "  latency ms  : "
            f"p50={_ms(_percentile(results.latencies, 0.50))} "
            f"p95={_ms(_percentile(results.latencies, 0.95))} "
            f"p99={_ms(_percentile(results.latencies, 0.99))} "
            f"max={_ms(max(results.latencies))}"
        )
    if results.statuses:
        codes = ", ".join(f"{code}={count}" for code, count in sorted(results.statuses.items()))
        print(f"  status codes: {codes}")
    if results.errors:
        errs = ", ".join(f"{name}={count}" for name, count in sorted(results.errors.items()))
        print(f"  errors      : {errs}")
    if len(results.per_scenario) > 1:
        print("  per scenario:")
        for name in sorted(results.per_scenario):
            values = results.per_scenario[name]
            print(f"    {name:<24} n={len(values):<5} p95={_ms(_percentile(values, 0.95))} ms")
    print(
        "note: SQLite serializes writers - one write transaction at a time. Reads scale with\n"
        "      workers (WAL) but write RPS is capped by commit latency; keep the web server at\n"
        "      one worker (uvicorn --workers 1) and watch write p95 as --concurrency grows to\n"
        "      find the single-writer ceiling."
    )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        results = asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    _print_report(args, results)
    return 0 if results.error_rate < 0.05 else 1


if __name__ == "__main__":
    raise SystemExit(main())
