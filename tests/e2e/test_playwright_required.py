"""Sentinel for the E2E suite: requires Playwright.

When Playwright is not installed, ``tests/e2e/conftest.py`` ignores every
other E2E module and this test reports a skip instead of a collection error
(P7-6), so ``pytest tests/e2e`` exits cleanly instead of erroring.
"""

from __future__ import annotations

import pytest


def test_playwright_is_available():
    pytest.importorskip(
        "playwright",
        reason="Playwright is not installed; E2E tests skipped",
        exc_type=ImportError,
    )
