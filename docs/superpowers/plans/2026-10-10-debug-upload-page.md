# 文件调试页 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在前端新增一个「文件调试」整页视图，支持直接上传 PDF、异步提交解析、轮询状态，并详细渲染结果（Markdown / 图片 / PDF+bbox / 原始 JSON）与下载原始输出。

**Architecture:** 后端新增 `/api/debug` 路由，复用现有队列+调度器提交任务，并用一个有界内存缓存（debug_store）在任务完成后保留完整 result（现有流程不持久化 result）。前端用 Pinia `currentView` 状态在监控面板与调试页之间切换（不引入 vue-router），上传后持有原始 File 用于 pdf.js 叠框，轮询 `/api/debug/tasks/{id}` 取状态与结果。

**Tech Stack:** FastAPI / pytest（后端）；Vue 3 + Pinia + Vite，新增 markdown-it、katex、@vscode/markdown-it-katex、pdfjs-dist；前端纯函数用 `node --test`。

**Spec:** `docs/superpowers/specs/2026-10-10-debug-upload-and-render-design.md`

---

## 文件结构

**后端（新增）**
- `app/services/debug_store.py` — 有界内存结果缓存（put/get/evict/TTL）。
- `app/api/debug.py` — `/api/debug` 路由（POST 提交、GET 轮询）。
- `app/api/__init__.py` — 导出 `debug_router`。
- `app/main.py` — 注册 `debug_router`。
- `tests/test_debug_api.py` — 后端测试。

**前端（新增/修改）**
- `ui/src/utils/debug.js` — 纯函数（结果提取、图片 src 改写、bbox 收集/缩放、payload 构造、文件校验）。
- `ui/tests/debug.test.js` — 纯函数测试。
- `ui/src/api/index.js` — 新增 `debugApi`。
- `ui/src/stores/index.js` — 新增 `currentView` + `setView`。
- `ui/src/App.vue` — 按 `currentView` 切换视图。
- `ui/src/views/DebugView.vue` — 调试页布局 + 轮询逻辑。
- `ui/src/components/debug/UploadPanel.vue` — 上传 + 参数 + 状态。
- `ui/src/components/debug/MarkdownPreview.vue`
- `ui/src/components/debug/ImageGallery.vue`
- `ui/src/components/debug/BboxViewer.vue`
- `ui/src/components/debug/JsonViewer.vue`
- `ui/src/i18n/zh.js`、`ui/src/i18n/en.js` — 补 `debug.*`。
- `ui/src/views/Dashboard.vue` — 顶栏加「文件调试」切换按钮。

---

## Task 1: 结果缓存 debug_store

**Files:**
- Create: `app/services/debug_store.py`
- Test: `tests/test_debug_store.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_debug_store.py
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
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_debug_store.py -v`
Expected: FAIL（`ModuleNotFoundError: app.services.debug_store`）

- [ ] **Step 3: 实现**

```python
# app/services/debug_store.py
"""In-memory bounded cache for debug task results.

Debug results are large (may embed base64 images) and are NOT persisted to the
database by the normal task flow, so they are kept here briefly for polling.
"""
import time
from typing import Any

MAX_ENTRIES = 10
TTL_SECONDS = 1800  # 30 minutes

_store: dict[str, dict[str, Any]] = {}


def _now() -> float:
    return time.monotonic()


def _evict() -> None:
    now = _now()
    for key in [k for k, v in _store.items() if now - v["created_at"] > TTL_SECONDS]:
        _store.pop(key, None)
    while len(_store) > MAX_ENTRIES:
        oldest = min(_store, key=lambda k: _store[k]["created_at"])
        _store.pop(oldest, None)


def put(task_id: str, status: str, result: dict | None = None, error: str | None = None) -> None:
    _store[task_id] = {"status": status, "result": result, "error": error, "created_at": _now()}
    _evict()


def get(task_id: str) -> dict[str, Any] | None:
    entry = _store.get(task_id)
    if entry is None:
        return None
    if _now() - entry["created_at"] > TTL_SECONDS:
        _store.pop(task_id, None)
        return None
    return entry


def clear() -> None:
    _store.clear()
```

- [ ] **Step 4: 运行并确认通过**

Run: `uv run pytest tests/test_debug_store.py -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 提交**

```bash
git add app/services/debug_store.py tests/test_debug_store.py
git commit -m "feat: add bounded in-memory debug result store"
```

---

## Task 2: 调试 API 端点

**Files:**
- Create: `app/api/debug.py`
- Modify: `app/api/__init__.py`、`app/main.py:152-155`（router 注册区）
- Test: `tests/test_debug_api.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_debug_api.py
import asyncio
import httpx
import pytest
from httpx import ASGITransport

from app.main import app
from app.api import tasks as tasks_api
from app.models.task import Task, TaskStatus
from app.services import debug_store


class FakeQueue:
    def __init__(self, size=0):
        self._size = size
    def size(self):
        return self._size
    def enqueue(self, task):
        return 1
    def get(self, task_id):
        return None
    def get_position(self, task_id):
        return None


class FakeScheduler:
    def __init__(self, result=None, status=TaskStatus.COMPLETED, error=None):
        self._result, self._status, self._error = result, status, error
    def pre_register_task_future(self, task_id):
        pass
    async def wait_for_task(self, task_id):
        t = Task(payload={"file_name": "a.pdf"})
        t.status, t.result, t.error = self._status, self._result, self._error
        return t
    def get_running_task(self, task_id):
        return None


def _override(sched, queue):
    app.dependency_overrides[tasks_api.get_scheduler] = lambda: sched
    app.dependency_overrides[tasks_api.get_queue_manager] = lambda: queue


async def _ac():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
```

```python
@pytest.mark.asyncio
async def test_submit_and_poll_returns_result(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    debug_store.clear()
    _override(FakeScheduler(result={"results": {"a": {"md_content": "# Hi"}}}), FakeQueue())
    try:
        async with await _ac() as ac:
            files = {"file": ("a.pdf", b"%PDF-1.4 fake", "application/pdf")}
            r = await ac.post("/api/debug/tasks", files=files, data={"priority": "5"})
            assert r.status_code == 200
            task_id = r.json()["task_id"]
            data = {}
            for _ in range(20):
                await asyncio.sleep(0)
                data = (await ac.get(f"/api/debug/tasks/{task_id}")).json()
                if data["status"] == "completed":
                    break
            assert data["status"] == "completed"
            assert data["result"]["results"]["a"]["md_content"] == "# Hi"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_queue_full_returns_429(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue(size=1000))
    try:
        async with await _ac() as ac:
            r = await ac.post("/api/debug/tasks", files={"file": ("a.pdf", b"x", "application/pdf")})
            assert r.status_code == 429
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_file_too_large_returns_413(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    monkeypatch.setattr("app.api.debug.MAX_UPLOAD_BYTES", 4)
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue())
    try:
        async with await _ac() as ac:
            r = await ac.post("/api/debug/tasks", files={"file": ("a.pdf", b"12345", "application/pdf")})
            assert r.status_code == 413
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_unknown_task_returns_404():
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue())
    try:
        async with await _ac() as ac:
            r = await ac.get("/api/debug/tasks/nope")
            assert r.status_code == 404
    finally:
        app.dependency_overrides.clear()
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_debug_api.py -v`
Expected: FAIL（404，路由尚不存在）

- [ ] **Step 3: 实现 `app/api/debug.py`**

```python
# app/api/debug.py
import asyncio
import base64
import logging
from typing import Annotated

from fastapi import APIRouter, HTTPException, Depends, Request, UploadFile, File, Form

from ..models.task import Task, TaskStatus
from ..services.queue_manager import QueueManager
from ..services.scheduler import Scheduler
from ..services import database, debug_store
from ..models.config import CenterConfig
from ..utils.time import to_utc_iso
from ..utils.request_source import get_client_ip
from .tasks import get_queue_manager, get_scheduler, get_config

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/debug", tags=["debug"])

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_TERMINAL = ("completed", "failed", "timeout", "cancelled")


@router.post("/tasks")
async def create_debug_task(
    request: Request,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    cfg: Annotated[CenterConfig, Depends(get_config)],
    file: UploadFile = File(...),
    backend: str = Form("auto"),
    lang_list: str = Form("ch"),
    parse_method: str = Form("auto"),
    formula_enable: str = Form("true"),
    table_enable: str = Form("true"),
    priority: int = Form(5),
    start_page_id: str = Form("0"),
    end_page_id: str = Form("99999"),
):
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large")
    if queue.size() >= cfg.max_queue_size:
        raise HTTPException(status_code=429, detail="Queue is full")

    encoded = await asyncio.to_thread(base64.b64encode, content)
    payload = {
        "file_name": file.filename,
        "file_base64": encoded.decode("utf-8"),
        "backend": backend,
        "lang_list": lang_list,
        "parse_method": parse_method,
        "formula_enable": formula_enable,
        "table_enable": table_enable,
        "start_page_id": start_page_id,
        "end_page_id": end_page_id,
        "return_md": "true",
        "return_middle_json": "true",
        "return_content_list": "true",
        "return_images": "true",
        "return_model_output": "false",
    }

    task = Task(
        payload=payload,
        priority=priority if cfg.enable_priority else 5,
        request_url=get_client_ip(request),
    )

    try:
        await database.save_task(
            task_id=task.id, status=task.status.value, priority=task.priority,
            payload=payload, file_name=file.filename,
            created_at=to_utc_iso(task.created_at), request_url=task.request_url,
        )
    except Exception as e:
        logger.error(f"Failed to save debug task: {e}")

    debug_store.put(task.id, TaskStatus.PENDING.value)
    sched.pre_register_task_future(task.id)
    asyncio.create_task(_capture_result(sched, task.id))
    position = queue.enqueue(task)

    return {"task_id": task.id, "status": TaskStatus.PENDING.value, "position": position}
```

```python
async def _capture_result(sched: Scheduler, task_id: str) -> None:
    try:
        task = await sched.wait_for_task(task_id)
        if task is None:
            debug_store.put(task_id, "failed", error="Task not found")
            return
        status = task.status.value if hasattr(task.status, "value") else str(task.status)
        if status == TaskStatus.COMPLETED.value:
            debug_store.put(task_id, status, result=task.result)
        else:
            debug_store.put(task_id, status, error=task.error)
    except Exception as e:
        logger.error(f"Debug capture failed for {task_id}: {e}")
        debug_store.put(task_id, "failed", error=str(e))


@router.get("/tasks/{task_id}")
async def get_debug_task(
    task_id: str,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    entry = debug_store.get(task_id)
    if entry and entry["status"] in _TERMINAL:
        return {"task_id": task_id, "status": entry["status"], "position": None,
                "result": entry["result"], "error": entry["error"]}

    if sched.get_running_task(task_id):
        return {"task_id": task_id, "status": "running", "position": None,
                "result": None, "error": None}

    if queue.get(task_id):
        return {"task_id": task_id, "status": "pending",
                "position": queue.get_position(task_id), "result": None, "error": None}

    if entry:
        return {"task_id": task_id, "status": entry["status"], "position": None,
                "result": entry["result"], "error": entry["error"]}

    raise HTTPException(status_code=404, detail="Debug task not found")
```

- [ ] **Step 4: 注册 router**

`app/api/__init__.py` 改为：

```python
from .tasks import router as tasks_router
from .instances import router as instances_router
from .config import router as config_router
from .stats import router as stats_router
from .debug import router as debug_router

__all__ = ["tasks_router", "instances_router", "config_router", "stats_router", "debug_router"]
```

`app/main.py`：第 20 行 import 改为 `from .api import tasks_router, instances_router, config_router, stats_router, debug_router`，并在 `app.include_router(stats_router)` 之后新增一行：

```python
app.include_router(debug_router)
```

- [ ] **Step 5: 运行并确认通过**

Run: `uv run pytest tests/test_debug_api.py -v`
Expected: PASS（4 passed）

- [ ] **Step 6: 提交**

```bash
git add app/api/debug.py app/api/__init__.py app/main.py tests/test_debug_api.py
git commit -m "feat: add /api/debug upload-and-poll endpoints"
```

---

## Task 3: 前端依赖 + 纯函数工具 `utils/debug.js`

**Files:**
- Modify: `ui/package.json`（通过 npm install）
- Create: `ui/src/utils/debug.js`
- Test: `ui/tests/debug.test.js`

- [ ] **Step 1: 安装依赖**

Run: `cd ui && npm install markdown-it katex pdfjs-dist`
Expected: `package.json` 的 dependencies 新增 `markdown-it`、`katex`、`pdfjs-dist`（caret 版本，与现有风格一致）。

- [ ] **Step 2: 写失败测试**

```javascript
// ui/tests/debug.test.js
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  extractResult, imageToDataUri, rewriteMarkdownImages,
  collectBlocks, scaleBbox, buildDebugForm, validateFile,
} from '../src/utils/debug.js'

test('extractResult unwraps results map', () => {
  const r = extractResult({ results: { 'doc': { md_content: '# a' } } })
  assert.equal(r.md_content, '# a')
})

test('extractResult accepts flat object', () => {
  assert.equal(extractResult({ md_content: 'x' }).md_content, 'x')
  assert.equal(extractResult({}), null)
})

test('imageToDataUri prefixes raw base64 only', () => {
  assert.equal(imageToDataUri('data:image/png;base64,AAA'), 'data:image/png;base64,AAA')
  assert.equal(imageToDataUri('AAA'), 'data:image/jpeg;base64,AAA')
})

test('rewriteMarkdownImages swaps path for data uri', () => {
  const md = '![x](images/a.jpg)'
  const out = rewriteMarkdownImages(md, { 'images/a.jpg': 'data:image/jpeg;base64,Z' })
  assert.equal(out, '![x](data:image/jpeg;base64,Z)')
})

test('rewriteMarkdownImages matches by basename and keeps unknown', () => {
  assert.equal(rewriteMarkdownImages('![](a.jpg)', { 'a.jpg': 'Z' }), '![](data:image/jpeg;base64,Z)')
  assert.equal(rewriteMarkdownImages('![](x.jpg)', { 'a.jpg': 'Z' }), '![](x.jpg)')
})

test('collectBlocks flattens pages', () => {
  const mid = { pdf_info: [{ page_idx: 0, page_size: [600, 800], para_blocks: [
    { type: 'title', bbox: [1, 2, 3, 4] }, { type: 'text', bbox: [5, 6, 7, 8] }] }] }
  const blocks = collectBlocks(mid)
  assert.equal(blocks.length, 2)
  assert.deepEqual(blocks[0], { page_idx: 0, bbox: [1, 2, 3, 4], type: 'title', page_size: [600, 800] })
})

test('scaleBbox maps page coords to canvas', () => {
  const r = scaleBbox([0, 0, 300, 400], [600, 800], 1200, 1600)
  assert.deepEqual(r, { left: 0, top: 0, width: 600, height: 800 })
})

test('buildDebugForm merges defaults', () => {
  const fd = buildDebugForm(new Blob(['%PDF']), { backend: 'pipeline', priority: 8 })
  assert.equal(fd.get('backend'), 'pipeline')
  assert.equal(fd.get('priority'), '8')
  assert.equal(fd.get('lang_list'), 'ch')
})

test('validateFile checks type and size', () => {
  assert.equal(validateFile({ name: 'a.pdf', size: 10 }).ok, true)
  assert.equal(validateFile({ name: 'a.txt', size: 10 }).reason, 'type')
  assert.equal(validateFile({ name: 'a.pdf', size: 1 }, { maxBytes: 0 }).reason, 'size')
})
```

- [ ] **Step 3: 运行并确认失败**

Run: `cd ui && node --test tests/debug.test.js`
Expected: FAIL（无法解析 `../src/utils/debug.js`）

- [ ] **Step 4: 实现 `ui/src/utils/debug.js`**

```javascript
// ui/src/utils/debug.js

export const MAX_UPLOAD_BYTES = 50 * 1024 * 1024

// MinerU /file_parse returns { results: { "<stem>": {...} } }, or a flat object.
export function extractResult(raw) {
  if (!raw || typeof raw !== 'object') return null
  if (raw.results && typeof raw.results === 'object') {
    const keys = Object.keys(raw.results)
    if (keys.length) return raw.results[keys[0]]
  }
  if ('md_content' in raw || 'middle_json' in raw || 'content_list' in raw) return raw
  return null
}

export function imageToDataUri(value) {
  if (!value || typeof value !== 'string') return value
  return value.startsWith('data:') ? value : `data:image/jpeg;base64,${value}`
}

export function rewriteMarkdownImages(md, images) {
  if (!md) return md || ''
  if (!images) return md
  return md.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (whole, alt, path) => {
    const basename = path.split('/').pop()
    const found = images[path] ?? images[basename]
    return found ? `![${alt}](${imageToDataUri(found)})` : whole
  })
}

export function collectBlocks(middleJson) {
  const out = []
  const pages = middleJson && Array.isArray(middleJson.pdf_info) ? middleJson.pdf_info : []
  pages.forEach((page, idx) => {
    const pageIdx = typeof page.page_idx === 'number' ? page.page_idx : idx
    const pageSize = Array.isArray(page.page_size) ? page.page_size : null
    const blocks = page.para_blocks || page.preproc_blocks || []
    blocks.forEach((b) => {
      if (Array.isArray(b.bbox) && b.bbox.length === 4) {
        out.push({ page_idx: pageIdx, bbox: b.bbox, type: b.type || 'text', page_size: pageSize })
      }
    })
  })
  return out
}

export function scaleBbox(bbox, pageSize, canvasWidth, canvasHeight) {
  const [x0, y0, x1, y1] = bbox
  const [pw, ph] = pageSize
  const sx = canvasWidth / pw
  const sy = canvasHeight / ph
  return { left: x0 * sx, top: y0 * sy, width: (x1 - x0) * sx, height: (y1 - y0) * sy }
}

export function buildDebugForm(file, options = {}) {
  const fd = new FormData()
  fd.append('file', file)
  const merged = {
    backend: 'auto', lang_list: 'ch', parse_method: 'auto',
    formula_enable: 'true', table_enable: 'true', priority: '5',
    start_page_id: '0', end_page_id: '99999', ...options,
  }
  Object.entries(merged).forEach(([k, v]) => fd.append(k, String(v)))
  return fd
}

export function validateFile(file, { maxBytes = MAX_UPLOAD_BYTES } = {}) {
  if (!file) return { ok: false, reason: 'empty' }
  if (!(file.name || '').toLowerCase().endsWith('.pdf')) return { ok: false, reason: 'type' }
  if (file.size > maxBytes) return { ok: false, reason: 'size' }
  return { ok: true }
}
```

- [ ] **Step 5: 运行并确认通过**

Run: `cd ui && node --test tests/debug.test.js`
Expected: PASS（9 tests）

- [ ] **Step 6: 提交**

```bash
git add ui/package.json ui/package-lock.json ui/src/utils/debug.js ui/tests/debug.test.js
git commit -m "feat: add debug frontend utils and deps"
```

---

## Task 4: `debugApi` 与 store 视图切换

**Files:**
- Modify: `ui/src/api/index.js`、`ui/src/stores/index.js`

- [ ] **Step 1: 在 `ui/src/api/index.js` 的 `export default api` 之前新增**

```javascript
// Debug API (dedicated long-timeout instance for upload)
const debugHttp = axios.create({ baseURL: '/api/debug', timeout: 600000 })

export const debugApi = {
  create: (formData, onUploadProgress) =>
    debugHttp.post('/tasks', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress,
    }),
  get: (taskId) => debugHttp.get(`/tasks/${taskId}`),
}
```

- [ ] **Step 2: 在 `ui/src/stores/index.js` 中新增视图状态**

在 `const dataFresh = ref(false)` 附近新增：

```javascript
  const currentView = ref('dashboard')  // 'dashboard' | 'debug'
  function setView(view) { currentView.value = view }
```

并在 store `return { ... }` 中加入 `currentView,` 与 `setView,`（放在 `taskListDialog,` 之后与方法区即可）。

- [ ] **Step 3: 提交**

```bash
git add ui/src/api/index.js ui/src/stores/index.js
git commit -m "feat: add debugApi client and view-switch state"
```

---

## Task 5: i18n 文案

**Files:**
- Modify: `ui/src/i18n/zh.js`、`ui/src/i18n/en.js`

- [ ] **Step 1: 在 `ui/src/i18n/zh.js` 最外层对象末尾（最后一个 `}` 之前）加入 `debug` 块**

> 注意前一个键后补逗号。

```javascript
  debug: {
    nav: '文件调试',
    backToDashboard: '返回监控',
    title: '文件调试',
    subtitle: '上传文件 · 查看解析结果',
    dropHint: '点击或拖拽 PDF 到此处',
    selected: '已选择',
    clear: '清除',
    options: {
      title: '解析参数', backend: '后端', lang: '语言', parseMethod: '解析方式',
      formula: '公式解析', table: '表格解析', priority: '优先级',
      startPage: '起始页', endPage: '结束页',
    },
    submit: '开始解析',
    submitting: '上传中…',
    uploadProgress: '上传 {n}%',
    statusLabel: '状态',
    position: '排队中，前方 {n} 个任务',
    waitingInstance: '等待空闲实例…',
    running: '正在解析…',
    resend: '重新解析',
    tabs: { markdown: 'Markdown', images: '图片', bbox: 'PDF+Bbox', json: '原始 JSON' },
    download: { json: '下载 JSON', md: '下载 Markdown', image: '下载图片' },
    empty: '上传并解析后在此查看结果',
    noImages: '结果中无图片',
    noBbox: '无 bbox 数据或非 PDF',
    pageNav: '第 {cur} / {total} 页',
    errors: {
      type: '仅支持 PDF 文件', size: '文件超过 50MB 限制', queueFull: '队列已满，请稍后重试',
      tooLarge: '文件过大', failed: '解析失败', network: '请求失败',
    },
  },
```

- [ ] **Step 2: 在 `ui/src/i18n/en.js` 做对应英文翻译**

```javascript
  debug: {
    nav: 'File Debug',
    backToDashboard: 'Back to Monitor',
    title: 'File Debug',
    subtitle: 'Upload a file · inspect parse results',
    dropHint: 'Click or drag a PDF here',
    selected: 'Selected',
    clear: 'Clear',
    options: {
      title: 'Parse Options', backend: 'Backend', lang: 'Language', parseMethod: 'Parse Method',
      formula: 'Formula', table: 'Table', priority: 'Priority',
      startPage: 'Start Page', endPage: 'End Page',
    },
    submit: 'Parse',
    submitting: 'Uploading…',
    uploadProgress: 'Upload {n}%',
    statusLabel: 'Status',
    position: 'Queued, {n} task(s) ahead',
    waitingInstance: 'Waiting for an idle instance…',
    running: 'Parsing…',
    resend: 'Parse again',
    tabs: { markdown: 'Markdown', images: 'Images', bbox: 'PDF+Bbox', json: 'Raw JSON' },
    download: { json: 'Download JSON', md: 'Download Markdown', image: 'Download image' },
    empty: 'Results appear here after parsing',
    noImages: 'No images in result',
    noBbox: 'No bbox data or not a PDF',
    pageNav: 'Page {cur} / {total}',
    errors: {
      type: 'Only PDF files are supported', size: 'File exceeds the 50MB limit',
      queueFull: 'Queue is full, try again later', tooLarge: 'File too large',
      failed: 'Parse failed', network: 'Request failed',
    },
  },
```

- [ ] **Step 3: 提交**

```bash
git add ui/src/i18n/zh.js ui/src/i18n/en.js
git commit -m "feat: add debug view i18n strings"
```

---

## Task 6: 结果渲染组件（Markdown / 图片 / JSON）

**Files:**
- Create: `ui/src/utils/download.js`
- Create: `ui/src/components/debug/MarkdownPreview.vue`
- Create: `ui/src/components/debug/ImageGallery.vue`
- Create: `ui/src/components/debug/JsonNode.vue`
- Create: `ui/src/components/debug/JsonViewer.vue`

> 这些是展示组件，Task 9 的 DebugView 会 import 它们；本任务结束时不做整体 build（Task 9 统一验证）。

- [ ] **Step 1: `ui/src/utils/download.js`**

```javascript
// ui/src/utils/download.js
function trigger(href, filename) {
  const a = document.createElement('a')
  a.href = href
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export function downloadText(filename, text, mime = 'text/plain') {
  const url = URL.createObjectURL(new Blob([text], { type: mime }))
  trigger(url, filename)
  URL.revokeObjectURL(url)
}

export function downloadDataUri(filename, dataUri) {
  trigger(dataUri, filename)
}
```

- [ ] **Step 2: `ui/src/components/debug/MarkdownPreview.vue`**

```vue
<template>
  <div class="md-preview">
    <div class="md-toolbar">
      <button class="clay-mini-btn" @click="dl">{{ t('debug.download.md') }}</button>
    </div>
    <div ref="content" class="markdown-body" v-html="html"></div>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick, onMounted } from 'vue'
import MarkdownIt from 'markdown-it'
import renderMathInElement from 'katex/contrib/auto-render'
import 'katex/dist/katex.min.css'
import { rewriteMarkdownImages } from '../../utils/debug.js'
import { downloadText } from '../../utils/download.js'
import { useI18n } from '../../i18n'

const props = defineProps({
  mdContent: { type: String, default: '' },
  images: { type: Object, default: () => ({}) },
  name: { type: String, default: 'result' },
})
const { t } = useI18n()
const md = new MarkdownIt({ html: true, linkify: true })
const content = ref(null)
const html = computed(() => md.render(rewriteMarkdownImages(props.mdContent || '', props.images)))

function renderMath() {
  if (!content.value) return
  try {
    renderMathInElement(content.value, {
      delimiters: [
        { left: '$$', right: '$$', display: true },
        { left: '$', right: '$', display: false },
        { left: '\\(', right: '\\)', display: false },
        { left: '\\[', right: '\\]', display: true },
      ],
      throwOnError: false,
    })
  } catch (e) { /* graceful: leave raw */ }
}

watch(html, async () => { await nextTick(); renderMath() })
onMounted(async () => { await nextTick(); renderMath() })
function dl() { downloadText(`${props.name}.md`, props.mdContent || '', 'text/markdown') }
</script>

<style scoped>
.md-preview { display: flex; flex-direction: column; gap: 12px; }
.md-toolbar { display: flex; justify-content: flex-end; }
.markdown-body { background: #fff; border-radius: 16px; padding: 24px; box-shadow: var(--shadow-concave); overflow-x: auto; line-height: 1.7; }
.markdown-body :deep(img) { max-width: 100%; }
.markdown-body :deep(table) { border-collapse: collapse; }
.markdown-body :deep(td), .markdown-body :deep(th) { border: 1px solid #ddd; padding: 6px 10px; }
.clay-mini-btn { padding: 6px 14px; border: none; border-radius: 12px; background: var(--accent-blue); color: #43658b; font-weight: 700; cursor: pointer; box-shadow: var(--shadow-convex-sm); }
</style>
```

- [ ] **Step 3: `ui/src/components/debug/ImageGallery.vue`**

```vue
<template>
  <div v-if="entries.length" class="gallery">
    <div v-for="[key, val] in entries" :key="key" class="img-card">
      <img :src="toUri(val)" :alt="key" loading="lazy" />
      <div class="img-foot">
        <span class="img-name" :title="key">{{ shortName(key) }}</span>
        <button class="clay-mini-btn" @click="dl(key, val)">{{ t('debug.download.image') }}</button>
      </div>
    </div>
  </div>
  <div v-else class="empty-hint">{{ t('debug.noImages') }}</div>
</template>

<script setup>
import { computed } from 'vue'
import { imageToDataUri } from '../../utils/debug.js'
import { downloadDataUri } from '../../utils/download.js'
import { useI18n } from '../../i18n'

const props = defineProps({ images: { type: Object, default: () => ({}) } })
const { t } = useI18n()
const entries = computed(() => Object.entries(props.images || {}))
function toUri(v) { return imageToDataUri(v) }
function shortName(k) { return k.split('/').pop() }
function dl(k, v) { downloadDataUri(shortName(k), imageToDataUri(v)) }
</script>

<style scoped>
.gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; }
.img-card { background: var(--clay-surface); border-radius: 16px; padding: 10px; box-shadow: var(--shadow-convex-sm); }
.img-card img { width: 100%; border-radius: 10px; display: block; background: #fff; }
.img-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 8px; }
.img-name { font-size: 0.75rem; color: var(--text-light); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.empty-hint { padding: 40px; text-align: center; color: var(--text-light); }
.clay-mini-btn { padding: 4px 10px; border: none; border-radius: 10px; background: var(--accent-green); color: #3d6b4f; font-weight: 700; cursor: pointer; }
</style>
```

- [ ] **Step 4: `ui/src/components/debug/JsonNode.vue`**（自递归组件）

```vue
<template>
  <div class="json-node">
    <details v-if="isObject" open>
      <summary>
        <span v-if="label !== null" class="json-key">{{ label }}:</span>
        <span class="json-type">{{ typeLabel }}</span>
      </summary>
      <div class="json-children">
        <JsonNode v-for="(v, k) in value" :key="k" :label="String(k)" :value="v" />
      </div>
    </details>
    <div v-else class="json-leaf">
      <span v-if="label !== null" class="json-key">{{ label }}:</span>
      <span class="json-val" :class="valClass">{{ display }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
const props = defineProps({ label: { default: null }, value: { default: null } })
const isObject = computed(() => props.value !== null && typeof props.value === 'object')
const typeLabel = computed(() =>
  Array.isArray(props.value) ? `Array(${props.value.length})` : `Object(${Object.keys(props.value || {}).length})`)
const display = computed(() => {
  const v = props.value
  if (typeof v === 'string') return v.length > 200 ? `"${v.slice(0, 200)}…"` : `"${v}"`
  return String(v)
})
const valClass = computed(() => typeof props.value)
</script>

<style scoped>
.json-node { font-family: 'Courier New', monospace; font-size: 0.82rem; }
.json-children { padding-left: 18px; border-left: 1px dashed rgba(163,177,198,0.5); margin-left: 4px; }
.json-key { color: var(--accent-purple); font-weight: 700; margin-right: 4px; }
.json-type { color: var(--text-light); font-size: 0.8rem; }
.json-leaf { padding: 1px 0; word-break: break-all; }
.json-val.string { color: #3d6b4f; }
.json-val.number { color: #43658b; }
.json-val.boolean { color: #8a4860; }
</style>
```

- [ ] **Step 5: `ui/src/components/debug/JsonViewer.vue`**

```vue
<template>
  <div class="json-viewer">
    <div class="json-toolbar">
      <button class="clay-mini-btn" @click="dl">{{ t('debug.download.json') }}</button>
    </div>
    <div class="json-scroll"><JsonNode :value="data" /></div>
  </div>
</template>

<script setup>
import JsonNode from './JsonNode.vue'
import { downloadText } from '../../utils/download.js'
import { useI18n } from '../../i18n'
const props = defineProps({ data: { default: null }, name: { type: String, default: 'result' } })
const { t } = useI18n()
function dl() { downloadText(`${props.name}.result.json`, JSON.stringify(props.data, null, 2), 'application/json') }
</script>

<style scoped>
.json-viewer { display: flex; flex-direction: column; gap: 12px; }
.json-toolbar { display: flex; justify-content: flex-end; }
.json-scroll { max-height: 60vh; overflow: auto; background: #fff; border-radius: 16px; padding: 16px; box-shadow: var(--shadow-concave); }
.clay-mini-btn { padding: 6px 14px; border: none; border-radius: 12px; background: var(--accent-blue); color: #43658b; font-weight: 700; cursor: pointer; }
</style>
```

- [ ] **Step 6: 提交**

```bash
git add ui/src/utils/download.js ui/src/components/debug/
git commit -m "feat: add markdown/image/json debug result components"
```

---

## Task 7: PDF + Bbox 可视化组件

**Files:**
- Create: `ui/src/components/debug/BboxViewer.vue`

- [ ] **Step 1: `ui/src/components/debug/BboxViewer.vue`**

```vue
<template>
  <div class="bbox-viewer">
    <div v-if="!hasData" class="empty-hint">{{ t('debug.noBbox') }}</div>
    <template v-else>
      <div class="bbox-toolbar">
        <button class="clay-mini-btn" :disabled="page <= 1" @click="page--">‹</button>
        <span class="page-info">{{ t('debug.pageNav', { cur: page, total: numPages }) }}</span>
        <button class="clay-mini-btn" :disabled="page >= numPages" @click="page++">›</button>
        <span class="legend">
          <span v-for="(c, type) in COLORS" :key="type" class="legend-item">
            <span class="swatch" :style="{ background: c }"></span>{{ type }}
          </span>
        </span>
      </div>
      <div class="canvas-wrap">
        <canvas ref="canvasEl"></canvas>
        <div class="overlay" :style="{ width: canvasW + 'px', height: canvasH + 'px' }">
          <div v-for="(b, i) in pageBoxes" :key="i" class="bbox" :style="boxStyle(b)" :title="b.type"></div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted } from 'vue'
import * as pdfjsLib from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { collectBlocks, scaleBbox } from '../../utils/debug.js'
import { useI18n } from '../../i18n'

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl

const COLORS = {
  title: '#ff6b6b', text: '#4dabf7', table: '#51cf66',
  image: '#cc5de8', equation: '#ffa94d', interline_equation: '#ffa94d',
}
const props = defineProps({
  file: { type: Object, default: null },
  middleJson: { type: Object, default: null },
})
const { t } = useI18n()

const canvasEl = ref(null)
const page = ref(1)
const numPages = ref(0)
const canvasW = ref(0)
const canvasH = ref(0)
let pdfDoc = null
let renderToken = 0

const blocks = computed(() => (props.middleJson ? collectBlocks(props.middleJson) : []))
const hasData = computed(() => !!props.file && blocks.value.length > 0)
const pageBoxes = computed(() => blocks.value.filter((b) => b.page_idx === page.value - 1 && b.page_size))

function colorFor(type) { return COLORS[type] || '#868e96' }
function boxStyle(b) {
  const r = scaleBbox(b.bbox, b.page_size, canvasW.value, canvasH.value)
  return { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px', borderColor: colorFor(b.type) }
}

async function loadPdf() {
  if (!props.file) return
  const buf = await props.file.arrayBuffer()
  pdfDoc = await pdfjsLib.getDocument({ data: buf }).promise
  numPages.value = pdfDoc.numPages
  page.value = 1
  await renderPage()
}

async function renderPage() {
  if (!pdfDoc || !canvasEl.value) return
  const token = ++renderToken
  const pdfPage = await pdfDoc.getPage(page.value)
  const viewport = pdfPage.getViewport({ scale: 1.5 })
  if (token !== renderToken) return
  const canvas = canvasEl.value
  const ctx = canvas.getContext('2d')
  canvas.width = viewport.width
  canvas.height = viewport.height
  canvasW.value = viewport.width
  canvasH.value = viewport.height
  await pdfPage.render({ canvasContext: ctx, viewport }).promise
}

watch(() => props.file, loadPdf)
watch(page, renderPage)
onMounted(loadPdf)
</script>

<style scoped>
.bbox-viewer { display: flex; flex-direction: column; gap: 12px; }
.bbox-toolbar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.page-info { font-weight: 700; }
.legend { display: flex; gap: 10px; flex-wrap: wrap; margin-left: auto; }
.legend-item { display: flex; align-items: center; gap: 4px; font-size: 0.75rem; color: var(--text-light); }
.swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
.canvas-wrap { position: relative; overflow: auto; max-height: 70vh; border-radius: 16px; box-shadow: var(--shadow-concave); background: #fff; }
.canvas-wrap canvas { display: block; }
.overlay { position: absolute; top: 0; left: 0; pointer-events: none; }
.bbox { position: absolute; border: 2px solid; border-radius: 2px; }
.clay-mini-btn { padding: 4px 14px; border: none; border-radius: 10px; background: var(--accent-blue); color: #43658b; font-weight: 700; cursor: pointer; }
.clay-mini-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.empty-hint { padding: 40px; text-align: center; color: var(--text-light); }
</style>
```

- [ ] **Step 2: 提交**

```bash
git add ui/src/components/debug/BboxViewer.vue
git commit -m "feat: add PDF bbox overlay viewer"
```

---

## Task 8: 上传与参数面板 `UploadPanel.vue`

**Files:**
- Create: `ui/src/components/debug/UploadPanel.vue`

- [ ] **Step 1: `ui/src/components/debug/UploadPanel.vue`（模板）**

```vue
<template>
  <div class="upload-panel clay-card">
    <div class="dropzone" :class="{ active: dragOver }"
         @click="pick" @dragover.prevent="dragOver = true"
         @dragleave.prevent="dragOver = false" @drop.prevent="onDrop">
      <input ref="input" type="file" accept="application/pdf,.pdf" hidden @change="onInput" />
      <template v-if="!file">
        <div class="dz-icon">📄</div>
        <div class="dz-hint">{{ t('debug.dropHint') }}</div>
      </template>
      <div v-else class="dz-file">
        <span class="dz-name">{{ file.name }}</span>
        <span class="dz-size">{{ sizeText }}</span>
        <button class="clay-mini-btn" @click.stop="clear">{{ t('debug.clear') }}</button>
      </div>
    </div>

    <div v-if="localError" class="form-error">{{ localError }}</div>

    <div class="options">
      <div class="opt-title">{{ t('debug.options.title') }}</div>
      <label class="opt-row"><span>{{ t('debug.options.backend') }}</span>
        <select v-model="opts.backend">
          <option value="auto">auto</option><option value="pipeline">pipeline</option>
          <option value="vllm-engine">vllm-engine</option><option value="vllm-async-engine">vllm-async-engine</option>
        </select>
      </label>
      <label class="opt-row"><span>{{ t('debug.options.lang') }}</span><input v-model="opts.lang_list" type="text" /></label>
      <label class="opt-row"><span>{{ t('debug.options.parseMethod') }}</span>
        <select v-model="opts.parse_method"><option value="auto">auto</option><option value="txt">txt</option><option value="ocr">ocr</option></select>
      </label>
      <label class="opt-row toggle"><span>{{ t('debug.options.formula') }}</span><input v-model="opts.formula_enable" type="checkbox" /></label>
      <label class="opt-row toggle"><span>{{ t('debug.options.table') }}</span><input v-model="opts.table_enable" type="checkbox" /></label>
      <label class="opt-row"><span>{{ t('debug.options.priority') }}</span><input v-model.number="opts.priority" type="number" min="1" max="10" /></label>
      <div class="opt-row range">
        <label><span>{{ t('debug.options.startPage') }}</span><input v-model="opts.start_page_id" type="number" min="0" /></label>
        <label><span>{{ t('debug.options.endPage') }}</span><input v-model="opts.end_page_id" type="number" min="0" /></label>
      </div>
    </div>

    <button class="clay-btn btn-primary submit-btn" :disabled="busy || !file" @click="submit">
      {{ busy ? t('debug.submitting') : (isTerminal ? t('debug.resend') : t('debug.submit')) }}
    </button>

    <div v-if="status !== 'idle'" class="status-box" :class="statusClass">
      <div class="status-line">{{ t('debug.statusLabel') }}: {{ statusText }}</div>
      <div v-if="status === 'uploading'" class="progress"><div class="bar" :style="{ width: progress + '%' }"></div></div>
      <div v-if="error" class="status-err">{{ error }}</div>
    </div>
  </div>
</template>
```

- [ ] **Step 2: 同文件追加 `<script setup>` 与 `<style scoped>`**

```vue
<script setup>
import { ref, reactive, computed } from 'vue'
import { validateFile } from '../../utils/debug.js'
import { useI18n } from '../../i18n'

const props = defineProps({
  status: { type: String, default: 'idle' },
  position: { default: null },
  progress: { type: Number, default: 0 },
  error: { type: String, default: null },
})
const emit = defineEmits(['submit'])
const { t } = useI18n()

const input = ref(null)
const file = ref(null)
const dragOver = ref(false)
const localError = ref('')
const opts = reactive({
  backend: 'auto', lang_list: 'ch', parse_method: 'auto',
  formula_enable: true, table_enable: true, priority: 5,
  start_page_id: 0, end_page_id: 99999,
})

const busy = computed(() => ['uploading', 'pending', 'running'].includes(props.status))
const isTerminal = computed(() => ['completed', 'failed'].includes(props.status))
const sizeText = computed(() => (file.value ? `${(file.value.size / 1048576).toFixed(2)} MB` : ''))

const statusText = computed(() => {
  switch (props.status) {
    case 'uploading': return t('debug.uploadProgress', { n: props.progress })
    case 'pending': return props.position != null && props.position > 0
      ? t('debug.position', { n: props.position }) : t('debug.waitingInstance')
    case 'running': return t('debug.running')
    case 'completed': return t('status.completed')
    case 'failed': return t('status.failed')
    default: return ''
  }
})
const statusClass = computed(() => ({
  running: ['uploading', 'pending', 'running'].includes(props.status),
  done: props.status === 'completed', fail: props.status === 'failed',
}))

function pick() { input.value?.click() }
function onInput(e) { setFile(e.target.files?.[0]) }
function onDrop(e) { dragOver.value = false; setFile(e.dataTransfer.files?.[0]) }
function setFile(f) {
  localError.value = ''
  if (!f) return
  const v = validateFile(f)
  if (!v.ok) { localError.value = v.reason === 'size' ? t('debug.errors.size') : t('debug.errors.type'); return }
  file.value = f
}
function clear() { file.value = null; if (input.value) input.value.value = '' }
function submit() {
  if (!file.value) return
  emit('submit', {
    file: file.value,
    options: {
      backend: opts.backend, lang_list: opts.lang_list, parse_method: opts.parse_method,
      formula_enable: opts.formula_enable ? 'true' : 'false',
      table_enable: opts.table_enable ? 'true' : 'false',
      priority: opts.priority, start_page_id: opts.start_page_id, end_page_id: opts.end_page_id,
    },
  })
}
</script>

<style scoped>
.upload-panel { display: flex; flex-direction: column; gap: 18px; }
.dropzone { border: 2px dashed rgba(163,177,198,0.6); border-radius: 20px; padding: 32px; text-align: center; cursor: pointer; box-shadow: var(--shadow-concave); transition: all .2s; }
.dropzone.active { border-color: var(--accent-blue); }
.dz-icon { font-size: 2.5rem; }
.dz-hint { color: var(--text-light); font-weight: 600; margin-top: 8px; }
.dz-file { display: flex; align-items: center; gap: 10px; justify-content: center; flex-wrap: wrap; }
.dz-name { font-weight: 700; }
.dz-size { color: var(--text-light); font-size: 0.8rem; }
.form-error { color: #c0392b; font-size: 0.85rem; }
.options { display: flex; flex-direction: column; gap: 10px; }
.opt-title { font-weight: 800; color: var(--text-main); }
.opt-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-weight: 600; color: var(--text-light); }
.opt-row.range { gap: 16px; }
.opt-row.range label { display: flex; align-items: center; gap: 8px; flex: 1; justify-content: space-between; }
.opt-row input[type=text], .opt-row input[type=number], .opt-row select { padding: 8px 12px; border: none; border-radius: 12px; background: var(--clay-surface); box-shadow: var(--shadow-concave); color: var(--text-main); outline: none; }
.opt-row input[type=number] { width: 90px; }
.submit-btn { width: 100%; }
.status-box { border-radius: 16px; padding: 14px 18px; box-shadow: var(--shadow-concave); }
.status-box.running { background: var(--accent-yellow); }
.status-box.done { background: var(--accent-green); }
.status-box.fail { background: var(--accent-coral); }
.status-line { font-weight: 700; color: rgba(0,0,0,0.7); }
.progress { height: 8px; border-radius: 4px; background: rgba(255,255,255,0.5); margin-top: 8px; overflow: hidden; }
.progress .bar { height: 100%; background: var(--accent-blue); transition: width .2s; }
.status-err { margin-top: 8px; color: #8a2b2b; font-size: 0.85rem; }
.clay-mini-btn { padding: 4px 12px; border: none; border-radius: 10px; background: var(--accent-coral); color: #7a3b3b; font-weight: 700; cursor: pointer; }
</style>
```

- [ ] **Step 3: 提交**

```bash
git add ui/src/components/debug/UploadPanel.vue
git commit -m "feat: add debug upload panel with options and status"
```

---

## Task 9: 调试页编排与接线

**Files:**
- Create: `ui/src/views/DebugView.vue`
- Modify: `ui/src/App.vue`、`ui/src/views/Dashboard.vue`

- [ ] **Step 1: `ui/src/views/DebugView.vue`（模板 + 脚本）**

```vue
<template>
  <div class="debug-view">
    <header class="clay-header">
      <div class="logo-container">
        <div class="logo-icon">🐞</div>
        <div class="logo-text"><h1>{{ t('debug.title') }}</h1><p>{{ t('debug.subtitle') }}</p></div>
      </div>
      <div class="header-right">
        <button class="clay-btn-icon" @click="toggleLocale">{{ locale === 'zh' ? '中' : 'EN' }}</button>
        <button class="clay-btn-icon" @click="store.setView('dashboard')" :title="t('debug.backToDashboard')">←</button>
      </div>
    </header>

    <main class="debug-main">
      <section class="left">
        <UploadPanel :status="status" :position="position" :progress="progress" :error="error" @submit="onSubmit" />
      </section>
      <section class="right clay-card">
        <div v-if="!result" class="empty-state">{{ error || t('debug.empty') }}</div>
        <template v-else>
          <div class="tabs">
            <button v-for="tab in tabs" :key="tab.key" class="tab" :class="{ active: activeTab === tab.key }" @click="activeTab = tab.key">{{ tab.label }}</button>
          </div>
          <div class="tab-body">
            <MarkdownPreview v-if="activeTab === 'markdown'" :md-content="result.md_content" :images="images" :name="stem" />
            <ImageGallery v-else-if="activeTab === 'images'" :images="images" />
            <BboxViewer v-else-if="activeTab === 'bbox'" :file="file" :middle-json="result.middle_json" />
            <JsonViewer v-else :data="rawResult" :name="stem" />
          </div>
        </template>
      </section>
    </main>
  </div>
</template>

<script setup>
import { ref, computed, onUnmounted } from 'vue'
import { useMainStore } from '../stores'
import { useI18n } from '../i18n'
import { debugApi } from '../api'
import { extractResult, buildDebugForm } from '../utils/debug.js'
import UploadPanel from '../components/debug/UploadPanel.vue'
import MarkdownPreview from '../components/debug/MarkdownPreview.vue'
import ImageGallery from '../components/debug/ImageGallery.vue'
import BboxViewer from '../components/debug/BboxViewer.vue'
import JsonViewer from '../components/debug/JsonViewer.vue'

const store = useMainStore()
const { t, locale, toggleLocale } = useI18n()

const status = ref('idle')
const position = ref(null)
const progress = ref(0)
const error = ref(null)
const file = ref(null)
const rawResult = ref(null)
const activeTab = ref('markdown')
let pollTimer = null
let currentTaskId = null

const result = computed(() => (rawResult.value ? extractResult(rawResult.value) : null))
const images = computed(() => (result.value && result.value.images) || {})
const stem = computed(() => (file.value ? file.value.name.replace(/\.[^.]+$/, '') : 'result'))
const isPdf = computed(() => !!file.value && file.value.name.toLowerCase().endsWith('.pdf'))
const tabs = computed(() => {
  const r = result.value
  const list = []
  if (r && r.md_content != null) list.push({ key: 'markdown', label: t('debug.tabs.markdown') })
  if (Object.keys(images.value).length) list.push({ key: 'images', label: t('debug.tabs.images') })
  if (isPdf.value && r && r.middle_json) list.push({ key: 'bbox', label: t('debug.tabs.bbox') })
  list.push({ key: 'json', label: t('debug.tabs.json') })
  return list
})

function stopPoll() { if (pollTimer) { clearTimeout(pollTimer); pollTimer = null } }

async function onSubmit({ file: f, options }) {
  stopPoll()
  file.value = f
  rawResult.value = null; error.value = null; position.value = null; progress.value = 0
  status.value = 'uploading'; activeTab.value = 'markdown'
  try {
    const resp = await debugApi.create(buildDebugForm(f, options), (e) => {
      if (e.total) progress.value = Math.round((e.loaded / e.total) * 100)
    })
    currentTaskId = resp.data.task_id
    status.value = resp.data.status || 'pending'
    position.value = resp.data.position ?? null
    poll()
  } catch (e) {
    status.value = 'failed'
    error.value = e?.response?.status === 429 ? t('debug.errors.queueFull')
      : e?.response?.status === 413 ? t('debug.errors.tooLarge') : t('debug.errors.network')
  }
}

function poll() {
  stopPoll()
  pollTimer = setTimeout(async () => {
    if (!currentTaskId) return
    try {
      const { data } = await debugApi.get(currentTaskId)
      status.value = data.status
      position.value = data.position ?? null
      if (data.status === 'completed') { rawResult.value = data.result; pickDefaultTab(); return }
      if (['failed', 'timeout', 'cancelled'].includes(data.status)) {
        status.value = 'failed'; error.value = data.error || t('debug.errors.failed'); return
      }
      poll()
    } catch (e) {
      status.value = 'failed'; error.value = t('debug.errors.network')
    }
  }, 1500)
}

function pickDefaultTab() {
  const keys = tabs.value.map((x) => x.key)
  if (!keys.includes(activeTab.value)) activeTab.value = keys[0] || 'json'
}

onUnmounted(stopPoll)
</script>

<style scoped>
.debug-view { min-height: 100vh; display: flex; flex-direction: column; position: relative; z-index: 1; }
.clay-header { display: flex; justify-content: space-between; align-items: center; padding: 16px 32px; background: var(--clay-surface); box-shadow: var(--shadow-convex-sm); position: sticky; top: 0; z-index: 100; }
.logo-container { display: flex; align-items: center; gap: 16px; }
.logo-icon { width: 50px; height: 50px; border-radius: 18px; background: linear-gradient(135deg, var(--accent-pink), var(--accent-purple)); display: flex; align-items: center; justify-content: center; font-size: 1.6rem; }
.logo-text h1 { font-size: 1.4rem; font-weight: 800; margin: 0; }
.logo-text p { font-size: 0.8rem; color: var(--text-light); margin: 0; }
.header-right { display: flex; gap: 12px; }
.clay-btn-icon { width: 46px; height: 46px; border-radius: 50%; background: var(--clay-surface); border: none; box-shadow: var(--shadow-convex-sm); color: var(--text-main); cursor: pointer; font-weight: 700; }
.debug-main { flex: 1; display: grid; grid-template-columns: 380px 1fr; gap: 24px; padding: 24px 32px; max-width: 1600px; margin: 0 auto; width: 100%; }
.right { min-height: 60vh; }
.empty-state { display: flex; align-items: center; justify-content: center; height: 60vh; color: var(--text-light); font-weight: 600; }
.tabs { display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap; }
.tab { padding: 8px 18px; border: none; border-radius: 14px; background: var(--clay-surface); box-shadow: var(--shadow-convex-sm); color: var(--text-light); font-weight: 700; cursor: pointer; }
.tab.active { background: var(--accent-blue); color: #43658b; }
@media (max-width: 1100px) { .debug-main { grid-template-columns: 1fr; } }
</style>
```

- [ ] **Step 2: 修改 `ui/src/App.vue`**

`<script setup>` 改为：

```javascript
import { storeToRefs } from 'pinia'
import { useMainStore } from './stores'
import Dashboard from './views/Dashboard.vue'
import DebugView from './views/DebugView.vue'

const store = useMainStore()
const { currentView } = storeToRefs(store)
```

模板里把 `<Dashboard />` 替换为：

```html
<Dashboard v-if="currentView === 'dashboard'" />
<DebugView v-else />
```

- [ ] **Step 3: 在 `ui/src/views/Dashboard.vue` 顶栏加入入口按钮**

在 `header-right` 的「配置」按钮（`@click="showConfig = true"`）之前插入：

```html
<button class="clay-btn-icon" @click="store.setView('debug')" :title="t('debug.nav')">🐞</button>
```

（`store` 与 `t` 在 Dashboard.vue 中已存在，无需额外 import。）

- [ ] **Step 4: 整体构建验证**

Run: `cd ui && npm run build`
Expected: 构建成功，无报错（pdfjs worker 以 `?url` 资源被打包）。

- [ ] **Step 5: 跑前端纯函数测试回归**

Run: `cd ui && node --test tests/*.test.js`
Expected: 全部 PASS。

- [ ] **Step 6: 提交**

```bash
git add ui/src/views/DebugView.vue ui/src/App.vue ui/src/views/Dashboard.vue ui/dist
git commit -m "feat: wire debug view into app with upload-parse-render flow"
```

---

## Task 10: 端到端验证与收尾

**Files:** 无（验证 + 收尾）

- [ ] **Step 1: 后端测试回归**

Run: `uv run pytest tests/ -v`
Expected: 全部 PASS（含 `test_debug_store.py`、`test_debug_api.py`）。

- [ ] **Step 2: 手动端到端验证（需一个可用的 MinerU 实例）**

1. `uv run python app.py`，浏览器打开 `http://localhost:8000/ui`。
2. 顶栏点击 🐞 进入文件调试页。
3. 在监控页先添加一个可用的 MinerU 实例（若尚未添加）。
4. 拖入一个 PDF（如 `file/2302.01107v3.pdf`），确认大小/类型校验正常；非 PDF 应被拒。
5. 点击「开始解析」，观察状态：上传进度 → 排队位置/等待实例 → 正在解析 → 完成。
6. 验证四个标签页：
   - Markdown 预览正常渲染（公式、表格、图片内嵌）；
   - 图片画廊展示并可单张下载；
   - PDF+Bbox 正确叠框、翻页、图例配色；
   - 原始 JSON 可折叠查看。
7. 验证下载：JSON / Markdown / 图片 均可下载且内容正确。
8. 制造失败场景（停用全部实例或上传损坏 PDF），确认错误提示可读、可「重新解析」。

- [ ] **Step 3: 更新 README 的 API 接口表（可选）**

在 `README.md` 的「任务接口」后新增一节「调试接口」，列出 `POST /api/debug/tasks`、`GET /api/debug/tasks/{id}`。

- [ ] **Step 4: 收尾**

调用 superpowers:finishing-a-development-branch，根据结果选择合并 `feature/debug-upload-page` 到 `main` / 发起 PR / 保留分支。

---

## 自查记录

- **Spec 覆盖**：异步提交+轮询（Task 2/9）、结果缓存（Task 1）、参数可配（Task 8）、Markdown/图片/Bbox/JSON 渲染（Task 6/7/9）、下载（Task 6/9）、PDF-only 与错误处理（Task 8/9）、i18n（Task 5）、测试（Task 1/2/3）、视图切换不引入 router（Task 4/9）——均有对应任务。
- **占位符**：无 TBD/TODO；每个代码步骤均为完整代码。
- **类型/命名一致**：`debug_store.put/get/clear`、`/api/debug/tasks`、`debugApi.create/get`、`extractResult/rewriteMarkdownImages/collectBlocks/scaleBbox/buildDebugForm/validateFile`、`store.currentView/setView` 在各任务间命名一致。

