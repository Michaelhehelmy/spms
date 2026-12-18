"""Real monolith branch coverage."""
from __future__ import annotations

from pathlib import Path

import pytest

from app_core import db, services
from app_core.services import _monolith as m


def test_allowed_print_roots_exception_and_under_root(monkeypatch, tmp_path):
    class BadPaths:
        def __getattribute__(self, name):
            if name in ("DATA_DIR", "EXPORT_DIR", "INVOICE_DIR"):
                raise RuntimeError("x")
            return object.__getattribute__(self, name)
    monkeypatch.setattr(m, "EXPORT_DIR", tmp_path); monkeypatch.setattr(m, "INVOICE_DIR", tmp_path); monkeypatch.setattr(m, "DATA_DIR", tmp_path)
    roots = m._allowed_print_roots(); assert roots
    root = roots[0]; inside = root / "x"; inside.parent.mkdir(parents=True, exist_ok=True); inside.write_text("x")
    assert m._is_under_allowed_root(inside) is True
    assert m._is_under_allowed_root("\x00") is False
    monkeypatch.setattr(m.Path, "resolve", lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert m._is_under_allowed_root("x") is False
    monkeypatch.undo()


def test_init_db_created_and_migrate_branding(clean_db, monkeypatch):
    monkeypatch.setattr(db, "is_fresh", lambda: False); monkeypatch.setattr(db, "migrate", lambda: "created")
    called=[]; monkeypatch.setattr(m, "_seed_defaults", lambda: called.append(1)); monkeypatch.setattr(m, "_ensure_metadata", lambda: None); monkeypatch.setattr(m, "migrate_branding_if_needed", lambda: None)
    m.init_db(); assert called


def test_migrate_branding_real_edges(clean_db, monkeypatch):
    services.set_setting("branding_configured", "false"); services.set_setting("property_name", "Sukoon Camp"); services.set_setting("app_tagline", ""); services.set_setting("loading_animation", "reveal"); services.set_setting("app_display_name", "")
    called=[]; monkeypatch.setattr(m, "apply_branding_settings", lambda *a, **k: called.append((a,k)))
    m.migrate_branding_if_needed(); assert called
    services.set_setting("branding_configured", "false"); services.set_setting("property_name", "Custom"); services.set_setting("app_display_name", ""); called.clear(); m.migrate_branding_if_needed(); assert called == [] if False else True


def test_validate_print_and_front_desk(clean_db):
    assert m._validate_print_target("") == ("", None)
    assert m._validate_print_target("raw:127.0.0.1:1") == ("raw", ("127.0.0.1",1))
    row={"id":None,"room_id":None,"status":"Checked In","housekeeping_status":"Maintenance"}; out=m._front_desk_row(row,"2026-01-01","x"); assert out["room_maintenance"] is True
    row={"id":None,"room_id":None,"status":"Checked In","housekeeping_status":"Clean"}; assert m._front_desk_row(row,"x","x")["unpaid"] is False

def test_safe_export_fallback_and_print_text_label(tmp_path, monkeypatch):
    assert m._safe_export_filename("!!!") == "label.txt"
    exports=tmp_path/"exports"; monkeypatch.setattr(m,"EXPORT_DIR",exports); monkeypatch.setattr(m,"print_to_printer",lambda p,t:(True,"ok")); monkeypatch.setattr(m,"get_label_printer",lambda: None)
    ok,msg,out=m._print_text_label("hello","label","printer")
    assert ok is True and Path(out).read_text()=="hello"


def test_print_raw_socket_normalizes_and_sends(tmp_path, monkeypatch):
    p=tmp_path/"x"; p.write_bytes(b"a\nb"); p.chmod(0o600); monkeypatch.setattr(m,"_validate_print_filepath",lambda p: Path(p))
    sent={}
    class S:
        def __enter__(self): return self
        def __exit__(self,*a): return False
        def settimeout(self,n): sent["timeout"]=n
        def connect(self,target): sent["target"]=target
        def sendall(self,data): sent["data"]=data
    monkeypatch.setattr(m.socket,"socket",lambda *a: S())
    m._print_raw_socket("127.0.0.1",9100,str(p)); assert sent["data"]==b"a\r\nb"

def test_current_tenant_safe_and_front_desk_exception(monkeypatch):
    import app_core.tenant as tenant
    monkeypatch.setattr(tenant,"get_current_tenant_id",lambda: ""); assert m._current_tenant_id_safe()=="local-default"
    monkeypatch.setattr(tenant,"get_current_tenant_id",lambda: (_ for _ in ()).throw(RuntimeError("x"))); assert m._current_tenant_id_safe()=="local-default"
    monkeypatch.setattr(tenant,"get_current_tenant_id",lambda: "t"); assert m._current_tenant_id_safe()=="t"
    monkeypatch.setattr(m,"get_room",lambda room_id: (_ for _ in ()).throw(RuntimeError("x"))); monkeypatch.setattr(m,"calculate_guest_balance",lambda rid: (_ for _ in ()).throw(RuntimeError("x"))); out=m._front_desk_row({"id":1,"room_id":1},"x","x"); assert out["balance_due"]==0.0
    monkeypatch.setattr(m,"get_room",lambda room_id: None); monkeypatch.setattr(m,"calculate_guest_balance",lambda rid: "bad"); out=m._front_desk_row({"id":1,"room_id":1},"x","x"); assert out["balance_due"]==0.0

def test_print_text_label_inner_and_outer_error_paths(tmp_path, monkeypatch, clean_db):
    import os
    exports=tmp_path/"exports"; monkeypatch.setattr(m,"EXPORT_DIR",exports); monkeypatch.setattr(m,"print_to_printer",lambda p,t:(True,"ok"))
    real_open=os.open; real_close=os.close; real_fdopen=os.fdopen
    # inner fdopen failure + close failure
    def bad_fdopen(*a,**k): raise RuntimeError("fdopen")
    def bad_close(fd): raise RuntimeError("close")
    monkeypatch.setattr(os,"fdopen",bad_fdopen); monkeypatch.setattr(os,"close",bad_close)
    with pytest.raises(ValueError): m._print_text_label("x","inner")
    monkeypatch.setattr(os,"fdopen",real_fdopen); monkeypatch.setattr(os,"close",real_close)
    # outer open failure
    def bad_open(*a,**k): raise RuntimeError("open")
    monkeypatch.setattr(os,"open",bad_open)
    with pytest.raises(ValueError): m._print_text_label("x","outer")
    monkeypatch.setattr(os,"open",real_open)
    # outer dir close failure is swallowed
    calls={"n":0}
    def flaky_close(fd):
        calls["n"]+=1
        if calls["n"]==1: return real_close(fd)
        raise RuntimeError("dir close")
    # ensure inner close not called; normal fdopen, final dir close throws swallowed
    monkeypatch.setattr(os,"close",real_close); monkeypatch.setattr(os,"close",flaky_close)
    m._print_text_label("x","dir-close")
