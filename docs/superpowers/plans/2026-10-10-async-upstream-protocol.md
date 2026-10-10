# 上游异步调用协议适配 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让中心能透明调用「提交→轮询→取结果」形态的异步上游网关（第三方 token.ai-hf.cn），同时保留现有同步 `/file_parse` 上游，下游消费者无感。

**Architecture:** 引入上游协议适配器（`UpstreamProtocol`）：`FileParseProtocol`（现有同步）与 `AsyncGatewayProtocol`（新，内部完成提交+轮询+取结果）按实例 `protocol` 字段选择；scheduler 仍 `await` 一个被 `task_timeout` 包裹的协程，调度/重试/future/DB 不变。下游响应统一为「信封」schema。

**Tech Stack:** Python 3.10+、FastAPI、httpx（含 `MockTransport` 做单测）、aiosqlite、pydantic v2、pytest + pytest-asyncio（`asyncio_mode=auto`）、Vue 3 + Element Plus 前端。

参考 spec：`docs/superpowers/specs/2026-10-10-async-upstream-protocol-design.md`

---

## 文件结构

**新建：**
- `app/services/upstream/__init__.py` — 导出 `UpstreamProtocol` / `get_protocol`
- `app/services/upstream/base.py` — 抽象基类
- `app/services/upstream/file_parse.py` — `FileParseProtocol`（同步）
- `app/services/upstream/async_gateway.py` — `AsyncGatewayProtocol`（异步网关）
- `app/services/upstream/registry.py` — 协议注册表
- `app/utils/envelope.py` — 统一响应信封构造
- `tests/test_upstream_file_parse.py`
- `tests/test_upstream_async_gateway.py`
- `tests/test_envelope.py`
- `tests/test_compat_query_api.py`

**修改：**
- `app/models/instance.py` — 新增 `protocol` / `api_key` / `model` / `poll_interval`
- `app/models/task.py` — 新增 `upstream_task_id`
- `app/services/database.py` — 迁移 + 读写新字段
- `app/services/instance_pool.py` — 字段透传 + health 分支
- `app/services/scheduler.py` — `_execute_task` 改协议分发
- `app/api/instances.py` — 增改查透传新字段
- `app/api/tasks.py` — 同步/异步返回信封
- `app/main.py` — `/file_parse` 返回信封、新增兼容查询端点、实例还原带新字段
- `ui/src/components/InstancePanel.vue`、`ui/src/i18n/zh.js`、`ui/src/i18n/en.js`
- `README.md`

---

## Task 1: 实例模型新增协议字段

**Files:**
- Modify: `app/models/instance.py`
- Test: `tests/test_instance_model.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_instance_model.py
from app.models.instance import MinerUInstance, InstanceCreate, InstanceResponse


def test_instance_defaults_to_file_parse_protocol():
    inst = MinerUInstance(name="n", url="http://x")
    assert inst.protocol == "file_parse"
    assert inst.api_key is None
    assert inst.model is None
    assert inst.poll_interval == 3


def test_instance_create_accepts_async_gateway_fields():
    c = InstanceCreate(name="n", url="http://x", protocol="async_gateway",
                       api_key="sk-1", model="Mineru-3.4.5-SS", poll_interval=5)
    assert c.protocol == "async_gateway"
    assert c.api_key == "sk-1"
    assert c.model == "Mineru-3.4.5-SS"
    assert c.poll_interval == 5


def test_instance_response_exposes_protocol_fields():
    fields = InstanceResponse.model_fields
    assert {"protocol", "api_key", "model", "poll_interval"} <= set(fields)
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_instance_model.py -v`
Expected: FAIL（`protocol` 等字段不存在 / 校验错误）

- [ ] **Step 3: 实现 — 在 `app/models/instance.py` 增加枚举与字段**

在 `BackendType` 之后新增：
```python
class ProtocolType(str, Enum):
    """上游调用协议"""
    FILE_PARSE = "file_parse"        # 同步 /file_parse
    ASYNC_GATEWAY = "async_gateway"  # 异步网关：提交→轮询→取结果
```

`MinerUInstance` 的 `backend` 字段后追加：
```python
    protocol: str = ProtocolType.FILE_PARSE.value
    api_key: str | None = None
    model: str | None = None
    poll_interval: int = Field(default=3, ge=1, le=60)
```

`InstanceCreate` 追加：
```python
    protocol: str = ProtocolType.FILE_PARSE.value
    api_key: str | None = None
    model: str | None = None
    poll_interval: int = Field(default=3, ge=1, le=60)
```

`InstanceUpdate` 追加（均可选）：
```python
    protocol: str | None = None
    api_key: str | None = None
    model: str | None = None
    poll_interval: int | None = Field(default=None, ge=1, le=60)
```

`InstanceResponse` 追加：
```python
    protocol: str
    api_key: str | None
    model: str | None
    poll_interval: int
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_instance_model.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/models/instance.py tests/test_instance_model.py
git commit -m "feat(instance): add protocol/api_key/model/poll_interval fields"
```

---

## Task 2: 数据库迁移与读写新字段

**Files:**
- Modify: `app/services/database.py`
- Test: `tests/test_database_protocol.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_database_protocol.py
import pytest
from app.services import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))


async def test_save_and_load_async_gateway_instance(temp_db):
    await database.init_database()
    await database.save_instance(
        instance_id="i1", name="gw", url="http://gw", enabled=True,
        backend="pipeline", protocol="async_gateway",
        api_key="sk-1", model="Mineru-3.4.5-SS", poll_interval=5,
    )
    rows = await database.load_instances()
    row = next(r for r in rows if r["id"] == "i1")
    assert row["protocol"] == "async_gateway"
    assert row["api_key"] == "sk-1"
    assert row["model"] == "Mineru-3.4.5-SS"
    assert row["poll_interval"] == 5


async def test_update_instance_config_updates_protocol_fields(temp_db):
    await database.init_database()
    await database.save_instance(instance_id="i2", name="n", url="http://x")
    await database.update_instance_config(
        "i2", protocol="async_gateway", api_key="sk-2",
        model="M", poll_interval=4,
    )
    row = next(r for r in await database.load_instances() if r["id"] == "i2")
    assert row["protocol"] == "async_gateway"
    assert row["api_key"] == "sk-2"
    assert row["poll_interval"] == 4


async def test_legacy_instance_defaults(temp_db):
    """老实例（无新列值）回落默认。"""
    await database.init_database()
    await database.save_instance(instance_id="i3", name="n", url="http://x")
    row = next(r for r in await database.load_instances() if r["id"] == "i3")
    assert row["protocol"] == "file_parse"
    assert row["poll_interval"] == 3
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_database_protocol.py -v`
Expected: FAIL（`save_instance` 不接受新参数 / 列不存在）

- [ ] **Step 3: 实现迁移 — `init_database()`**

在 `app/services/database.py` 的 backend 迁移块（`ALTER TABLE instances ADD COLUMN backend ...`）之后追加：
```python
        # Migrate: add protocol-related columns if missing
        for ddl in (
            "ALTER TABLE instances ADD COLUMN protocol TEXT DEFAULT 'file_parse'",
            "ALTER TABLE instances ADD COLUMN api_key TEXT",
            "ALTER TABLE instances ADD COLUMN model TEXT",
            "ALTER TABLE instances ADD COLUMN poll_interval INTEGER DEFAULT 3",
        ):
            try:
                await db.execute(ddl)
            except Exception:
                pass  # Column already exists
```

- [ ] **Step 4: 实现读取 — `load_instances()`**

在 append 的字典里（`"backend": ...` 之后）追加，用 `row.keys()` 兜底老库：
```python
                        "protocol": row["protocol"] if "protocol" in row.keys() and row["protocol"] else "file_parse",
                        "api_key": row["api_key"] if "api_key" in row.keys() else None,
                        "model": row["model"] if "model" in row.keys() else None,
                        "poll_interval": row["poll_interval"] if "poll_interval" in row.keys() and row["poll_interval"] is not None else 3,
```

- [ ] **Step 5: 实现写入 — `save_instance()`**

把签名与 SQL 改为：
```python
async def save_instance(instance_id: str, name: str, url: str, enabled: bool = True,
                        total_tasks: int = 0, failed_tasks: int = 0,
                        backend: str = "pipeline", protocol: str = "file_parse",
                        api_key: str | None = None, model: str | None = None,
                        poll_interval: int = 3) -> None:
    """Save or update an instance in database."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO instances
            (id, name, url, enabled, total_tasks, failed_tasks, created_at,
             backend, protocol, api_key, model, poll_interval)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (instance_id, name, url, int(enabled), total_tasks, failed_tasks,
              to_utc_iso(utc_now()), backend, protocol, api_key, model, poll_interval))
        await db.commit()
```

- [ ] **Step 6: 实现更新 — `update_instance_config()`**

签名加参数，并在现有 `backend` 分支后追加对应 `updates`/`params`：
```python
async def update_instance_config(instance_id: str, name: str | None = None,
                                  url: str | None = None, backend: str | None = None,
                                  protocol: str | None = None, api_key: str | None = None,
                                  model: str | None = None, poll_interval: int | None = None) -> None:
```
```python
    if protocol is not None:
        updates.append("protocol = ?"); params.append(protocol)
    if api_key is not None:
        updates.append("api_key = ?"); params.append(api_key)
    if model is not None:
        updates.append("model = ?"); params.append(model)
    if poll_interval is not None:
        updates.append("poll_interval = ?"); params.append(poll_interval)
```

- [ ] **Step 7: 运行确认通过**

Run: `uv run pytest tests/test_database_protocol.py -v`
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add app/services/database.py tests/test_database_protocol.py
git commit -m "feat(db): persist protocol/api_key/model/poll_interval for instances"
```

---

## Task 3: 实例池透传新字段 + 异步实例健康检查分支

**Files:**
- Modify: `app/services/instance_pool.py`
- Test: `tests/test_instance_pool_protocol.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_instance_pool_protocol.py
from app.services.instance_pool import InstancePool
from app.models.instance import InstanceStatus


def test_add_instance_stores_protocol_fields():
    pool = InstancePool()
    inst = pool.add_instance(url="http://gw", name="gw", backend="pipeline",
                             protocol="async_gateway", api_key="sk-1",
                             model="M", poll_interval=5)
    assert inst.protocol == "async_gateway"
    assert inst.api_key == "sk-1"
    assert inst.model == "M"
    assert inst.poll_interval == 5


def test_update_instance_updates_protocol_fields():
    pool = InstancePool()
    inst = pool.add_instance(url="http://x", name="n")
    updated = pool.update_instance(inst.id, protocol="async_gateway",
                                   api_key="sk-2", model="M2", poll_interval=4)
    assert updated.protocol == "async_gateway"
    assert updated.api_key == "sk-2"
    assert updated.poll_interval == 4


async def test_health_check_marks_async_gateway_idle_without_probe():
    pool = InstancePool()
    inst = pool.add_instance(url="http://unreachable.invalid", name="gw",
                             protocol="async_gateway", api_key="sk", model="M")
    pool.set_status(inst.id, InstanceStatus.OFFLINE)
    await pool.health_check(timeout=1)
    # 不发探测请求，直接视为可用
    assert pool.get_instance(inst.id).status == InstanceStatus.IDLE
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_instance_pool_protocol.py -v`
Expected: FAIL（`add_instance` 不接受新参数等）

- [ ] **Step 3: 实现 — `add_instance()`**

```python
    def add_instance(self, url: str, name: str, backend: str = "pipeline",
                     protocol: str = "file_parse", api_key: str | None = None,
                     model: str | None = None, poll_interval: int = 3) -> MinerUInstance:
        """Add a new instance to the pool."""
        instance = MinerUInstance(
            name=name, url=url.rstrip("/"), backend=backend,
            protocol=protocol, api_key=api_key, model=model, poll_interval=poll_interval,
        )
        with self._lock:
            self._instances[instance.id] = instance
            self._notify_change()
        return instance
```

- [ ] **Step 4: 实现 — `update_instance()`**

签名追加 `protocol/api_key/model/poll_interval`（默认 None），在 `backend` 分支后追加：
```python
    def update_instance(self, instance_id: str, name: str | None = None,
                        url: str | None = None, backend: str | None = None,
                        protocol: str | None = None, api_key: str | None = None,
                        model: str | None = None, poll_interval: int | None = None) -> MinerUInstance | None:
        with self._lock:
            if instance_id not in self._instances:
                return None
            instance = self._instances[instance_id]
            if name is not None:
                instance.name = name
            if url is not None:
                instance.url = url.rstrip("/")
            if backend is not None:
                instance.backend = backend
            if protocol is not None:
                instance.protocol = protocol
            if api_key is not None:
                instance.api_key = api_key
            if model is not None:
                instance.model = model
            if poll_interval is not None:
                instance.poll_interval = poll_interval
            self._notify_change()
            return instance
```

- [ ] **Step 5: 实现 — `health_check()` 分支**

在 `for instance in instances:` 循环体内，`if not instance.enabled: continue` 之后追加：
```python
            # 异步网关无健康端点且需鉴权，enabled 即视为可用
            if instance.protocol == "async_gateway":
                self.update_heartbeat(instance.id)
                if instance.status in (InstanceStatus.OFFLINE, InstanceStatus.ERROR):
                    self.set_status(instance.id, InstanceStatus.IDLE)
                continue
```

- [ ] **Step 6: 运行确认通过**

Run: `uv run pytest tests/test_instance_pool_protocol.py -v`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add app/services/instance_pool.py tests/test_instance_pool_protocol.py
git commit -m "feat(pool): pass through protocol fields and skip probe for async gateway"
```

---

## Task 4: 上游协议抽象 + 注册表 + FileParseProtocol

把现有 `MinerUClient.submit_task` 的逻辑迁入 `FileParseProtocol`。保留 `app/services/mineru_client.py` 暂不删（Task 7 改完 scheduler 后，若无引用可在最后清理）。

**Files:**
- Create: `app/services/upstream/__init__.py`
- Create: `app/services/upstream/base.py`
- Create: `app/services/upstream/file_parse.py`
- Create: `app/services/upstream/registry.py`
- Test: `tests/test_upstream_file_parse.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_upstream_file_parse.py
import base64
import httpx
import pytest
from app.models.instance import MinerUInstance
from app.services.upstream.file_parse import FileParseProtocol
from app.services.upstream.registry import get_protocol


def _instance(**kw):
    return MinerUInstance(name="n", url="http://up", backend="pipeline", **kw)


def _payload():
    return {"file_name": "a.pdf",
            "file_base64": base64.b64encode(b"PDFDATA").decode(),
            "backend": "auto"}


async def test_file_parse_posts_to_file_parse_and_returns_json():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content
        return httpx.Response(200, json={"backend": "pipeline", "version": "2",
                                         "results": {"a": {"md_content": "# hi"}}})

    proto = FileParseProtocol(transport=httpx.MockTransport(handler))
    result = await proto.execute(_instance(), _payload(), timeout=30)
    assert captured["url"].endswith("/file_parse")
    assert result["results"]["a"]["md_content"] == "# hi"
    # backend=auto 被替换为实例 backend
    assert b"pipeline" in captured["body"]


def test_registry_returns_file_parse_by_default():
    assert isinstance(get_protocol("file_parse"), FileParseProtocol)
    assert isinstance(get_protocol("unknown-x"), FileParseProtocol)
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_upstream_file_parse.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 `base.py`**

```python
# app/services/upstream/base.py
from abc import ABC, abstractmethod
from typing import Any

from ...models.instance import MinerUInstance


class UpstreamProtocol(ABC):
    """上游调用协议抽象。execute 内部完成全部交互并返回最终结果字典。"""

    @abstractmethod
    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        """提交（含轮询/取结果）。成功返回上游结果字典；失败抛异常。"""

    @abstractmethod
    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        ...
```

- [ ] **Step 4: 实现 `file_parse.py`**

```python
# app/services/upstream/file_parse.py
import asyncio
import base64
from typing import Any

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol


class FileParseProtocol(UpstreamProtocol):
    """同步 MinerU /file_parse 协议（原 MinerUClient 行为）。"""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport  # 测试注入

    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        payload = dict(payload)
        if (payload.get("backend") in (None, "", "auto")) and instance.backend:
            payload["backend"] = instance.backend

        file_base64 = payload.get("file_base64", "")
        file_name = payload.get("file_name", "document.pdf")
        file_content = await asyncio.to_thread(base64.b64decode, file_base64)

        data = {k: v for k, v in payload.items() if k not in {"file_base64", "file_name"}}

        async with httpx.AsyncClient(timeout=timeout + 10, transport=self._transport) as client:
            resp = await client.post(
                f"{instance.url.rstrip('/')}/file_parse",
                files={"files": (file_name, file_content, "application/pdf")},
                data=data,
            )
            resp.raise_for_status()
            return resp.json()

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                resp = await client.get(f"{instance.url.rstrip('/')}/openapi.json")
                return resp.status_code == 200
        except Exception:
            return False
```

- [ ] **Step 5: 实现 `registry.py` 与 `__init__.py`**

```python
# app/services/upstream/registry.py
from .base import UpstreamProtocol
from .file_parse import FileParseProtocol
from .async_gateway import AsyncGatewayProtocol

_PROTOCOLS: dict[str, UpstreamProtocol] = {
    "file_parse": FileParseProtocol(),
    "async_gateway": AsyncGatewayProtocol(),
}


def get_protocol(name: str | None) -> UpstreamProtocol:
    return _PROTOCOLS.get(name or "file_parse", _PROTOCOLS["file_parse"])
```
```python
# app/services/upstream/__init__.py
from .base import UpstreamProtocol
from .registry import get_protocol

__all__ = ["UpstreamProtocol", "get_protocol"]
```

> 注意：`registry.py` 导入了 `AsyncGatewayProtocol`（Task 5 创建）。本任务先建一个最小占位类让导入成立，Task 5 再补实现：在 `async_gateway.py` 写 `class AsyncGatewayProtocol(UpstreamProtocol)` 并让 `execute`/`health_check` 暂时 `raise NotImplementedError`。本任务测试不触发它。

- [ ] **Step 6: 建占位 `async_gateway.py`**

```python
# app/services/upstream/async_gateway.py
from typing import Any
from ...models.instance import MinerUInstance
from .base import UpstreamProtocol


class AsyncGatewayProtocol(UpstreamProtocol):
    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        raise NotImplementedError  # Task 5

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        return True
```

- [ ] **Step 7: 运行确认通过**

Run: `uv run pytest tests/test_upstream_file_parse.py -v`
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add app/services/upstream tests/test_upstream_file_parse.py
git commit -m "feat(upstream): add protocol abstraction, registry and FileParseProtocol"
```

---

## Task 5: AsyncGatewayProtocol（提交 + 轮询 + 取结果 + 载荷映射）

**Files:**
- Modify: `app/services/upstream/async_gateway.py`
- Test: `tests/test_upstream_async_gateway.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_upstream_async_gateway.py
import base64
import httpx
import pytest
from app.models.instance import MinerUInstance
from app.services.upstream.async_gateway import AsyncGatewayProtocol, build_gateway_form


def _instance(**kw):
    kw.setdefault("protocol", "async_gateway")
    kw.setdefault("api_key", "sk-1")
    kw.setdefault("model", "Mineru-3.4.5-SS")
    kw.setdefault("poll_interval", 1)
    return MinerUInstance(name="gw", url="http://gw", **kw)


def _payload():
    return {"file_name": "sample.pdf",
            "file_base64": base64.b64encode(b"PDF").decode(),
            "backend": "auto", "return_md": "true", "return_middle_json": "false",
            "lang_list": "ch", "start_page_id": "0"}


def test_build_form_maps_fields_and_bools():
    files, data = build_gateway_form(_payload(), _instance(backend="hybrid-engine"))
    assert files[0][0] == "files"
    assert data["model"] == "Mineru-3.4.5-SS"
    assert data["backend"] == "hybrid-engine"       # auto -> 实例 backend
    assert data["return_md"] is True                # "true" -> bool
    assert data["return_middle_json"] is False
    assert data["lang_list"] == "ch"


async def test_execute_submit_poll_result_happy_path(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _noop_sleep)
    calls = {"status": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        assert request.headers["authorization"] == "Bearer sk-1"
        if request.method == "POST" and p == "/v1/doc/tasks":
            return httpx.Response(200, json={
                "task_id": "task_x", "status": "pending",
                "status_url": "http://gw/v1/doc/tasks/task_x",
                "result_url": "http://gw/v1/doc/tasks/task_x/result"})
        if request.method == "GET" and p == "/v1/doc/tasks/task_x":
            calls["status"] += 1
            status = "processing" if calls["status"] == 1 else "completed"
            return httpx.Response(200, json={"task_id": "task_x", "status": status, "error": None})
        if request.method == "GET" and p == "/v1/doc/tasks/task_x/result":
            return httpx.Response(200, json={"backend": "hybrid-engine", "version": "3.4.5",
                                             "results": {"sample": {"md_content": "# ok"}}})
        return httpx.Response(404)

    proto = AsyncGatewayProtocol(transport=httpx.MockTransport(handler))
    result = await proto.execute(_instance(), _payload(), timeout=30)
    assert result["results"]["sample"]["md_content"] == "# ok"
    assert calls["status"] == 2  # processing 后再 completed


async def test_execute_raises_on_failed_status(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _noop_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "t", "status": "pending",
                                             "status_url": "http://gw/v1/doc/tasks/t",
                                             "result_url": "http://gw/v1/doc/tasks/t/result"})
        return httpx.Response(200, json={"task_id": "t", "status": "failed", "error": "boom"})

    proto = AsyncGatewayProtocol(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="boom"):
        await proto.execute(_instance(), _payload(), timeout=30)


async def _noop_sleep(*a, **k):
    return None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_upstream_async_gateway.py -v`
Expected: FAIL（`build_gateway_form` 不存在 / `execute` 为 NotImplementedError）

- [ ] **Step 3: 实现 `async_gateway.py`（上半：映射 + 常量 + 提交）**

替换占位文件内容：
```python
# app/services/upstream/async_gateway.py
import asyncio
import base64
from typing import Any

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol

SUBMIT_PATH = "/v1/doc/tasks"
DONE_STATUSES = {"completed"}
FAIL_STATUSES = {"failed"}

# 透传给网关的表单字段；bool 字段会做 "true"/"false" -> bool 转换
_BOOL_FIELDS = {"return_md", "return_middle_json", "return_model_output",
                "return_images", "return_content_list", "formula_enable",
                "table_enable", "image_analysis", "response_format_zip"}
_PASS_FIELDS = {"lang_list", "parse_method", "effort", "start_page_id",
                "end_page_id", "server_url"} | _BOOL_FIELDS


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() == "true"


def build_gateway_form(payload: dict[str, Any], instance: MinerUInstance):
    """中心 payload -> (files, data)。"""
    file_name = payload.get("file_name", "document.pdf")
    file_bytes = base64.b64decode(payload.get("file_base64", ""))
    files = [("files", (file_name, file_bytes, "application/octet-stream"))]

    backend = payload.get("backend")
    if backend in (None, "", "auto"):
        backend = instance.backend

    data: dict[str, Any] = {"model": instance.model, "backend": backend}
    for key in _PASS_FIELDS:
        if key in payload and payload[key] is not None:
            data[key] = _to_bool(payload[key]) if key in _BOOL_FIELDS else payload[key]
    return files, data
```

- [ ] **Step 4: 实现 `async_gateway.py`（下半：协议类）**

接着上面继续写入同一文件：
```python
class AsyncGatewayProtocol(UpstreamProtocol):
    """异步网关协议：提交 -> 轮询 -> 取结果。"""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport

    def _headers(self, instance: MinerUInstance) -> dict[str, str]:
        return {"Authorization": f"Bearer {instance.api_key}"}

    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        base = instance.url.rstrip("/")
        files, data = build_gateway_form(payload, instance)
        async with httpx.AsyncClient(timeout=timeout + 10, transport=self._transport) as client:
            # ① 提交
            resp = await client.post(f"{base}{SUBMIT_PATH}", files=files, data=data,
                                     headers=self._headers(instance))
            resp.raise_for_status()
            submit = resp.json()
            task_id = submit.get("task_id")
            status_url = submit.get("status_url") or f"{base}{SUBMIT_PATH}/{task_id}"
            result_url = submit.get("result_url") or f"{base}{SUBMIT_PATH}/{task_id}/result"

            # ② 轮询
            while True:
                st = await client.get(status_url, headers=self._headers(instance))
                st.raise_for_status()
                body = st.json()
                status = (body.get("status") or "").lower()
                if status in FAIL_STATUSES:
                    raise RuntimeError(body.get("error") or "gateway task failed")
                if status in DONE_STATUSES:
                    break
                await asyncio.sleep(instance.poll_interval)

            # ③ 取结果
            rr = await client.get(result_url, headers=self._headers(instance))
            rr.raise_for_status()
            result = rr.json()
            if task_id:
                result.setdefault("task_id", task_id)
            return result

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        # 无健康端点：由 instance_pool 对 async_gateway 跳过探测，这里恒 True
        return True
```

- [ ] **Step 5: 运行确认通过**

Run: `uv run pytest tests/test_upstream_async_gateway.py -v`
Expected: PASS（3 条）

- [ ] **Step 6: 提交**

```bash
git add app/services/upstream/async_gateway.py tests/test_upstream_async_gateway.py
git commit -m "feat(upstream): implement AsyncGatewayProtocol submit/poll/result + payload mapping"
```

---

## Task 6: scheduler 按协议分发 + Task 记录上游 id

**Files:**
- Modify: `app/models/task.py`（加 `upstream_task_id`）
- Modify: `app/services/scheduler.py`（`_execute_task`）
- Test: `tests/test_scheduler_protocol.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_scheduler_protocol.py
import pytest
from app.services.queue_manager import QueueManager
from app.services.instance_pool import InstancePool
from app.services.scheduler import Scheduler
from app.models.config import CenterConfig
from app.models.task import Task
from app.models.instance import InstanceStatus


class _FakeProtocol:
    def __init__(self):
        self.seen = None
    async def execute(self, instance, payload, *, timeout):
        self.seen = instance
        return {"backend": instance.backend, "version": "x",
                "results": {"a": {"md_content": "# done"}}}
    async def health_check(self, instance, timeout):
        return True


async def test_execute_task_uses_protocol_from_instance(monkeypatch):
    fake = _FakeProtocol()
    monkeypatch.setattr("app.services.scheduler.get_protocol", lambda name: fake)
    monkeypatch.setattr("app.services.scheduler.database.update_task_status",
                        _noop)

    pool = InstancePool()
    inst = pool.add_instance(url="http://gw", name="gw", protocol="async_gateway",
                             api_key="sk", model="M")
    pool.set_status(inst.id, InstanceStatus.IDLE)
    queue = QueueManager()
    sched = Scheduler(queue, pool, CenterConfig())

    task = Task(payload={"file_name": "a.pdf", "file_base64": ""})
    await sched._execute_task(task, inst.id)

    assert fake.seen.id == inst.id          # 用了该实例的协议
    assert task.result["results"]["a"]["md_content"] == "# done"


async def _noop(*a, **k):
    return None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_scheduler_protocol.py -v`
Expected: FAIL（`app.services.scheduler.get_protocol` 不存在）

- [ ] **Step 3: 实现 — `app/models/task.py`**

`Task` 的 `instance_id` 字段后追加：
```python
    upstream_task_id: str | None = None
```

- [ ] **Step 4: 实现 — `app/services/scheduler.py`**

顶部 import 处把 `from .mineru_client import MinerUClient` 替换为：
```python
from .upstream import get_protocol
```

`_execute_task` 中：
```python
    async def _execute_task(self, task: Task, instance_id: str) -> None:
        """Execute task on instance."""
        instance = self.pool.get_instance(instance_id)
        if not instance:
            await self._handle_task_failure(task, "Instance not found")
            return

        protocol = get_protocol(instance.protocol)

        try:
            result = await asyncio.wait_for(
                protocol.execute(instance, task.payload, timeout=self.config.task_timeout),
                timeout=self.config.task_timeout
            )
            await self._handle_task_success(task, result)
        except asyncio.TimeoutError:
            await self._handle_task_timeout(task)
        except Exception as e:
            await self._handle_task_failure(task, str(e))
        finally:
            self._release_instance(instance_id)
```

- [ ] **Step 5: 运行确认通过（含既有 scheduler 测试）**

Run: `uv run pytest tests/test_scheduler_protocol.py tests/test_scheduler.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add app/models/task.py app/services/scheduler.py tests/test_scheduler_protocol.py
git commit -m "feat(scheduler): dispatch upstream call via protocol registry"
```

---

## Task 7: 统一响应信封构造

**Files:**
- Create: `app/utils/envelope.py`
- Test: `tests/test_envelope.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_envelope.py
from app.models.task import Task, TaskStatus
from app.utils.envelope import build_envelope, envelope_status


def test_envelope_status_mapping():
    assert envelope_status(TaskStatus.COMPLETED) == "completed"
    assert envelope_status(TaskStatus.PENDING) == "pending"
    assert envelope_status(TaskStatus.RUNNING) == "processing"
    assert envelope_status(TaskStatus.FAILED) == "failed"
    assert envelope_status(TaskStatus.TIMEOUT) == "failed"
    assert envelope_status(TaskStatus.CANCELLED) == "failed"


def test_build_envelope_completed_with_results():
    task = Task(payload={"file_name": "霍邱建设项目.pdf"})
    task.status = TaskStatus.COMPLETED
    task.result = {"backend": "vlm-engine", "version": "3.4.5",
                   "results": {"霍邱建设项目": {"md_content": "# x"}}}
    env = build_envelope(task, "http://127.0.0.1:8000", include_results=True)

    assert env["task_id"] == task.id
    assert env["status"] == "completed"
    assert env["backend"] == "vlm-engine"
    assert env["version"] == "3.4.5"
    assert env["file_names"] == ["霍邱建设项目"]
    assert env["error"] is None
    assert env["status_url"] == f"http://127.0.0.1:8000/tasks/{task.id}"
    assert env["result_url"] == f"http://127.0.0.1:8000/tasks/{task.id}/result"
    assert env["results"]["霍邱建设项目"]["md_content"] == "# x"


def test_build_envelope_pending_omits_results():
    task = Task(payload={"file_name": "a.pdf"})
    env = build_envelope(task, "http://h/", include_results=False)
    assert env["status"] == "pending"
    assert env["results"] == {}
    assert env["backend"] is None
    assert env["status_url"] == "http://h/tasks/" + task.id  # base 末尾 / 被去掉
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_envelope.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 `app/utils/envelope.py`**

```python
# app/utils/envelope.py
import os
from typing import Any

from ..models.task import Task, TaskStatus
from .time import to_utc_iso

_STATUS_MAP = {
    TaskStatus.PENDING: "pending",
    TaskStatus.RUNNING: "processing",
    TaskStatus.COMPLETED: "completed",
    TaskStatus.FAILED: "failed",
    TaskStatus.TIMEOUT: "failed",
    TaskStatus.CANCELLED: "failed",
}


def envelope_status(status: TaskStatus | str) -> str:
    if isinstance(status, str):
        status = TaskStatus(status)
    return _STATUS_MAP.get(status, "pending")


def _file_names(task: Task, results: dict) -> list[str]:
    if results:
        return list(results.keys())
    name = (task.payload or {}).get("file_name")
    if name:
        return [os.path.splitext(name)[0]]
    return []


def build_envelope(task: Task, request_base: str, *, include_results: bool) -> dict[str, Any]:
    base = request_base.rstrip("/")
    raw = task.result or {}
    results = raw.get("results", {}) if include_results else {}
    return {
        "task_id": task.id,
        "status": envelope_status(task.status),
        "backend": raw.get("backend"),
        "file_names": _file_names(task, raw.get("results", {})),
        "created_at": to_utc_iso(task.created_at),
        "started_at": to_utc_iso(task.started_at),
        "completed_at": to_utc_iso(task.completed_at),
        "error": task.error,
        "status_url": f"{base}/tasks/{task.id}",
        "result_url": f"{base}/tasks/{task.id}/result",
        "version": raw.get("version"),
        "results": results,
    }
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_envelope.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/utils/envelope.py tests/test_envelope.py
git commit -m "feat(envelope): add unified downstream response envelope builder"
```

---

## Task 8: 任务结果入库（异步查询的前置）

> **背景**：当前 `tasks` 表没有 `result` 列，任务完成后 `task.result` 只存在于内存，一旦从 `_running_tasks` 弹出就无法再取。异步下游「提交后再查结果」必须让结果可持久检索。本任务补 `result` 列与单任务查询。

**Files:**
- Modify: `app/services/database.py`
- Test: `tests/test_database_result.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_database_result.py
import pytest
from app.services import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))


async def test_update_and_get_task_result(temp_db):
    await database.init_database()
    await database.save_task(task_id="t1", status="pending", priority=5,
                             payload={"file_name": "a.pdf"}, file_name="a.pdf",
                             created_at="2026-10-10T00:00:00+00:00")
    await database.update_task_status(
        "t1", "completed",
        result={"backend": "vlm-engine", "version": "3.4.5",
                "results": {"a": {"md_content": "# x"}}},
    )
    row = await database.get_task("t1")
    assert row["status"] == "completed"
    assert row["result"]["results"]["a"]["md_content"] == "# x"


async def test_get_task_missing_returns_none(temp_db):
    await database.init_database()
    assert await database.get_task("nope") is None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_database_result.py -v`
Expected: FAIL（`get_task` 不存在 / `result` 不被接受）

- [ ] **Step 3: 迁移 — `init_database()`**

在 tasks 表的 `ALTER TABLE tasks ADD COLUMN request_url` 块后追加：
```python
        try:
            await db.execute("ALTER TABLE tasks ADD COLUMN result TEXT")
        except Exception:
            pass
```

- [ ] **Step 4: `update_task_status()` 支持 `result`**

把 `result` 加入允许字段并 JSON 序列化：
```python
    allowed_fields = ['started_at', 'completed_at', 'instance_id', 'instance_name',
                      'error', 'retry_count', 'duration', 'request_url', 'result']

    for field in allowed_fields:
        if field in kwargs:
            updates.append(f"{field} = ?")
            value = kwargs[field]
            if field == 'result' and value is not None and not isinstance(value, str):
                value = json.dumps(value)
            params.append(value)
```

- [ ] **Step 5: 新增 `get_task()`**

在 `get_tasks_by_status` 之前新增：
```python
async def get_task(task_id: str) -> dict[str, Any] | None:
    """按 ID 取单个任务（含反序列化的 result）。"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            keys = row.keys()
            data = {k: row[k] for k in keys}
            if "result" in keys and row["result"]:
                try:
                    data["result"] = json.loads(row["result"])
                except (json.JSONDecodeError, TypeError):
                    data["result"] = None
            else:
                data["result"] = None
            return data
```

- [ ] **Step 6: 运行确认通过**

Run: `uv run pytest tests/test_database_result.py -v`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add app/services/database.py tests/test_database_result.py
git commit -m "feat(db): persist task result and add single-task lookup"
```

---

## Task 9: scheduler 成功时持久化结果

**Files:**
- Modify: `app/services/scheduler.py`（`_handle_task_success`）
- Test: `tests/test_scheduler_result_persist.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_scheduler_result_persist.py
import pytest
from app.services.queue_manager import QueueManager
from app.services.instance_pool import InstancePool
from app.services.scheduler import Scheduler
from app.models.config import CenterConfig
from app.models.task import Task


async def test_handle_success_persists_result(monkeypatch):
    captured = {}

    async def fake_update(task_id, status, **kwargs):
        captured.update(kwargs)
        captured["status"] = status

    monkeypatch.setattr("app.services.scheduler.database.update_task_status", fake_update)

    sched = Scheduler(QueueManager(), InstancePool(), CenterConfig())
    task = Task(payload={"file_name": "a.pdf"})
    result = {"backend": "vlm-engine", "version": "3.4.5",
              "results": {"a": {"md_content": "# x"}}}
    await sched._handle_task_success(task, result)

    assert captured["status"] == "completed"
    assert captured["result"] == result
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_scheduler_result_persist.py -v`
Expected: FAIL（`result` 未传入 `update_task_status`）

- [ ] **Step 3: 实现 — `_handle_task_success`**

把其中的 `database.update_task_status(...)` 调用改为带上 `result`：
```python
            await database.update_task_status(
                task.id,
                TaskStatus.COMPLETED.value,
                completed_at=to_utc_iso(task.completed_at),
                duration=duration,
                result=result,
            )
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_scheduler_result_persist.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/services/scheduler.py tests/test_scheduler_result_persist.py
git commit -m "feat(scheduler): persist parsed result to database on success"
```

---

## Task 10: `/file_parse` 返回信封 + 兼容查询端点

**Files:**
- Modify: `app/main.py`
- Test: `tests/test_compat_query_api.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_compat_query_api.py
import httpx
import pytest
from httpx import ASGITransport
from app import main
from app.main import app
from app.models.task import Task, TaskStatus


def _client():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_get_tasks_result_from_db(monkeypatch):
    async def fake_get_task(task_id):
        t = Task(payload={"file_name": "a.pdf"})
        t.id = task_id
        t.status = TaskStatus.COMPLETED
        return {"id": task_id, "status": "completed", "error": None,
                "created_at": None, "started_at": None, "completed_at": None,
                "file_name": "a.pdf",
                "result": {"backend": "vlm-engine", "version": "3.4.5",
                           "results": {"a": {"md_content": "# x"}}}}
    monkeypatch.setattr(main.database, "get_task", fake_get_task)

    async with _client() as c:
        r = await c.get("/tasks/abc/result")
    assert r.status_code == 200
    body = r.json()
    assert body["task_id"] == "abc"
    assert body["status"] == "completed"
    assert body["results"]["a"]["md_content"] == "# x"
    assert body["result_url"].endswith("/tasks/abc/result")


async def test_get_task_status_omits_results(monkeypatch):
    async def fake_get_task(task_id):
        return {"id": task_id, "status": "processing", "error": None,
                "created_at": None, "started_at": None, "completed_at": None,
                "file_name": "a.pdf", "result": None}
    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    # 队列/运行中均无该任务
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)

    async with _client() as c:
        r = await c.get("/tasks/xyz")
    assert r.status_code == 200
    assert r.json()["status"] == "processing"
    assert r.json()["results"] == {}


async def test_get_task_not_found(monkeypatch):
    async def fake_get_task(task_id):
        return None
    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)
    async with _client() as c:
        r = await c.get("/tasks/none")
    assert r.status_code == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_compat_query_api.py -v`
Expected: FAIL（端点不存在 → 404 结构不符 / 405）

- [ ] **Step 3: 实现 — imports 与辅助函数**

`app/main.py` 顶部 import 增加：
```python
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from .utils.envelope import build_envelope, envelope_status
```
（把原 `from fastapi import FastAPI, Request, UploadFile, File, Form` 替换为上面含 `HTTPException` 的版本。）

在 `/file_parse` 路由定义之前新增两个辅助函数：
```python
def _row_envelope(row: dict, base: str, include_results: bool) -> dict:
    """从 DB 行构造信封。"""
    base = base.rstrip("/")
    raw = row.get("result") or {}
    results = raw.get("results", {}) if include_results else {}
    file_names = list(raw.get("results", {}).keys())
    if not file_names and row.get("file_name"):
        file_names = [os.path.splitext(row["file_name"])[0]]
    return {
        "task_id": row["id"],
        "status": envelope_status(row["status"]),
        "backend": raw.get("backend"),
        "file_names": file_names,
        "created_at": row.get("created_at"),
        "started_at": row.get("started_at"),
        "completed_at": row.get("completed_at"),
        "error": row.get("error"),
        "status_url": f"{base}/tasks/{row['id']}",
        "result_url": f"{base}/tasks/{row['id']}/result",
        "version": raw.get("version"),
        "results": results,
    }


async def _resolve_envelope(task_id: str, base: str, include_results: bool) -> dict | None:
    task = queue_manager.get(task_id) or scheduler.get_running_task(task_id)
    if task:
        return build_envelope(task, base, include_results=include_results)
    row = await database.get_task(task_id)
    if row:
        return _row_envelope(row, base, include_results)
    return None
```

- [ ] **Step 4: 实现 — 兼容查询端点**

在 `/file_parse` 路由之后新增：
```python
@app.get("/tasks/{task_id}")
async def compat_task_status(request: Request, task_id: str):
    """网关风格任务状态查询（不含 results 体）。"""
    env = await _resolve_envelope(task_id, str(request.base_url), include_results=False)
    if env is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return env


@app.get("/tasks/{task_id}/result")
async def compat_task_result(request: Request, task_id: str):
    """网关风格任务结果查询（含 results 体）。"""
    env = await _resolve_envelope(task_id, str(request.base_url), include_results=True)
    if env is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return env
```

- [ ] **Step 5: 实现 — `/file_parse` 返回信封**

把 `mineru_compatible_file_parse` 的返回段（`if is_async:` 起至函数结尾）改为：
```python
    base = str(request.base_url)

    if is_async:
        # 异步：立即返回 pending 信封，下游用 status_url/result_url 轮询
        return build_envelope(task, base, include_results=False)

    # 同步：等待结果并归一化为信封
    result_task = await scheduler.wait_for_task(task.id)
    if result_task is None:
        raise HTTPException(status_code=500, detail="Task execution failed")
    include = result_task.status == TaskStatus.COMPLETED
    return build_envelope(result_task, base, include_results=include)
```

> 队列满时现有返回 `{"error": "Queue is full", "status": "error"}` 保持不变。

- [ ] **Step 6: 运行确认通过**

Run: `uv run pytest tests/test_compat_query_api.py -v`
Expected: PASS（3 条）

- [ ] **Step 7: 回归既有 API 测试**

Run: `uv run pytest tests/test_tasks_api.py tests/test_frontend_contract.py -v`
Expected: PASS（如 `test_frontend_contract` 对 `/file_parse` 响应结构有强断言且因信封变化而失败，更新该断言以匹配信封：顶层新增 `task_id/status/.../results`，`results` 仍在顶层）

- [ ] **Step 8: 提交**

```bash
git add app/main.py tests/test_compat_query_api.py
git commit -m "feat(api): wrap /file_parse in envelope and add gateway-style query endpoints"
```

---

## Task 11: `/api/tasks` 提交返回信封

**Files:**
- Modify: `app/api/tasks.py`（`create_task`）
- Test: `tests/test_tasks_api_envelope.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_tasks_api_envelope.py
import httpx
import pytest
from httpx import ASGITransport
from app import main
from app.main import app


def _client():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_async_submit_returns_pending_envelope(monkeypatch):
    async def noop_save(**kwargs):
        return None
    monkeypatch.setattr(main.database, "save_task", noop_save)
    # 无实例 → 任务停留 pending；异步立即返回
    async with _client() as c:
        r = await c.post("/api/tasks", json={"async": True, "payload": {"file_name": "a.pdf"}})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "pending"
    assert "task_id" in body
    assert body["status_url"].endswith(f"/tasks/{body['task_id']}")
    assert body["results"] == {}
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_tasks_api_envelope.py -v`
Expected: FAIL（返回的是旧 `TaskResponse`，无 `status_url`/`results`）

- [ ] **Step 3: 实现 — `create_task`**

顶部 import 增加：
```python
from ..utils.envelope import build_envelope
```
把 `@router.post("", response_model=TaskResponse)` 的 `response_model=TaskResponse` 去掉（返回 dict）。将函数末尾 `if task_create.async_mode:` 起的返回段改为：
```python
    base = str(request.base_url)

    if task_create.async_mode:
        return build_envelope(task, base, include_results=False)

    completed_task = await sched.wait_for_task(task.id)
    if completed_task is None:
        raise HTTPException(status_code=500, detail="Task execution failed")
    include = completed_task.status == TaskStatus.COMPLETED
    return build_envelope(completed_task, base, include_results=include)
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_tasks_api_envelope.py -v`
Expected: PASS

- [ ] **Step 5: 回归**

Run: `uv run pytest tests/test_tasks_api.py -v`
Expected: PASS（若旧断言依赖 `TaskResponse` 结构，更新为信封字段）

- [ ] **Step 6: 提交**

```bash
git add app/api/tasks.py tests/test_tasks_api_envelope.py
git commit -m "feat(api): return unified envelope from /api/tasks submit"
```

---

## Task 12: 实例 API 透传新字段 + 启动还原

**Files:**
- Modify: `app/api/instances.py`
- Modify: `app/main.py`（`load_persisted_data`）
- Test: `tests/test_instance_api_protocol.py` (Create)

- [ ] **Step 1: 写失败测试**

```python
# tests/test_instance_api_protocol.py
import httpx
import pytest
from httpx import ASGITransport
from app.services import database


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "i.db"))
    from app.main import app
    import app.main as main
    main.instance_pool._instances.clear()
    return app


async def test_create_async_gateway_instance_roundtrip(api):
    transport = ASGITransport(app=api)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        await database.init_database()
        r = await c.post("/api/instances", json={
            "name": "gw", "url": "http://gw", "protocol": "async_gateway",
            "api_key": "sk-9", "model": "Mineru-3.4.5-SS", "poll_interval": 5})
        assert r.status_code == 200
        body = r.json()
        assert body["protocol"] == "async_gateway"
        assert body["api_key"] == "sk-9"      # 按需明文回传
        assert body["model"] == "Mineru-3.4.5-SS"
        assert body["poll_interval"] == 5

        iid = body["id"]
        r2 = await c.patch(f"/api/instances/{iid}", json={"poll_interval": 8})
        assert r2.json()["poll_interval"] == 8
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_instance_api_protocol.py -v`
Expected: FAIL（响应无新字段 / 未透传）

- [ ] **Step 3: 实现 — `app/api/instances.py` 增加 DRY 响应辅助**

在 `router = APIRouter(...)` 之后新增：
```python
def _to_response(inst) -> InstanceResponse:
    return InstanceResponse(
        id=inst.id, name=inst.name, url=inst.url, status=inst.status,
        current_task_id=inst.current_task_id, total_tasks=inst.total_tasks,
        failed_tasks=inst.failed_tasks, last_heartbeat=inst.last_heartbeat,
        enabled=inst.enabled, backend=str(inst.backend),
        protocol=inst.protocol, api_key=inst.api_key, model=inst.model,
        poll_interval=inst.poll_interval,
    )
```
把 `list_instances` / `add_instance` / `update_instance` 里手工构造 `InstanceResponse(...)` 的地方全部替换为 `_to_response(inst)`（对应变量名：`inst` / `instance` / `updated`）。

- [ ] **Step 4: 实现 — `add_instance` 透传并入库**

```python
    instance = pool.add_instance(
        url=instance_create.url, name=instance_create.name,
        backend=instance_create.backend, protocol=instance_create.protocol,
        api_key=instance_create.api_key, model=instance_create.model,
        poll_interval=instance_create.poll_interval,
    )
    await database.save_instance(
        instance_id=instance.id, name=instance.name, url=instance.url,
        enabled=instance.enabled, total_tasks=instance.total_tasks,
        failed_tasks=instance.failed_tasks, backend=str(instance.backend),
        protocol=instance.protocol, api_key=instance.api_key,
        model=instance.model, poll_interval=instance.poll_interval,
    )
    return _to_response(instance)
```

- [ ] **Step 5: 实现 — `update_instance` 透传并入库**

```python
    updated = pool.update_instance(
        instance_id, name=instance_update.name, url=instance_update.url,
        backend=instance_update.backend, protocol=instance_update.protocol,
        api_key=instance_update.api_key, model=instance_update.model,
        poll_interval=instance_update.poll_interval,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Instance not found")
    await database.update_instance_config(
        instance_id, name=instance_update.name, url=instance_update.url,
        backend=instance_update.backend, protocol=instance_update.protocol,
        api_key=instance_update.api_key, model=instance_update.model,
        poll_interval=instance_update.poll_interval,
    )
    return _to_response(updated)
```

- [ ] **Step 6: 实现 — `app/main.py` 启动还原**

`load_persisted_data` 中 `instance_pool.add_instance(...)` 调用改为带新字段：
```python
        instance = instance_pool.add_instance(
            inst_data["url"], inst_data["name"],
            backend=inst_data.get("backend", "pipeline"),
            protocol=inst_data.get("protocol", "file_parse"),
            api_key=inst_data.get("api_key"),
            model=inst_data.get("model"),
            poll_interval=inst_data.get("poll_interval", 3),
        )
```

- [ ] **Step 7: 运行确认通过**

Run: `uv run pytest tests/test_instance_api_protocol.py tests/test_instance_backends.py -v`
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add app/api/instances.py app/main.py tests/test_instance_api_protocol.py
git commit -m "feat(api): expose and persist instance protocol fields"
```

---

## Task 13: 前端实例表单支持协议字段

**Files:**
- Modify: `ui/src/api/index.js`
- Modify: `ui/src/stores/index.js`
- Modify: `ui/src/components/InstancePanel.vue`
- Modify: `ui/src/i18n/zh.js`、`ui/src/i18n/en.js`
- Test: `ui/tests/instance-protocol.test.js` (Create)

> 兼容策略：`addInstance` 保持前三个位置参数 `(name, url, backend)` 不变，新增第 4 个 `extra` 对象参数，避免破坏既有测试。

- [ ] **Step 1: 写失败测试**

```javascript
// ui/tests/instance-protocol.test.js
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { reactive, ref } from 'vue'

function form() {
  const source = readFileSync(new URL('../src/components/InstancePanel.vue', import.meta.url), 'utf8')
  const script = source.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, '')
  const calls = []
  const store = {
    addInstance: async (...args) => { calls.push(args); return true },
    updateInstance: async (...args) => { calls.push(args); return true }
  }
  const context = vm.createContext({
    reactive, ref, useMainStore: () => store,
    storeToRefs: () => ({ instances: ref([]) }), useI18n: () => ({ t: k => k }),
    ElMessage: { warning() {}, success() {}, error() {} }
  })
  return { ...vm.runInContext(`${script}\n;({ newInstance, editInstance, openEditDialog, addInstance, saveEditInstance })`, context), calls }
}

test('async_gateway submit carries protocol fields in extra arg', async () => {
  const f = form()
  Object.assign(f.newInstance, {
    name: 'gw', url: 'http://gw', backend: 'pipeline',
    protocol: 'async_gateway', apiKey: 'sk-1', model: 'Mineru-3.4.5-SS', pollInterval: 5
  })
  await f.addInstance()
  const extra = f.calls[0][3]
  assert.equal(extra.protocol, 'async_gateway')
  assert.equal(extra.api_key, 'sk-1')
  assert.equal(extra.model, 'Mineru-3.4.5-SS')
  assert.equal(extra.poll_interval, 5)
})

test('file_parse submit sends file_parse protocol', async () => {
  const f = form()
  Object.assign(f.newInstance, { name: 'n', url: 'http://x', backend: 'pipeline' })
  await f.addInstance()
  assert.equal(f.calls[0][3].protocol, 'file_parse')
})
```

- [ ] **Step 2: 运行确认失败**

Run（在 `ui/` 下）：`npm test`
Expected: FAIL（`newInstance.protocol` 等不存在 / `calls[0][3]` undefined）

- [ ] **Step 3: 实现 — `ui/src/api/index.js`**

```javascript
  add: (name, url, backend = 'pipeline', extra = {}) =>
    api.post('/instances', { name, url, backend, ...extra }),
```

- [ ] **Step 4: 实现 — `ui/src/stores/index.js`**

```javascript
  async function addInstance(name, url, backend = 'pipeline', extra = {}) {
    try {
      await instancesApi.add(name, url, backend, extra)
```
（函数体其余不变；仅签名加 `extra` 并传入 `instancesApi.add`。`updateInstance(instanceId, data)` 已是对象，无需改。）

- [ ] **Step 5: 实现 — `InstancePanel.vue` 脚本**

`newInstance` / `editInstance` 的 reactive 定义补字段：
```javascript
const newInstance = reactive({ name: '', url: '', backend: 'pipeline', customBackend: '',
  protocol: 'file_parse', apiKey: '', model: '', pollInterval: 3 })
const editInstance = reactive({ id: '', name: '', url: '', backend: 'pipeline', customBackend: '',
  hasRunningTask: false, protocol: 'file_parse', apiKey: '', model: '', pollInterval: 3 })
```

新增一个辅助，组装 extra：
```javascript
function protocolExtra(form) {
  const extra = { protocol: form.protocol }
  if (form.protocol === 'async_gateway') {
    extra.api_key = form.apiKey.trim()
    extra.model = form.model.trim()
    extra.poll_interval = Number(form.pollInterval) || 3
  }
  return extra
}
```

`addInstance()` 中把成功提交那行改为：
```javascript
  const success = await store.addInstance(newInstance.name, newInstance.url, backend, protocolExtra(newInstance))
```
并在成功后的重置块追加：
```javascript
    newInstance.protocol = 'file_parse'
    newInstance.apiKey = ''
    newInstance.model = ''
    newInstance.pollInterval = 3
```

`openEditDialog(instance)` 末尾（`showEditDialog.value = true` 之前）追加：
```javascript
  editInstance.protocol = instance.protocol || 'file_parse'
  editInstance.apiKey = instance.api_key || ''
  editInstance.model = instance.model || ''
  editInstance.pollInterval = instance.poll_interval || 3
```

`saveEditInstance()` 中 `const data = { name: editInstance.name, backend }` 之后追加：
```javascript
  Object.assign(data, protocolExtra(editInstance))
```

- [ ] **Step 6: 实现 — `InstancePanel.vue` 模板**

在**新增对话框**的 backend selector 块（`custom-backend-input` 输入框）之后插入协议配置区：
```html
                <label class="form-label">{{ t('instances.protocol') }}</label>
                <select v-model="newInstance.protocol" class="clay-input">
                  <option value="file_parse">{{ t('instances.protocolFileParse') }}</option>
                  <option value="async_gateway">{{ t('instances.protocolAsyncGateway') }}</option>
                </select>
                <template v-if="newInstance.protocol === 'async_gateway'">
                  <label class="form-label">{{ t('instances.apiKey') }}</label>
                  <input v-model="newInstance.apiKey" type="password" class="clay-input"
                         :placeholder="t('instances.apiKeyPlaceholder')" />
                  <label class="form-label">{{ t('instances.model') }}</label>
                  <input v-model="newInstance.model" class="clay-input"
                         :placeholder="t('instances.modelPlaceholder')" />
                  <label class="form-label">{{ t('instances.pollInterval') }}</label>
                  <input v-model.number="newInstance.pollInterval" type="number" min="1" max="60"
                         class="clay-input" />
                </template>
```
在**编辑对话框**对应位置插入同样的块，但把 `newInstance` 换成 `editInstance`。

- [ ] **Step 7: 实现 — i18n（`zh.js` 的 `instances` 对象内追加）**

```javascript
    protocol: '调用协议',
    protocolFileParse: '同步 /file_parse',
    protocolAsyncGateway: '异步网关（提交→轮询）',
    apiKey: 'API 密钥',
    apiKeyPlaceholder: 'Bearer Token，如 sk-xxxx',
    model: '网关模型名',
    modelPlaceholder: '如 Mineru-3.4.5-SS',
    pollInterval: '轮询间隔（秒）',
```

`en.js` 的 `instances` 对象内追加：
```javascript
    protocol: 'Protocol',
    protocolFileParse: 'Sync /file_parse',
    protocolAsyncGateway: 'Async gateway (submit→poll)',
    apiKey: 'API Key',
    apiKeyPlaceholder: 'Bearer token, e.g. sk-xxxx',
    model: 'Gateway model',
    modelPlaceholder: 'e.g. Mineru-3.4.5-SS',
    pollInterval: 'Poll interval (s)',
```

- [ ] **Step 8: 运行确认通过**

Run（在 `ui/` 下）：`npm test`
Expected: PASS（新测试 + 既有 `instance-backend.test.js` 全绿）

- [ ] **Step 9: 构建前端**

Run（在 `ui/` 下）：`npm run build`
Expected: 构建成功，无报错

- [ ] **Step 10: 提交**

```bash
git add ui/src/api/index.js ui/src/stores/index.js ui/src/components/InstancePanel.vue ui/src/i18n/zh.js ui/src/i18n/en.js ui/tests/instance-protocol.test.js ui/dist
git commit -m "feat(ui): add protocol/api_key/model/poll_interval to instance form"
```

---

## Task 14: 清理、文档与全量验证

**Files:**
- Delete (条件): `app/services/mineru_client.py`
- Modify: `README.md`

- [ ] **Step 1: 确认 `MinerUClient` 无引用**

Run: `uv run python -c "import subprocess,sys; sys.exit(0)"` 之前先搜索：
Run: `grep -rn "mineru_client\|MinerUClient" app/ tests/`
Expected: 仅 `app/services/mineru_client.py` 自身（无其它引用）。若还有引用，先改为 `FileParseProtocol` 再继续。

- [ ] **Step 2: 删除无用文件（仅当上一步确认无引用）**

```bash
git rm app/services/mineru_client.py
```

- [ ] **Step 3: README 增补异步网关说明**

在 `README.md` 的「实例接口」或「配置项说明」附近追加一节：
```markdown
### 上游调用协议（实例级）

实例新增 `protocol` 字段：
- `file_parse`（默认）：同步调用上游 `/file_parse`。
- `async_gateway`：异步网关（提交→轮询→取结果），适配第三方网关（如 token.ai-hf.cn）。
  需同时配置 `api_key`（Bearer Token）、`model`（如 `Mineru-3.4.5-SS`）、`poll_interval`（轮询间隔秒，默认 3）。

下游调用方式不变：
- 同步请求（`async=false`）阻塞返回统一信封（含 `results`）。
- 异步请求（`async=true`）立即返回 `task_id` 与 `status_url`/`result_url`，
  通过 `GET /tasks/{task_id}` 查状态、`GET /tasks/{task_id}/result` 取结果。

注意：`async_gateway` 下整个「排队+解析」受 `task_timeout` 约束，通常需调大该配置。
```

- [ ] **Step 4: 后端全量测试**

Run: `uv run pytest -v`
Expected: 全部 PASS

- [ ] **Step 5: 前端全量测试 + 构建**

Run（在 `ui/` 下）：`npm test && npm run build`
Expected: 全部 PASS，构建成功

- [ ] **Step 6: 冒烟（人工，可选）**

启动服务 `uv run python app.py`，经 `/api/instances` 添加一个 `async_gateway` 实例（填真实 `url`/`api_key`/`model`），用 `curl` 同步打 `/file_parse` 上传一个小 PDF，确认：
- 同步：阻塞后返回信封，`results.<文件名>.md_content` 有内容。
- 异步（`-F "async=true"`）：返回 `task_id` + `status_url`，轮询 `GET /tasks/{task_id}` 直到 `completed`，再 `GET /tasks/{task_id}/result` 拿到 `results`。

- [ ] **Step 7: 提交**

```bash
git add -A
git commit -m "chore: remove unused MinerUClient and document async gateway protocol"
```

---

## 自检对照（spec 覆盖）

- §3 实例模型/配置 → Task 1、2、3、12、13
- §4 协议抽象/注册表/两实现 → Task 4、5
- §5 载荷映射 → Task 5（`build_gateway_form`）
- §6 统一信封（含子字段保持字符串、状态映射、URL 拼接）→ Task 7、10、11
- §7 scheduler 协议分发 → Task 6
- §8 异步 id 与兼容查询端点 → Task 8（结果入库）、9、10
- §9 健康检查分支 → Task 3
- §10 UI → Task 13
- §11 测试 → 各 Task 内置 + Task 14 全量

