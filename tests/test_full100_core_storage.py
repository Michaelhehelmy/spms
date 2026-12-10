from __future__ import annotations

import os
from pathlib import Path
import types

import pytest

from app_core import paths, storage


def test_localfs_escape_and_list_exception(tmp_path, monkeypatch):
    s = storage.LocalFSStorage(base_dir=tmp_path)
    # 93: escape - force normalize to return a traversal key
    monkeypatch.setattr(storage, "_normalize_key", lambda key: "../outside.txt")
    with pytest.raises(ValueError):
        s._resolve("anything")
    # restore normalize for the rest of the test
    monkeypatch.undo()

    # 143-144: list() swallows relative_to exception
    s2 = storage.LocalFSStorage(base_dir=tmp_path)
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    real_rel = Path.relative_to
    def bad_rel(self, other):
        if self.name == "a.txt":
            raise RuntimeError("boom")
        return real_rel(self, other)
    monkeypatch.setattr(Path, "relative_to", bad_rel)
    out = s2.list("")
    # a.txt was skipped due to exception
    assert all(not p.endswith("a.txt") for p in out)


def test_r2_backend_client_and_error_branches(monkeypatch):
    # Fake boto3 module
    class FakeBody:
        def read(self):
            return b"data"

    class FakeClient:
        def __init__(self):
            self.calls = []
        def put_object(self, **kw):
            self.calls.append(("put", kw))
        def get_object(self, **kw):
            if kw["Key"] == "missing":
                raise RuntimeError("NoSuchKey: nope")
            if kw["Key"] == "boom":
                raise RuntimeError("other")
            return {"Body": FakeBody()}
        def head_object(self, **kw):
            if kw["Key"] == "missing":
                # response object whose .get raises to hit 238-239
                class BadRespExc(Exception):
                    @property
                    def response(self):
                        class R:
                            def get(self, *a, **k):
                                raise RuntimeError("bad")
                        return R()
                raise BadRespExc("Not Found")
            if kw["Key"] == "err":
                class BadRespExc2(Exception):
                    @property
                    def response(self):
                        class R:
                            def get(self, *a, **k):
                                raise RuntimeError("bad")
                        return R()
                raise BadRespExc2("some other error")
            return {}
        def delete_object(self, **kw):
            self.calls.append(("delete", kw))

    fake_boto3 = types.SimpleNamespace(client=lambda *a, **k: FakeClient())
    monkeypatch.setitem(__import__("sys").modules, "boto3", fake_boto3)

    b = storage.R2StorageBackend(
        bucket="bkt",
        endpoint_url="https://example.invalid",
        access_key_id="ak",
        secret_access_key="sk",
        region="auto",
    )
    # 209/216: creates client and returns it
    c1 = b._s3()
    c2 = b._s3()
    assert c1 is c2

    # exists missing (code path with Not Found in str(e)) hits 238-239
    assert b.exists("missing") is False
    # exists other error returns False (255-256 area path)
    assert b.exists("err") is False

    # put/get/delete basic to ensure object used
    ref = b.put_bytes("x/y.txt", b"hi")
    assert ref.startswith("s3://bkt/")
    assert b.get_bytes("x/y.txt") == b"data"
    with pytest.raises(FileNotFoundError):
        b.get_bytes("missing")

    assert b.delete("x/y.txt") is True
    assert b.delete("missing") is False


def test_storage_key_for_local_path_and_artifact_branches(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    # 350: rel empty when path == base dir
    assert storage.storage_key_for_local_path(tmp_path) is None

    # 357-358: mode import/use raises -> use_prefix False
    import app_core.mode as mode
    monkeypatch.setattr(mode, "get_mode", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    p = tmp_path / "exports" / "a.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")
    key = storage.storage_key_for_local_path(p)
    assert key == "exports/a.txt"

    # 377-382 artifact: mode.get_mode raises -> use_prefix False
    k2 = storage.storage_key_for_artifact("export", "a.txt")
    assert k2 == "exports/a.txt"

    # prefix mode when tenant prefix True
    monkeypatch.setattr(mode, "get_mode", lambda: "demo")
    k3 = storage.storage_key_for_artifact("invoice", "b.txt", tenant_prefix=True)
    assert k3.startswith("tenants/")
    assert k3.endswith("invoices/b.txt")
