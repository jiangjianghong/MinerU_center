# tests/test_scheduling.py
from app.models.instance import MinerUInstance
from app.services.scheduling import select_instance


def _inst(id, prio=0, maxc=4, active=0):
    return MinerUInstance(
        id=id, name=id, url="http://" + id,
        max_concurrency=maxc, schedule_priority=prio,
        active_task_ids={f"{id}-t{i}" for i in range(active)},
    )


def test_empty_candidates_returns_none():
    sel, cur = select_instance([], "least_loaded", 0)
    assert sel is None and cur == 0


def test_least_loaded_picks_lowest_occupancy():
    a = _inst("a", maxc=4, active=3)   # 75%
    b = _inst("b", maxc=4, active=1)   # 25%
    sel, _ = select_instance([a, b], "least_loaded", 0)
    assert sel.id == "b"


def test_least_loaded_uses_ratio_not_absolute():
    a = _inst("a", maxc=8, active=3)   # 37.5%
    b = _inst("b", maxc=2, active=1)   # 50%
    sel, _ = select_instance([a, b], "least_loaded", 0)
    assert sel.id == "a"


def test_least_loaded_tiebreak_by_priority_then_id():
    a = _inst("a", prio=1, maxc=4, active=2)  # 50%, prio1
    b = _inst("b", prio=5, maxc=4, active=2)  # 50%, prio5
    sel, _ = select_instance([a, b], "least_loaded", 0)
    assert sel.id == "b"


def test_fill_first_prefers_highest_priority():
    a = _inst("a", prio=1, maxc=4, active=0)
    b = _inst("b", prio=9, maxc=4, active=0)
    sel, _ = select_instance([a, b], "fill_first", 0)
    assert sel.id == "b"


def test_fill_first_concentrates_within_same_priority():
    a = _inst("a", prio=5, maxc=4, active=1)
    b = _inst("b", prio=5, maxc=4, active=3)  # 更满，先填满它
    sel, _ = select_instance([a, b], "fill_first", 0)
    assert sel.id == "b"


def test_round_robin_cycles_by_priority_order():
    a = _inst("a", prio=9)
    b = _inst("b", prio=1)
    s1, c1 = select_instance([a, b], "round_robin", 0)   # 高优先 a
    s2, c2 = select_instance([a, b], "round_robin", c1)  # b
    s3, _ = select_instance([a, b], "round_robin", c2)   # 回到 a
    assert [s1.id, s2.id, s3.id] == ["a", "b", "a"]


def test_unknown_strategy_falls_back_to_least_loaded():
    a = _inst("a", maxc=4, active=3)
    b = _inst("b", maxc=4, active=0)
    sel, _ = select_instance([a, b], "bogus", 0)
    assert sel.id == "b"
