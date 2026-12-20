from __future__ import annotations

import pytest

from app_core import action_registry, commands, services
from app_core.commands import ActionContext, ActionError, ActionResult, ActionSpec


def _ctx(**kw):
    defaults = dict(source="test", actor="manager", actor_role="admin", confirmed=True, unlocked=True)
    defaults.update(kw)
    return ActionContext(**defaults)


def test_commands_schema_exports_and_names(clean_db):
    schemas = commands.generated_schemas()
    assert isinstance(schemas, dict)
    previews = commands.preview_schemas()
    assert isinstance(previews, dict)
    execs = commands.execution_schemas()
    assert isinstance(execs, dict)
    names = commands.action_names()
    assert "record_payment" in names
    assert names == sorted(names)


def test_read_service_success_and_errors(clean_db):
    # success path
    out = commands.read_service("get_all_rooms", context=_ctx())
    assert isinstance(out, list)

    # unknown/private
    with pytest.raises(ActionError) as e:
        commands.read_service("_secret", context=_ctx())
    assert e.value.code == "unknown_action"

    with pytest.raises(ActionError):
        commands.read_service("no_such_service", context=_ctx())

    # bad args/kwargs types
    with pytest.raises(ActionError):
        commands.execute_action("service_read", {"service": "get_all_rooms", "args": "nope"}, _ctx()).unwrap()
    with pytest.raises(ActionError):
        commands.execute_action("service_read", {"service": "get_all_rooms", "kwargs": []}, _ctx()).unwrap()


def test_read_limit_internal_branches():
    # covers default when None and min/max clamping
    assert commands._read_limit(None, field_name="limit", default=20) == 20
    assert commands._read_limit(0, field_name="limit", default=20, minimum=1) == 1
    assert commands._read_limit(999, field_name="limit", default=20, minimum=1, maximum=50) == 50


def test_create_reservation_by_room_number_and_error_branches(clean_db, monkeypatch):
    rooms = services.get_all_rooms()
    assert rooms
    room_number = str(rooms[0]["room_number"])

    # hit room_number resolution branch (546-549)
    # get_all_rooms() returns sqlite3.Row which lacks .get(); patch to dicts to exercise command branch
    original_get_all_rooms = services.get_all_rooms
    original_get_room = services.get_room
    monkeypatch.setattr(services, "get_all_rooms", lambda: [dict(r) for r in rooms])
    monkeypatch.setattr(services, "get_room", lambda room_id: dict(rooms[0]))
    rid = commands.execute_action(
        "create_reservation",
        {
            "guest_name": "RoomNum Guest",
            "room_number": room_number,
            "rate": 120.0,
            "check_in": "2026-12-10",
            "check_out": "2026-12-11",
            "source": "Direct",
        },
        _ctx(),
    ).unwrap()
    assert isinstance(rid, int)
    # Restore only local service patches; leave clean_db patches intact.
    monkeypatch.setattr(services, "get_all_rooms", original_get_all_rooms)
    monkeypatch.setattr(services, "get_room", original_get_room)
    # room lookup exception branch (555-556) via provider whose get_room throws
    class BadProvider:
        def get_all_rooms(self):
            return []
        def get_room(self, room_id):
            raise RuntimeError("boom")
        def get_guest_by_id(self, gid):
            return None

    # room_id provided but get_room throws -> room becomes {} then later rate required if no rate
    res = commands.execute_action(
        "create_reservation",
        {"guest_name": "X", "room_id": 999999, "rate": None, "check_in": "2026-12-15", "check_out": "2026-12-16"},
        _ctx(),
        service_provider=BadProvider(),
    )
    # missing rate because base_price couldn't be inferred (566)
    assert not res.ok
    msg = str(res.error).lower()
    assert ("rate" in msg) or ("room" in msg) or ("base_price" in msg)

    # negative rate (568)
    res2 = commands.execute_action(
        "create_reservation",
        {"guest_name": "X", "room_id": 1, "rate": -1, "check_in": "2026-12-10", "check_out": "2026-12-11"},
        _ctx(),
    )
    assert not res2.ok
    assert "negative" in str(res2.error).lower()

    # negative deposit (588)
    res3 = commands.execute_action(
        "create_reservation",
        {
            "guest_name": "X",
            "room_id": rooms[0]["id"],
            "rate": 100.0,
            "deposit": -5,
            "check_in": "2026-12-10",
            "check_out": "2026-12-11",
        },
        _ctx(),
    )
    assert not res3.ok
    assert "deposit" in str(res3.error).lower()


def test_check_for_updates_none_defaults_and_apply_update_confirm(clean_db, monkeypatch):
    # check_for_updates with explicit None limit/timeout should use defaults (637,640)
    import app_core.updater as updater

    called = {}

    def fake_check_for_updates(*, branch="main", limit=20, timeout=12):
        called["branch"] = branch
        called["limit"] = limit
        called["timeout"] = timeout
        return {"ok": True}

    monkeypatch.setattr(updater, "check_for_updates", fake_check_for_updates)
    out = commands.execute_action("check_for_updates", {"branch": "main", "limit": None, "timeout": None}, _ctx()).unwrap()
    assert out["ok"] is True
    assert called["limit"] == 20
    assert called["timeout"] == 12

    # apply_update bad confirm (648)
    bad = commands.execute_action("apply_update", {"confirm": "nope"}, _ctx(unlocked=True, confirmed=True))
    assert not bad.ok
    assert "UPDATE APP" in str(bad.error)

    # apply_update good confirm path (also covers branch arg)
    def fake_apply_update(branch=None):
        return {"applied": True, "branch": branch}
    monkeypatch.setattr(updater, "apply_update", fake_apply_update)
    ok = commands.execute_action("apply_update", {"confirm": "UPDATE APP", "branch": "main"}, _ctx(unlocked=True, confirmed=True))
    assert ok.ok
    assert ok.unwrap()["branch"] == "main"


def test_restore_precheck_action(clean_db, monkeypatch, tmp_path):
    import app_core.doctor as doctor

    seen = {}
    def fake_restore_precheck(path):
        seen["path"] = path
        return {"ok": True, "path": path}
    monkeypatch.setattr(doctor, "restore_precheck", fake_restore_precheck)
    p = tmp_path / "backup.db"
    p.write_bytes(b"SQLite format 3\x00" + b"0" * 100)
    out = commands.execute_action("restore_precheck", {"path": str(p)}, _ctx()).unwrap()
    assert out["ok"] is True
    assert seen["path"] == str(p)

def test_policy_and_proof_branches(clean_db, monkeypatch):
    # _session_unlocked exception path (1127-1129)
    class BadSession:
        def is_session_unlocked(self):
            raise RuntimeError("boom")
    token = commands._SERVICE_PROVIDER.set(BadSession())
    try:
        assert commands._session_unlocked() is False
    finally:
        commands._SERVICE_PROVIDER.reset(token)

    # _service_password_verified branches
    # 1146: verifier not callable
    class NoVerifier:
        verify_password = "nope"
    assert commands._service_password_verified(_ctx(), {"password": "x"}) is False

    # 1140 numeric candidate + 1151-1152 exception then continue + eventual True
    class FlakyVerifier:
        def verify_password(self, value):
            if value == "1":
                raise RuntimeError("transient")
            return value == "ok"
    # include numeric (1140), then "1" triggers exception (1151-1152), then "ok" returns True
    proofs = {"service_password": 1, "password": "1", "proof_password": "ok"}
    # dict preserves insertion order; our code iterates alias names in order
    # _PROOF_ALIASES[PROOF_SERVICE_PASSWORD] = ("service_password","password","proof_password","service_password_proof")
    token2 = commands._SERVICE_PROVIDER.set(FlakyVerifier())
    try:
        assert commands._service_password_verified(_ctx(), proofs) is True
    finally:
        commands._SERVICE_PROVIDER.reset(token2)

    # no candidates -> False
    assert commands._service_password_verified(_ctx(), {}) is False

    # _unlock_satisfied: confirmed alone no longer satisfies unlock (P0-3)
    assert commands._unlock_satisfied(_ctx(confirmed=True, unlocked=False), {}) is False
    # fallback to proof key (1167) when not confirmed/unlocked/session/service pw
    assert commands._unlock_satisfied(_ctx(confirmed=False, unlocked=False), {"unlock_proof": True}) is True

    # _permission_granted branches
    # perms is None, anonymous role, not unlocked/confirmed -> False (1181)
    assert commands._permission_granted(_ctx(actor_role="guest", unlocked=False, confirmed=False, permissions=None), "x.y") is False
    # perms is string (1183)
    assert commands._permission_granted(_ctx(permissions="settings.manage"), "settings.manage") is True
    assert commands._permission_granted(_ctx(permissions="other"), "settings.manage") is False

    # _proof_satisfied branches (1196-1203)
    # SERVICE_PASSWORD: key alias path
    assert commands._proof_satisfied(commands.PROOF_SERVICE_PASSWORD, _ctx(), {"service_password_proof": True}) is True
    # UNLOCK kind: confirmed alone is not an unlock proof (P0-3); a real unlock proof is
    assert commands._proof_satisfied(commands.PROOF_UNLOCK, _ctx(confirmed=True, unlocked=False), {}) is False
    assert commands._proof_satisfied(commands.PROOF_UNLOCK, _ctx(), {"unlock_proof": True}) is True
    # unknown kind requires explicit key
    assert commands._proof_satisfied("some_custom_proof", _ctx(), {"some_custom_proof": True}) is True
    assert commands._proof_satisfied("some_custom_proof", _ctx(), {}) is False

    # _session_or_auth_satisfied branches (1210,1217)
    assert commands._session_or_auth_satisfied(_ctx(actor_user_id=42, session_id="", actor="anonymous", unlocked=False), {}) is True
    assert commands._session_or_auth_satisfied(_ctx(actor_user_id=None, session_id="", actor="realuser", unlocked=False), {}) is True

    # _canonical_spec / _demo_mode_active exception branches
    import app_core.action_registry as ar
    import app_core.mode as mode

    real_unified = ar.UNIFIED
    try:
        # break UNIFIED.get by replacing with object without get? easier monkeypatch action_registry import behavior via sys.modules
        # Instead, monkeypatch getattr path by making UNIFIED a bad object
        monkeypatch.setattr(ar, "UNIFIED", None)
        assert commands._canonical_spec("anything") is None
    finally:
        monkeypatch.setattr(ar, "UNIFIED", real_unified)

    def boom_mode():
        raise RuntimeError("boom")
    monkeypatch.setattr(mode, "is_demo", boom_mode)
    assert commands._demo_mode_active() is False


def test_execute_action_error_and_status_paths(clean_db, monkeypatch):
    # unknown action (1255)
    r = commands.execute_action("nope_action_xyz", {}, _ctx())
    assert not r.ok
    assert r.status == "invalid"
    assert r.error is not None
    assert r.error.code == "unknown_action"

    # demo mode blocks non-read (1261 / policy) 
    # use a real write action but in demo mode; also ensure permission/unlock satisfied
    r2 = commands.execute_action(
        "record_payment",
        {"reservation_id": 999999, "amount": 1.0, "method": "cash"},
        _ctx(demo_mode=True, confirmed=True, unlocked=True, actor_role="admin"),
    )
    assert not r2.ok
    assert r2.error is not None
    assert r2.error.code == "denied"

    # mapping result with result/effects (1267-1268) - normal create_reservation returns dict
    rooms = services.get_all_rooms()
    room = rooms[0]
    r3 = commands.execute_action(
        "create_reservation",
        {
            "guest_name": "Effects Guest",
            "room_id": room["id"],
            "rate": 100.0,
            "check_in": "2026-12-20",
            "check_out": "2026-12-21",
            "source": "Direct",
        },
        _ctx(),
    )
    assert r3.ok
    assert isinstance(r3.data, int)
    assert r3.effects.get("room_id") == room["id"]

    # PermissionError path (1278-1279)
    class PermProvider:
        def boom(self):
            raise PermissionError("nope")
    r4 = commands.execute_action(
        "service_read",
        {"service": "boom", "args": [], "kwargs": {}},
        _ctx(),
        service_provider=PermProvider(),
    )
    assert not r4.ok
    assert r4.status == "denied"
    assert r4.error.code == "denied"

    # confirmation required path (1070) - enforce confirmation without confirmed/proof
    r5 = commands.execute_action(
        "get_app_update_status",
        {},
        _ctx(confirmed=False, unlocked=False, enforce_confirmation=True),
    )
    assert not r5.ok
    assert r5.error.code == "proof_required"
    assert r5.error.details["proof"] == commands.PROOF_UI_CONFIRMATION

    # unlock required path (1077)
    r6 = commands.execute_action(
        "get_app_update_status",
        {},
        _ctx(confirmed=False, unlocked=False, enforce_unlock=True, session_id=""),
    )
    assert not r6.ok
    assert r6.error.code == "proof_required"
    assert r6.error.details["proof"] == commands.PROOF_UNLOCK


def test_build_actions_missing_handler_branch(monkeypatch):
    # cover 957-960 by temporarily injecting a canonical write with no handler
    from app_core.action_registry import CANONICAL_WRITES
    from types import SimpleNamespace

    fake_name = "__fake_missing_handler__"
    fake = SimpleNamespace(
        name=fake_name,
        read_only=False,
        permission="x.y",
        requires_confirmation=False,
        requires_unlock=False,
        proofs=(),
        tier="",
        sensitive=False,
        handler_ref="app_core.commands:__does_not_exist__",
        fn=None,
    )
    monkeypatch.setitem(CANONICAL_WRITES, fake_name, fake)
    # also ensure resolve_callable returns None for this handler
    monkeypatch.setattr(action_registry, "resolve_callable", lambda ref: None)
    # avoid mutating global unified registry as side effect
    monkeypatch.setattr(commands, "_register_unified", lambda actions: None)
    with pytest.raises(ActionError) as e:
        commands._build_actions()
    assert "no handler" in str(e.value)

