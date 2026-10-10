from app.services import debug_store


def test_put_get_roundtrip():
    debug_store.clear()
    debug_store.put("a", "completed", result={"md_content": "x"})
    entry = debug_store.get("a")
    assert entry["status"] == "completed"
    assert entry["result"] == {"md_content": "x"}
    assert entry["error"] is None


def test_capacity_eviction(monkeypatch):
    debug_store.clear()
    t = [0.0]
    monkeypatch.setattr(debug_store, "_now", lambda: t[0])
    for i in range(debug_store.MAX_ENTRIES + 3):
        t[0] += 1
        debug_store.put(f"task{i}", "completed", result={"i": i})
    assert debug_store.get("task0") is None  # oldest evicted
    assert debug_store.get("task2") is None
    assert debug_store.get(f"task{debug_store.MAX_ENTRIES + 2}") is not None


def test_ttl_expiry(monkeypatch):
    debug_store.clear()
    t = [1000.0]
    monkeypatch.setattr(debug_store, "_now", lambda: t[0])
    debug_store.put("a", "completed", result={"x": 1})
    assert debug_store.get("a") is not None
    t[0] += debug_store.TTL_SECONDS + 1
    assert debug_store.get("a") is None
