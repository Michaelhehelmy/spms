from __future__ import annotations

import importlib
import sys
import types


def _restore_services(real_underlying):
    sys.modules["app_core.services._monolith"] = real_underlying
    svc = sys.modules.get("app_core.services")
    if svc is not None:
        importlib.reload(svc)
    return sys.modules["app_core.services"]


def test_services_alias_sets_print_raw_when_missing():
    real_underlying = sys.modules["app_core.services._monolith"]
    svc = sys.modules["app_core.services"]
    had = hasattr(real_underlying, "_print_raw")
    orig = getattr(real_underlying, "_print_raw", None)
    try:
        setattr(real_underlying, "_print_raw", lambda *a, **k: "ok")
        svc.__dict__.pop("_print_raw", None)

        reloaded = importlib.reload(svc)

        assert "_print_raw" in reloaded.__dict__
        assert reloaded._print_raw() == "ok"
    finally:
        if had:
            setattr(real_underlying, "_print_raw", orig)
        else:
            real_underlying.__dict__.pop("_print_raw", None)
        _restore_services(real_underlying)


def test_services_alias_exception_is_swallowed():
    real_underlying = sys.modules["app_core.services._monolith"]

    class FakeServices(types.ModuleType):
        _net_types_calls = 0

        def __getattribute__(self, name):
            if name == "net_types":
                n = object.__getattribute__(self, "_net_types_calls")
                object.__setattr__(self, "_net_types_calls", n + 1)
                if n >= 1:
                    raise RuntimeError("boom")
                return ("demo",)
            return super().__getattribute__(name)

    fake = FakeServices("app_core.services._monolith")
    fake.__dict__.update(real_underlying.__dict__)
    # Remove net_types from dict so __getattribute__ hook is used.
    fake.__dict__.pop("net_types", None)

    try:
        sys.modules["app_core.services._monolith"] = fake
        # Reload should not raise: the alias block catches Exception and logs.
        reloaded = importlib.reload(sys.modules["app_core.services"])
        # Module still loaded and usable.
        assert hasattr(reloaded, "logger")
    finally:
        _restore_services(real_underlying)
