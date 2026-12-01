from app_core.rate_limit import check_rate, reset_rate_limits


def test_rate_limit_allows_then_blocks():
    reset_rate_limits()
    for _ in range(3):
        r = check_rate('k1', limit=3, window_seconds=60)
        assert r['allowed'] is True
    r = check_rate('k1', limit=3, window_seconds=60)
    assert r['allowed'] is False
