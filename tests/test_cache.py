import pytest

from app import cache


def test_caches_within_ttl(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(cache.time, "monotonic", lambda: now[0])
    calls = []

    @cache.ttl_cache(seconds=10)
    def f(x):
        calls.append(x)
        return x * 2

    assert f(2) == 4 and f(2) == 4
    assert calls == [2]
    now[0] += 11
    assert f(2) == 4
    assert calls == [2, 2]


def test_exceptions_not_cached():
    calls = []

    @cache.ttl_cache(seconds=60)
    def f():
        calls.append(1)
        raise ValueError("nope")

    for _ in range(2):
        with pytest.raises(ValueError):
            f()
    assert len(calls) == 2


def test_maxsize_evicts_oldest():
    @cache.ttl_cache(seconds=60, maxsize=2)
    def f(x):
        return object()

    a = f(1)
    f(2)
    f(3)  # evicts 1
    assert f(1) is not a
