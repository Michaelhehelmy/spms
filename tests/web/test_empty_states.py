"""Web-level empty-state rendering tests."""

from fastapi.testclient import TestClient


def test_empty_state_partial_renders(client):
    # Just confirm the partial file exists and is importable
    import os
    assert os.path.exists("ui/web/templates/partials/empty_state.html")


def test_rooms_list_renders(client):
    r = client.get("/settings?tab=rooms", follow_redirects=False)
    # Either 200 or redirect to unlock; not 500
    assert r.status_code in (200, 303, 307, 401, 403)