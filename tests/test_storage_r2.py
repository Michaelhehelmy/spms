"""R2StorageBackend behavior with a fake S3 client (no boto3 required)."""
from __future__ import annotations

import io

from app_core.storage import R2StorageBackend, _normalize_key


class _Pager:
    def paginate(self, Bucket, Prefix=""):
        return [
            {"Contents": [{"Key": "exports/a"}, {"Key": "exports/b"}]},
            {"Contents": [{"Key": "exports/c"}]},
        ]


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.deletes = []

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = bytes(Body)
        self.puts.append((Bucket, Key, bytes(Body)))

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Exception("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Exception("Not Found")
        return {}

    def delete_object(self, Bucket, Key):
        self.deletes.append((Bucket, Key))
        self.objects.pop(Key, None)

    def list_objects_v2(self, Bucket, Prefix=""):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)]}

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return _Pager()


def _backend() -> R2StorageBackend:
    st = R2StorageBackend(bucket="b", endpoint_url="https://example.r2.cloudflarestorage.com", access_key_id="ak", secret_access_key="sk")
    st._client = FakeS3()
    return st


def test_r2_put_get_exists_delete_roundtrip():
    st = _backend()
    ref = st.put_bytes("exports/file.txt", b"hello")
    assert ref == "s3://b/exports/file.txt"
    assert st.exists("exports/file.txt") is True
    assert st.get_bytes("exports/file.txt") == b"hello"
    assert st.path("exports/file.txt") == "s3://b/exports/file.txt"
    assert st.url("exports/file.txt") == "s3://b/exports/file.txt"
    assert st.delete("exports/file.txt") is True
    assert st.exists("exports/file.txt") is False
    assert st.delete("exports/file.txt") is False


def test_r2_get_missing_raises_filenotfound():
    st = _backend()
    try:
        st.get_bytes("nope")
    except FileNotFoundError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected FileNotFoundError")


def test_r2_list_paginator_and_prefix():
    st = _backend()
    assert st.list("exports/") == ["exports/a", "exports/b", "exports/c"]
    assert st.list_prefix("exports/") == ["exports/a", "exports/b", "exports/c"]


def test_key_normalization_blocks_traversal():
    assert _normalize_key("../a/./b\\c") == "a/b/c"
    assert _normalize_key("") == ""
