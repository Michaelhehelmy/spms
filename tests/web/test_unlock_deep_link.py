def test_unlock_next_preserves_destination(client, monkeypatch):
    # smoke: unlock page accepts a deep-link next
    r = client.get("/unlock?next=/spms/reservations/123", follow_redirects=False)
    assert r.status_code == 200
    assert "/spms/reservations/123" in r.text