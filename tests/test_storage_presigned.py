"""Presigned URL generation for storage backends (issue #150 Phase 3.3)."""

from __future__ import annotations

from app_core import storage


class _FakeS3Client:
    def __init__(self):
        self.calls = []

    def generate_presigned_url(self, operation, Params=None, ExpiresIn=None):
        self.calls.append((operation, Params, ExpiresIn))
        return f"https://s3.example.test/{Params['Bucket']}/{Params['Key']}?exp={ExpiresIn}"


def test_r2_presigned_url_uses_boto_generate():
    backend = storage.R2StorageBackend.__new__(storage.R2StorageBackend)
    fake = _FakeS3Client()
    backend._client = fake
    backend.bucket = "spms-bucket"
    url = backend.presigned_url("exports/report.txt", expires_in=600)
    assert url.startswith("https://s3.example.test/spms-bucket/exports/report.txt")
    op, params, exp = fake.calls[-1]
    assert op == "get_object"
    assert params == {"Bucket": "spms-bucket", "Key": "exports/report.txt"}
    assert exp == 600


def test_local_presigned_returns_local_path(tmp_path):
    backend = storage.LocalFSStorage(tmp_path)
    url = backend.presigned_url("invoices/x.txt")
    assert url == str(tmp_path / "invoices" / "x.txt")


def test_presigned_url_fallback_without_boto(monkeypatch):
    backend = storage.R2StorageBackend.__new__(storage.R2StorageBackend)
    backend.bucket = "spms-bucket"
    backend._client = None

    def _raise():
        raise RuntimeError("boto3 unavailable (simulated)")

    monkeypatch.setattr(backend, "_s3", _raise)
    url = backend.presigned_url("exports/report.txt")
    assert url == "s3://spms-bucket/exports/report.txt"
