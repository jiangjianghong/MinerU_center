# 节点并发配置 + 可配置调度策略 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给每个上游节点加「并发上限」与「调度优先级」配置，并支持全局可配置的调度策略（负载优先 / 填满优先 / 轮询），让中心能同时向单节点派发多个任务并按策略铺开。

**Architecture:** 在 `MinerUInstance` 上用 `active_task_ids: set` 跟踪在途任务（替代单一 `current_task_id` 语义），容量判断为 `len(active_task_ids) < max_concurrency`。选节点逻辑抽成纯函数模块 `app/services/scheduling.py` 便于单测；`InstancePool` 暴露 `get_available_instance / assign_task / release_task`；`Scheduler` 的派发循环改为「只要有待处理任务且有空位节点就按策略派发」。

**Tech Stack:** FastAPI + Pydantic v2 + aiosqlite（后端），Vue 3 + Pinia + Element Plus（前端），pytest + pytest-asyncio（测试，`asyncio_mode=auto`）。

## 文件结构

- `app/models/config.py` — 新增 `ScheduleStrategy` 枚举 + `CenterConfig.schedule_strategy` + `ConfigUpdate.schedule_strategy`
- `app/models/instance.py` — 新增 `max_concurrency` / `schedule_priority` / `active_task_ids` 字段 + `active_task_count` 属性；三个 `InstanceCreate/Update/Response` 加字段
- `app/services/scheduling.py` — **新建**，纯函数 `select_instance(candidates, strategy, rr_cursor)`
- `app/services/instance_pool.py` — 加 `get_available_instance / assign_task / release_task`，`add_instance / update_instance` 加字段，`health_check` 改用 `active_task_ids`
- `app/services/scheduler.py` — 派发循环与释放改用新 API
- `app/services/database.py` — 迁移加两列，`save_instance / update_instance_config / load_instances` 带新字段
- `app/main.py` — `load_persisted_data` 回灌新字段
- `app/api/instances.py` — 透传新字段、`active_task_count`，删除/改URL拦截改用 `active_task_ids`
- `ui/src/components/InstancePanel.vue`、`ui/src/components/ConfigPanel.vue`、`ui/src/stores/index.js`、`ui/src/api/index.js`、`ui/src/i18n/{zh,en}.js` — 前端表单、策略下拉、在途显示、文案

---

### Task 1: 全局调度策略配置

**Files:**
- Modify: `app/models/config.py`
- Test: `tests/test_config_schedule_strategy.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_config_schedule_strategy.py
from app.models.config import CenterConfig, ConfigUpdate, ScheduleStrategy


def test_default_strategy_is_least_loaded():
    assert CenterConfig().schedule_strategy == ScheduleStrategy.LEAST_LOADED.value


def test_config_accepts_strategy_override():
    cfg = CenterConfig(schedule_strategy="round_robin")
    assert cfg.schedule_strategy == "round_robin"


def test_config_update_has_optional_strategy():
    assert ConfigUpdate().schedule_strategy is None
    assert ConfigUpdate(schedule_strategy="fill_first").schedule_strategy == "fill_first"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_config_schedule_strategy.py -v`
Expected: FAIL（`ImportError: cannot import name 'ScheduleStrategy'`）

- [ ] **Step 3: 实现**

在 `app/models/config.py` 顶部 `from pydantic import ...` 下新增枚举，并给两个模型加字段：

```python
from enum import Enum


class ScheduleStrategy(str, Enum):
    """任务分发策略"""
    LEAST_LOADED = "least_loaded"   # 负载优先（占用率最低）
    FILL_FIRST = "fill_first"       # 填满优先（高优先级先填满）
    ROUND_ROBIN = "round_robin"     # 轮询（按优先级降序成环）
```

在 `CenterConfig` 内（`instance_timeout` 字段之后）新增：

```python
    # Scheduling
    schedule_strategy: str = Field(default=ScheduleStrategy.LEAST_LOADED.value,
                                   description="Task dispatch strategy")
```

在 `ConfigUpdate` 内（`instance_timeout` 之后）新增：

```python
    schedule_strategy: str | None = None
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_config_schedule_strategy.py -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 提交**

```bash
git add app/models/config.py tests/test_config_schedule_strategy.py
git commit -m "feat(config): add schedule_strategy global config"
```

---

### Task 2: 节点并发/优先级字段

**Files:**
- Modify: `app/models/instance.py`
- Test: `tests/test_instance_concurrency_model.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_instance_concurrency_model.py
from app.models.instance import MinerUInstance


def test_defaults_backward_compatible():
    inst = MinerUInstance(name="n", url="http://x")
    assert inst.max_concurrency == 1
    assert inst.schedule_priority == 0
    assert inst.active_task_ids == set()
    assert inst.active_task_count == 0


def test_active_task_count_tracks_set():
    inst = MinerUInstance(name="n", url="http://x", active_task_ids={"a", "b"})
    assert inst.active_task_count == 2


def test_accepts_custom_concurrency_and_priority():
    inst = MinerUInstance(name="n", url="http://x", max_concurrency=4, schedule_priority=10)
    assert inst.max_concurrency == 4
    assert inst.schedule_priority == 10
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_instance_concurrency_model.py -v`
Expected: FAIL（`AttributeError`/校验错误：无 `max_concurrency`）

- [ ] **Step 3: 实现**

在 `app/models/instance.py` 的 `MinerUInstance` 中，`poll_interval` 字段之后新增三个字段，并在 `class Config` 前加 `active_task_count` 属性：

```python
    max_concurrency: int = Field(default=1, ge=1, le=1000)
    schedule_priority: int = Field(default=0, ge=0)
    active_task_ids: set[str] = Field(default_factory=set)

    @property
    def active_task_count(self) -> int:
        return len(self.active_task_ids)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_instance_concurrency_model.py -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 提交**

```bash
git add app/models/instance.py tests/test_instance_concurrency_model.py
git commit -m "feat(instance): add max_concurrency/schedule_priority/active_task_ids"
```

---

### Task 3: 纯函数选节点模块

抽出纯函数便于穷举测试。候选节点由调用方（Pool）预先过滤为「有空位」的节点；本函数只负责在候选里按策略挑一个，并返回更新后的轮询游标。

**Files:**
- Create: `app/services/scheduling.py`
- Test: `tests/test_scheduling.py`

- [ ] **Step 1: 写失败测试**

```python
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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_scheduling.py -v`
Expected: FAIL（`ModuleNotFoundError: app.services.scheduling`）

- [ ] **Step 3: 实现**

```python
# app/services/scheduling.py
"""Pure node-selection logic for the scheduler.

candidates 必须由调用方预先过滤为「有空位」(len(active_task_ids) < max_concurrency)
且可用（enabled、非 offline/error/disabled）的节点。
"""
from .. models.instance import MinerUInstance


def _occupancy(inst: MinerUInstance) -> float:
    return len(inst.active_task_ids) / inst.max_concurrency


def select_instance(
    candidates: list[MinerUInstance],
    strategy: str,
    rr_cursor: int,
) -> tuple[MinerUInstance | None, int]:
    """从候选节点中按策略选一个，返回 (选中节点或 None, 新的轮询游标)。"""
    if not candidates:
        return None, rr_cursor

    if strategy == "fill_first":
        # 高优先级优先；同优先级内挑已有在途数最多（最接近填满）的；再按 id 兜底
        chosen = min(candidates, key=lambda i: (-i.schedule_priority,
                                                 -len(i.active_task_ids), i.id))
        return chosen, rr_cursor

    if strategy == "round_robin":
        ordered = sorted(candidates, key=lambda i: (-i.schedule_priority, i.id))
        chosen = ordered[rr_cursor % len(ordered)]
        return chosen, rr_cursor + 1

    # 默认 least_loaded：占用率最低；平局→优先级高；再平局→id
    chosen = min(candidates, key=lambda i: (_occupancy(i), -i.schedule_priority, i.id))
    return chosen, rr_cursor
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_scheduling.py -v`
Expected: PASS（8 passed）

- [ ] **Step 5: 提交**

```bash
git add app/services/scheduling.py tests/test_scheduling.py
git commit -m "feat(scheduling): pure select_instance with 3 strategies + priority"
```

---

### Task 4: InstancePool 并发感知

**Files:**
- Modify: `app/services/instance_pool.py`
- Test: `tests/test_instance_pool_concurrency.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_instance_pool_concurrency.py
from app.services.instance_pool import InstancePool
from app.models.instance import InstanceStatus


def test_add_instance_stores_concurrency_fields():
    pool = InstancePool()
    inst = pool.add_instance(url="http://x", name="n", max_concurrency=4, schedule_priority=7)
    assert inst.max_concurrency == 4
    assert inst.schedule_priority == 7


def test_update_instance_updates_concurrency_fields():
    pool = InstancePool()
    inst = pool.add_instance(url="http://x", name="n")
    updated = pool.update_instance(inst.id, max_concurrency=3, schedule_priority=2)
    assert updated.max_concurrency == 3
    assert updated.schedule_priority == 2


def test_assign_and_release_track_in_flight_and_status():
    pool = InstancePool()
    inst = pool.add_instance(url="http://x", name="n", max_concurrency=2)
    pool.set_status(inst.id, InstanceStatus.IDLE)

    pool.assign_task(inst.id, "t1")
    assert pool.get_instance(inst.id).active_task_count == 1
    assert pool.get_instance(inst.id).status == InstanceStatus.BUSY
    assert pool.get_instance(inst.id).total_tasks == 1

    pool.assign_task(inst.id, "t2")
    assert pool.get_instance(inst.id).active_task_count == 2

    pool.release_task(inst.id, "t1")
    assert pool.get_instance(inst.id).active_task_count == 1
    assert pool.get_instance(inst.id).status == InstanceStatus.BUSY  # 还有 t2

    pool.release_task(inst.id, "t2")
    assert pool.get_instance(inst.id).active_task_count == 0
    assert pool.get_instance(inst.id).status == InstanceStatus.IDLE


def test_get_available_instance_respects_capacity():
    pool = InstancePool()
    a = pool.add_instance(url="http://a", name="a", max_concurrency=1)
    pool.set_status(a.id, InstanceStatus.IDLE)
    pool.assign_task(a.id, "t1")  # 打满
    # 唯一节点已满 → 无可用
    assert pool.get_available_instance("least_loaded") is None


def test_get_available_instance_skips_disabled_and_offline():
    pool = InstancePool()
    a = pool.add_instance(url="http://a", name="a", max_concurrency=2)
    pool.set_status(a.id, InstanceStatus.OFFLINE)
    assert pool.get_available_instance("least_loaded") is None
    pool.set_status(a.id, InstanceStatus.IDLE)
    assert pool.get_available_instance("least_loaded").id == a.id
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_instance_pool_concurrency.py -v`
Expected: FAIL（`add_instance` 不接受 `max_concurrency` / 无 `assign_task`）

- [ ] **Step 3: 实现**

在 `app/services/instance_pool.py`：`__init__` 末尾新增游标 `self._rr_cursor = 0`。

修改 `add_instance` 签名与构造，追加两个参数：

```python
    def add_instance(self, url: str, name: str, backend: str = "pipeline",
                     protocol: str = "file_parse", api_key: str | None = None,
                     model: str | None = None, poll_interval: int = 3,
                     max_concurrency: int = 1, schedule_priority: int = 0) -> MinerUInstance:
        """Add a new instance to the pool."""
        instance = MinerUInstance(
            name=name, url=url.rstrip("/"), backend=backend,
            protocol=protocol, api_key=api_key, model=model, poll_interval=poll_interval,
            max_concurrency=max_concurrency, schedule_priority=schedule_priority,
        )
        with self._lock:
            self._instances[instance.id] = instance
            self._notify_change()
        return instance
```

修改 `update_instance` 签名，追加参数，并在 `poll_interval` 分支后新增：

```python
                        model: str | None = None, poll_interval: int | None = None,
                        max_concurrency: int | None = None,
                        schedule_priority: int | None = None) -> MinerUInstance | None:
```

```python
            if poll_interval is not None:
                instance.poll_interval = poll_interval
            if max_concurrency is not None:
                instance.max_concurrency = max_concurrency
            if schedule_priority is not None:
                instance.schedule_priority = schedule_priority
```

替换 `get_idle_instance` 为并发感知的 `get_available_instance`，并新增 `assign_task` / `release_task`：

```python
    def get_available_instance(self, strategy: str = "least_loaded") -> MinerUInstance | None:
        """按策略返回一个有空位的可用节点。"""
        from .scheduling import select_instance
        with self._lock:
            candidates = [
                inst for inst in self._instances.values()
                if inst.enabled
                and inst.status not in (InstanceStatus.OFFLINE, InstanceStatus.ERROR,
                                        InstanceStatus.DISABLED)
                and len(inst.active_task_ids) < inst.max_concurrency
            ]
            selected, self._rr_cursor = select_instance(candidates, strategy, self._rr_cursor)
            return selected

    def assign_task(self, instance_id: str, task_id: str) -> None:
        """登记一个在途任务：加入集合、置 BUSY、累加 total。"""
        with self._lock:
            inst = self._instances.get(instance_id)
            if not inst:
                return
            inst.active_task_ids = inst.active_task_ids | {task_id}
            inst.current_task_id = task_id
            inst.status = InstanceStatus.BUSY
            inst.total_tasks += 1
            self._notify_change()

    def release_task(self, instance_id: str, task_id: str) -> None:
        """释放一个在途任务；空了且仍启用则置 IDLE。"""
        with self._lock:
            inst = self._instances.get(instance_id)
            if not inst:
                return
            remaining = inst.active_task_ids - {task_id}
            inst.active_task_ids = remaining
            inst.current_task_id = next(iter(remaining), None)
            if not remaining and inst.enabled:
                inst.status = InstanceStatus.IDLE
            self._notify_change()
```

> 保留 `get_idle_instance` 会造成死代码；本任务直接删除它（唯一调用方 `Scheduler` 将在 Task 5 改用 `get_available_instance`）。`set_current_task` 保留（仍被 `assign_task/release_task` 以外的旧路径无害地定义，但不再被调度器调用）——若全局 grep 确认无其它调用方，可一并删除。

在 `health_check` 中，把两处 `instance.current_task_id is None` 改为 `not instance.active_task_ids`（第 176、179 行附近）：

```python
                    else:
                        if not instance.active_task_ids:
                            self.set_status(instance.id, InstanceStatus.ERROR)
            except Exception:
                if not instance.active_task_ids:
                    self.set_status(instance.id, InstanceStatus.OFFLINE)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_instance_pool_concurrency.py tests/test_instance_pool_protocol.py -v`
Expected: PASS（新测试 + 原协议测试均通过；注意 `test_instance_pool_protocol.py` 若引用 `get_idle_instance` 需同步，无则跳过）

- [ ] **Step 5: 提交**

```bash
git add app/services/instance_pool.py tests/test_instance_pool_concurrency.py
git commit -m "feat(pool): capacity-aware get_available_instance + assign/release_task"
```

---

### Task 5: Scheduler 多并发派发

**Files:**
- Modify: `app/services/scheduler.py`
- Test: `tests/test_scheduler_concurrency.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_scheduler_concurrency.py
import asyncio
from app.services.queue_manager import QueueManager
from app.services.instance_pool import InstancePool
from app.services.scheduler import Scheduler
from app.models.config import CenterConfig
from app.models.task import Task
from app.models.instance import InstanceStatus


async def _noop(*a, **k):
    return None


async def test_dispatch_fills_single_node_up_to_max_concurrency(monkeypatch):
    monkeypatch.setattr("app.services.scheduler.database.update_task_status", _noop)
    # 让 _execute_task 不真正跑，派发后手动检查在途数
    monkeypatch.setattr(Scheduler, "_execute_task", lambda self, t, i: _noop())

    pool = InstancePool()
    inst = pool.add_instance(url="http://a", name="a", max_concurrency=3)
    pool.set_status(inst.id, InstanceStatus.IDLE)
    queue = QueueManager()
    for _ in range(5):
        queue.enqueue(Task(payload={"file_name": "a.pdf", "file_base64": ""}))

    sched = Scheduler(queue, pool, CenterConfig(schedule_strategy="least_loaded"))
    await sched._dispatch_pending_tasks()

    # 单节点并发上限 3 → 恰好派 3 个，队列剩 2
    assert pool.get_instance(inst.id).active_task_count == 3
    assert queue.size() == 2


async def test_release_frees_one_slot(monkeypatch):
    monkeypatch.setattr("app.services.scheduler.database.update_task_status", _noop)
    pool = InstancePool()
    inst = pool.add_instance(url="http://a", name="a", max_concurrency=2)
    pool.set_status(inst.id, InstanceStatus.IDLE)
    pool.assign_task(inst.id, "t1")
    pool.assign_task(inst.id, "t2")

    sched = Scheduler(QueueManager(), pool, CenterConfig())
    sched._release_instance(inst.id, "t1")
    assert pool.get_instance(inst.id).active_task_count == 1
    assert pool.get_instance(inst.id).status == InstanceStatus.BUSY
```

> 注：`QueueManager.size()` 若不存在，用 `len(queue.get_all())` 替代（先 `rg "def size" app/services/queue_manager.py` 确认；没有则在测试里改用 `len(queue.get_all())`）。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_scheduler_concurrency.py -v`
Expected: FAIL（`_release_instance` 只接受 1 个参数 / 派发只派 1 个就停）

- [ ] **Step 3: 实现**

在 `app/services/scheduler.py` 修改三处：

(1) 派发循环 `_dispatch_pending_tasks`（约 83-94 行）改为按策略取可用节点：

```python
    async def _dispatch_pending_tasks(self) -> None:
        """Dispatch pending tasks to available instances (capacity-aware)."""
        while True:
            instance = self.pool.get_available_instance(self.config.schedule_strategy)
            if not instance:
                break

            task = self.queue.dequeue()
            if not task:
                break

            await self._dispatch_task(task, instance.id)
```

(2) `_dispatch_task` 内（约 109-111 行）把 `set_status + set_current_task + increment_total_tasks` 三行替换为一行：

```python
        self.pool.assign_task(instance_id, task.id)
```

(3) `_execute_task` 的 `finally`（约 152 行）传入 task_id，并改写 `_release_instance`（306-311 行）：

```python
        finally:
            self._release_instance(instance_id, task.id)
```

```python
    def _release_instance(self, instance_id: str, task_id: str) -> None:
        """Release one in-flight task slot after completion."""
        self.pool.release_task(instance_id, task_id)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_scheduler_concurrency.py tests/test_scheduler_protocol.py -v`
Expected: PASS（新测试通过；原 `test_scheduler_protocol.py` 仍通过——它直接调 `_execute_task`，其 `finally` 现在调 `release_task("...", task.id)`，节点在途集合中无该 id 时安全无副作用）

- [ ] **Step 5: 提交**

```bash
git add app/services/scheduler.py tests/test_scheduler_concurrency.py
git commit -m "feat(scheduler): capacity-aware dispatch + per-task release"
```

---

### Task 6: 持久化并发/优先级字段

**Files:**
- Modify: `app/services/database.py`
- Test: `tests/test_database_concurrency.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_database_concurrency.py
import pytest
from app.services import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))


async def test_save_and_load_concurrency_fields(temp_db):
    await database.init_database()
    await database.save_instance(
        instance_id="i1", name="n", url="http://x",
        max_concurrency=6, schedule_priority=3,
    )
    row = next(r for r in await database.load_instances() if r["id"] == "i1")
    assert row["max_concurrency"] == 6
    assert row["schedule_priority"] == 3


async def test_update_concurrency_fields(temp_db):
    await database.init_database()
    await database.save_instance(instance_id="i2", name="n", url="http://x")
    await database.update_instance_config("i2", max_concurrency=8, schedule_priority=5)
    row = next(r for r in await database.load_instances() if r["id"] == "i2")
    assert row["max_concurrency"] == 8
    assert row["schedule_priority"] == 5


async def test_legacy_rows_default_concurrency(temp_db):
    await database.init_database()
    await database.save_instance(instance_id="i3", name="n", url="http://x")
    row = next(r for r in await database.load_instances() if r["id"] == "i3")
    assert row["max_concurrency"] == 1
    assert row["schedule_priority"] == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_database_concurrency.py -v`
Expected: FAIL（`save_instance` 不接受 `max_concurrency` / `load_instances` 无该键）

- [ ] **Step 3: 实现**

(1) 迁移：在 `init_database` 的协议列迁移循环（50-59 行）里追加两条 DDL：

```python
            "ALTER TABLE instances ADD COLUMN poll_interval INTEGER DEFAULT 3",
            "ALTER TABLE instances ADD COLUMN max_concurrency INTEGER DEFAULT 1",
            "ALTER TABLE instances ADD COLUMN schedule_priority INTEGER DEFAULT 0",
```

(2) `load_instances` 的每行 dict 末尾（`poll_interval` 之后）追加：

```python
                        "max_concurrency": row["max_concurrency"] if "max_concurrency" in row.keys() and row["max_concurrency"] is not None else 1,
                        "schedule_priority": row["schedule_priority"] if "schedule_priority" in row.keys() and row["schedule_priority"] is not None else 0,
```

(3) `save_instance` 签名追加参数，并把列加入 INSERT：

```python
async def save_instance(instance_id: str, name: str, url: str, enabled: bool = True,
                        total_tasks: int = 0, failed_tasks: int = 0,
                        backend: str = "pipeline", protocol: str = "file_parse",
                        api_key: str | None = None, model: str | None = None,
                        poll_interval: int = 3,
                        max_concurrency: int = 1, schedule_priority: int = 0) -> None:
    """Save or update an instance in database."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO instances
            (id, name, url, enabled, total_tasks, failed_tasks, created_at,
             backend, protocol, api_key, model, poll_interval,
             max_concurrency, schedule_priority)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (instance_id, name, url, int(enabled), total_tasks, failed_tasks,
              to_utc_iso(utc_now()), backend, protocol, api_key, model, poll_interval,
              max_concurrency, schedule_priority))
        await db.commit()
```

> 注意：原 `save_instance` 有一行 `from datetime import datetime`（未使用）；替换整段时可一并移除。

(4) `update_instance_config` 签名追加参数，并在 `poll_interval` 分支后新增两段：

```python
                                  model: str | None = None, poll_interval: int | None = None,
                                  max_concurrency: int | None = None,
                                  schedule_priority: int | None = None) -> None:
```

```python
    if poll_interval is not None:
        updates.append("poll_interval = ?"); params.append(poll_interval)
    if max_concurrency is not None:
        updates.append("max_concurrency = ?"); params.append(max_concurrency)
    if schedule_priority is not None:
        updates.append("schedule_priority = ?"); params.append(schedule_priority)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_database_concurrency.py tests/test_database_protocol.py -v`
Expected: PASS（新 3 条 + 原协议 3 条）

- [ ] **Step 5: 提交**

```bash
git add app/services/database.py tests/test_database_concurrency.py
git commit -m "feat(db): persist max_concurrency/schedule_priority with migration"
```

---

### Task 7: 启动时回灌新字段

此为纯接线改动（`load_persisted_data` 用模块级单例，不便单测），通过「下游 API 任务的集成测试 + 全量测试」间接验证。

**Files:**
- Modify: `app/main.py`

- [ ] **Step 1: 实现**

在 `app/main.py` 的 `load_persisted_data`（约 89-105 行）里，给 `add_instance` 调用补两个参数，并在覆盖 id 后回灌：

```python
        instance = instance_pool.add_instance(
            inst_data["url"], inst_data["name"],
            backend=inst_data.get("backend", "pipeline"),
            protocol=inst_data.get("protocol", "file_parse"),
            api_key=inst_data.get("api_key"),
            model=inst_data.get("model"),
            poll_interval=inst_data.get("poll_interval", 3),
            max_concurrency=inst_data.get("max_concurrency", 1),
            schedule_priority=inst_data.get("schedule_priority", 0),
        )
        # Override the auto-generated ID with the persisted one
        instance_pool._instances.pop(instance.id)
        instance.id = inst_data["id"]
        instance.enabled = inst_data["enabled"]
        instance.total_tasks = inst_data["total_tasks"]
        instance.failed_tasks = inst_data["failed_tasks"]
        instance.status = InstanceStatus.IDLE if instance.enabled else InstanceStatus.DISABLED
        instance_pool._instances[instance.id] = instance
```

- [ ] **Step 2: 验证导入无误**

Run: `python -c "import app.main"`
Expected: 无异常输出（退出码 0）

- [ ] **Step 3: 提交**

```bash
git add app/main.py
git commit -m "feat(main): rehydrate concurrency fields on startup"
```

---

### Task 8: API 透传与拦截

**Files:**
- Modify: `app/models/instance.py`（三个 I/O 模型）
- Modify: `app/api/instances.py`
- Test: `tests/test_instance_api_concurrency.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_instance_api_concurrency.py
import pytest
from fastapi.testclient import TestClient
from app.services import database


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    import asyncio
    asyncio.get_event_loop().run_until_complete(database.init_database())
    from app.main import app
    return TestClient(app)


def test_create_instance_with_concurrency(client):
    r = client.post("/api/instances", json={
        "name": "n", "url": "http://x",
        "max_concurrency": 4, "schedule_priority": 2,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["max_concurrency"] == 4
    assert body["schedule_priority"] == 2
    assert body["active_task_count"] == 0


def test_create_defaults(client):
    r = client.post("/api/instances", json={"name": "n2", "url": "http://y"})
    body = r.json()
    assert body["max_concurrency"] == 1
    assert body["schedule_priority"] == 0


def test_patch_concurrency(client):
    cid = client.post("/api/instances", json={"name": "n3", "url": "http://z"}).json()["id"]
    r = client.patch(f"/api/instances/{cid}", json={"max_concurrency": 5})
    assert r.status_code == 200
    assert r.json()["max_concurrency"] == 5
```

> 若仓库已有 `TestClient` 的既定夹具（见 `tests/test_instance_api_protocol.py`），优先复用其写法以匹配 `app.main` 的单例初始化方式。

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_instance_api_concurrency.py -v`
Expected: FAIL（响应无 `max_concurrency` / `active_task_count` 字段）

- [ ] **Step 3: 实现**

(1) `app/models/instance.py`：`InstanceCreate` 追加（`poll_interval` 之后）：

```python
    max_concurrency: int = Field(default=1, ge=1, le=1000)
    schedule_priority: int = Field(default=0, ge=0)
```

`InstanceUpdate` 追加：

```python
    max_concurrency: int | None = Field(default=None, ge=1, le=1000)
    schedule_priority: int | None = Field(default=None, ge=0)
```

`InstanceResponse` 追加（`poll_interval` 之后）：

```python
    max_concurrency: int
    schedule_priority: int
    active_task_count: int
```

(2) `app/api/instances.py` 的 `_to_response` 追加三字段：

```python
        poll_interval=inst.poll_interval,
        max_concurrency=inst.max_concurrency,
        schedule_priority=inst.schedule_priority,
        active_task_count=len(inst.active_task_ids),
    )
```

(3) `add_instance` 的 `pool.add_instance(...)` 与 `database.save_instance(...)` 调用各追加：

```python
        poll_interval=instance_create.poll_interval,
        max_concurrency=instance_create.max_concurrency,
        schedule_priority=instance_create.schedule_priority,
```

（`save_instance` 处用 `instance.max_concurrency` / `instance.schedule_priority`。）

(4) `update_instance` 的 `pool.update_instance(...)` 与 `database.update_instance_config(...)` 各追加：

```python
        poll_interval=instance_update.poll_interval,
        max_concurrency=instance_update.max_concurrency,
        schedule_priority=instance_update.schedule_priority,
```

(5) 拦截改用在途集合——`remove_instance`（80 行）与 `update_instance`（105 行）：

```python
    if instance.active_task_ids:
        raise HTTPException(status_code=400, detail="Cannot remove instance with running task")
```

```python
    if instance_update.url and instance.active_task_ids:
        raise HTTPException(status_code=400, detail="Cannot update URL while instance has running task")
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_instance_api_concurrency.py tests/test_instance_api_protocol.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/models/instance.py app/api/instances.py tests/test_instance_api_concurrency.py
git commit -m "feat(api): expose concurrency/priority/active_task_count, guard on in-flight"
```

---

### Task 9: 前端表单、在途显示与策略下拉

前端无单测框架，本任务以 `npm run build` 编译通过 + 手动核对为验证。按文件逐处修改。

**Files:**
- Modify: `ui/src/components/InstancePanel.vue`
- Modify: `ui/src/components/ConfigPanel.vue`
- Modify: `ui/src/stores/index.js`
- Modify: `ui/src/i18n/zh.js`、`ui/src/i18n/en.js`

- [ ] **Step 1: i18n 文案**

`ui/src/i18n/zh.js` 的 `instances` 块内（`pollInterval` 之后）新增：

```javascript
    maxConcurrency: '并发上限',
    schedulePriority: '调度优先级',
    inFlight: '在途',
```

`ui/src/i18n/en.js` 的 `instances` 块内对应新增：

```javascript
    maxConcurrency: 'Max concurrency',
    schedulePriority: 'Priority',
    inFlight: 'In-flight',
```

- [ ] **Step 2: InstancePanel 脚本层**

(a) `protocolExtra` 函数后新增 `schedulingExtra`：

```javascript
function schedulingExtra(form) {
  return {
    max_concurrency: Number(form.maxConcurrency) || 1,
    schedule_priority: Number(form.schedulePriority) || 0,
  }
}
```

(b) `newInstance` reactive 追加字段：

```javascript
const newInstance = reactive({ name: '', url: '', backend: 'pipeline', customBackend: '',
  protocol: 'file_parse', apiKey: '', model: '', pollInterval: 3,
  maxConcurrency: 1, schedulePriority: 0 })
```

(c) `editInstance` reactive 追加字段：

```javascript
const editInstance = reactive({ id: '', name: '', url: '', backend: 'pipeline', customBackend: '',
  hasRunningTask: false, protocol: 'file_parse', apiKey: '', model: '', pollInterval: 3,
  maxConcurrency: 1, schedulePriority: 0 })
```

(d) `openEditDialog` 内，`hasRunningTask` 改用在途数，并回灌两字段：

```javascript
  editInstance.hasRunningTask = (instance.active_task_count || 0) > 0
  editInstance.protocol = instance.protocol || 'file_parse'
  editInstance.apiKey = instance.api_key || ''
  editInstance.model = instance.model || ''
  editInstance.pollInterval = instance.poll_interval || 3
  editInstance.maxConcurrency = instance.max_concurrency || 1
  editInstance.schedulePriority = instance.schedule_priority || 0
```

(e) `saveEditInstance` 内，`Object.assign(data, protocolExtra(editInstance))` 之后追加：

```javascript
  Object.assign(data, protocolExtra(editInstance))
  Object.assign(data, schedulingExtra(editInstance))
```

(f) `addInstance` 内，提交调用合并 schedulingExtra，并在成功分支重置：

```javascript
  const extra = { ...protocolExtra(newInstance), ...schedulingExtra(newInstance) }
  const success = await store.addInstance(newInstance.name, newInstance.url, backend, extra)
```

成功分支的重置末尾追加：

```javascript
    newInstance.pollInterval = 3
    newInstance.maxConcurrency = 1
    newInstance.schedulePriority = 0
```

- [ ] **Step 3: InstancePanel 模板层**

(a) 在「新增」对话框 backend 的 `form-group`（158 行 `</div>` 之后、protocol 的 `form-group` 之前）插入：

```html
              <div class="form-group">
                <label class="form-label">{{ t('instances.maxConcurrency') }}</label>
                <input v-model.number="newInstance.maxConcurrency" type="number" min="1" max="1000"
                       class="clay-input" />
                <label class="form-label">{{ t('instances.schedulePriority') }}</label>
                <input v-model.number="newInstance.schedulePriority" type="number" min="0"
                       class="clay-input" />
              </div>
```

(b) 在「编辑」对话框 backend 的 `form-group`（255 行 `</div>` 之后、protocol 之前）插入同样一段，但 `v-model` 指向 `editInstance.maxConcurrency` / `editInstance.schedulePriority`。

(c) 节点卡片 `server-details` 内，把原「current_task_id」行（54-57 行）替换为在途/上限显示：

```html
              <div class="detail-row" :class="{ active: (instance.active_task_count || 0) > 0 }">
                <span class="detail-icon">⚡</span>
                <span class="detail-value">
                  {{ t('instances.inFlight') }} {{ instance.active_task_count || 0 }}/{{ instance.max_concurrency || 1 }}
                </span>
              </div>
```

(d) 删除按钮禁用条件（81 行）改为：

```html
              :disabled="(instance.active_task_count || 0) > 0"
```

- [ ] **Step 4: store 默认 config 加 schedule_strategy**

`ui/src/stores/index.js` 的 `config` ref 默认对象（17-26 行）末尾追加：

```javascript
    instance_timeout: 10,
    schedule_strategy: 'least_loaded'
```

- [ ] **Step 5: ConfigPanel 策略下拉**

(a) `formData` reactive（199-208 行）末尾追加：

```javascript
    instance_timeout: 10,
    schedule_strategy: 'least_loaded'
```

(b) 在「实例设置」`config-section`（126-159 行）之后、`modal-body` 结束 `</div>`（160 行）之前，插入调度策略段：

```html
            <!-- Scheduling Settings -->
            <div class="config-section">
              <div class="section-header">
                <span class="section-icon">🧭</span>
                <span class="section-title">调度策略</span>
              </div>
              <div class="config-grid">
                <div class="config-item" style="grid-column: 1 / -1;">
                  <label class="config-label">节点分发策略</label>
                  <div class="input-group">
                    <select v-model="formData.schedule_strategy" class="clay-input">
                      <option value="least_loaded">负载优先（占用率最低）</option>
                      <option value="fill_first">填满优先（高优先级先填满）</option>
                      <option value="round_robin">轮询（按优先级降序）</option>
                    </select>
                  </div>
                </div>
              </div>
            </div>
```

> `watch` 里 `Object.assign(formData, config.value)` 已会带入 `schedule_strategy`；`saveConfig` 提交 `formData` 整体，后端 `ConfigUpdate` 已支持该字段（Task 1）。

- [ ] **Step 6: 构建验证**

Run: `cd ui && npm run build`
Expected: 构建成功，无语法/模板错误。

- [ ] **Step 7: 提交**

```bash
git add ui/src/components/InstancePanel.vue ui/src/components/ConfigPanel.vue ui/src/stores/index.js ui/src/i18n/zh.js ui/src/i18n/en.js
git commit -m "feat(ui): node concurrency/priority inputs, in-flight display, strategy selector"
```

---

### Task 10: 全量回归

- [ ] **Step 1: 跑整套后端测试**

Run: `python -m pytest -q`
Expected: 全绿。若 `test_scheduler_protocol.py` / `test_instance_pool_protocol.py` 等旧用例因签名变化报错，按本计划各任务的「原测试仍通过」说明定位并修正（通常是旧测试引用了被删除的 `get_idle_instance`——改调 `get_available_instance` 或直接断言 `assign_task` 效果）。

- [ ] **Step 2: 提交（如有修订）**

```bash
git add -A && git commit -m "test: fix regressions from concurrency scheduling changes"
```

---

## 自检（Self-Review）

- **Spec 覆盖**：全局策略(Task1) / 节点并发+优先级字段(Task2) / 三策略+优先级语义(Task3) / 容量感知选节点+assign/release(Task4) / 多并发派发(Task5) / 持久化+迁移(Task6) / 启动回灌(Task7) / API+拦截(Task8) / 前端表单+显示+策略下拉(Task9) — 均有对应任务。
- **占用率语义**：Task3 `_occupancy = len(active)/max_concurrency`，与 spec「按占用率」一致。
- **优先级语义**：least_loaded 仅平局用优先级、fill_first 高优先先填满、round_robin 按优先级降序成环——与用户确认一致（Task3 测试逐条覆盖）。
- **类型/命名一致性**：`active_task_ids`(set) / `active_task_count`(property, API 响应字段) / `max_concurrency` / `schedule_priority` / `schedule_strategy` 在 model、pool、scheduler、db、api、前端全链路同名。
- **向后兼容**：`max_concurrency` 默认 1、`schedule_priority` 默认 0、`schedule_strategy` 默认 `least_loaded`；DB 迁移给旧行填默认值。







