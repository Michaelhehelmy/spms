def test_csp_header_shape(client):
    for path in ("/", "/spms", "/unlock"):
        r = client.get(path, follow_redirects=False)
        csp = r.headers.get("content-security-policy", "")
        assert "script-src" in csp
        # 'unsafe-inline' must not be in script-src (may remain in style-src).
        script_src = csp.split("script-src", 1)[-1].split(";", 1)[0]
        assert "'unsafe-inline'" not in script_src
        assert "'self'" in script_src
        assert "'unsafe-eval'" not in script_src


def test_public_surface_not_shared_cached(client):
    # Option C: / carries a per-request nonce, so it must not be shared-cached.
    r = client.get("/", follow_redirects=False)
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc or "private" in cc