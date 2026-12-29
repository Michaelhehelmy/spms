def test_csp_header_shape(client):
    for path in ("/", "/spms", "/unlock"):
        r = client.get(path, follow_redirects=False)
        csp = r.headers.get("content-security-policy", "")
        assert "script-src" in csp
        assert "'unsafe-inline'" not in csp
        assert "'self'" in csp
        assert "'unsafe-eval'" not in csp


def test_public_surface_not_shared_cached(client):
    # Option C: / carries a per-request nonce, so it must not be shared-cached.
    r = client.get("/", follow_redirects=False)
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc or "private" in cc