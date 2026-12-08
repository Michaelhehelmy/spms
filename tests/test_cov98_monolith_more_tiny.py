from __future__ import annotations
import json
from app_core import db, services
from app_core.services import _monolith as m


def test_import_settings_from_json_skipped_and_errors(tmp_path, clean_db, monkeypatch):
    p=tmp_path/'s.json'; p.write_text(json.dumps({"loading_animation":"bogus","unknown":1,"schema_version":"x"}),encoding="utf-8")
    monkeypatch.setattr(m, "_require_super_password", lambda pw: None); monkeypatch.setattr(m, "_audit", lambda *a: None)
    r=m.import_settings_from_json(str(p),"testpass")
    assert r["ok"] is False and r["errors"] and r["skipped"] and r["changes"]=={}
    p.write_text(json.dumps({"unknown":1}),encoding="utf-8"); r=m.import_settings_from_json(str(p),"testpass"); assert r["ok"] is True and r["skipped"]==["unknown"]
    with __import__("pytest").raises(ValueError): m.import_settings_from_json(str(tmp_path/"nope"),"testpass")


def test_monolith_audit_exception(clean_db, monkeypatch):
    def boom(*a,**k): raise RuntimeError("x")
    monkeypatch.setattr(db, "transaction", boom); m._audit("x","x","x","x")
