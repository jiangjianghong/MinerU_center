# 上游异步调用协议适配 — 设计文档

> 日期：2026-10-10
> 状态：已确认，待写实现计划

## 1. 背景与目标

### 现状
- **下游 → 中心**有两个入口：
  - `/file_parse`（`app/main.py`，MinerU 原生兼容，`multipart/form-data`）—— 现有 MinerU 消费者使用。
  - `/api/tasks`（`app/api/tasks.py`，REST，UI 与自有客户端使用）。
  - 两者均以 `async` 标志区分同步/异步：同步阻塞等 `scheduler.wait_for_task` 返回原始上游结果；异步返回 `{task_id}`，再轮询 `/api/tasks/{task_id}`。
- **中心 → 上游**：`scheduler._execute_task` → `MinerUClient.submit_task` → 上游 `POST /file_parse`（同步阻塞）→ 结果写入 `task.result`。

### 问题
上游调用写死为同步 `/file_parse`，无法对接「提交任务 → 轮询状态 → 获取结果」形态的异步网关（如第三方 `token.ai-hf.cn`）。

### 目标
- 支持调用**异步上游网关**（第三方 `token.ai-hf.cn` 形态），对 scheduler 与下游**完全透明**。
- 保留现有同步 `/file_parse` 上游调用方式。
- 下游消费者无需感知异步流程：同步请求照常阻塞拿结果；异步请求拿到中心自己的 `task_id` 后能正常查询。
- 架构上留扩展点，以后新增上游形态（官方云等）只需新增一个 adapter 类。

### 非目标
- 不实现 MinerU 官方云（`mineru.net` v4）：其输入要求公网 URL、结果为 ZIP 下载，与现有「上传 base64 文件 + 拿内联 markdown」模式天生不合。架构保留扩展点，后续单独做。

## 2. 方案选型

采用**协议适配器（protocol adapter）模式**：
- `UpstreamProtocol` 抽象基类；`FileParseProtocol`（现有同步）与 `AsyncGatewayProtocol`（新，异步网关）两个实现，按实例配置选择。
- `AsyncGatewayProtocol.execute()` 内部完成「提交 + 轮询 + 取结果」，返回最终结果字典。scheduler 仍是 `await` 一个被 `task_timeout` 包裹、返回最终结果的协程，retry / future / DB 逻辑全部不变。

**被否决的替代方案**：
- 在 `MinerUClient` 内 `if/else` 分支：把两种差异极大的流程塞进一个方法，难维护。
- 通用字段映射模板（jsonpath 等）：对仅两种形态而言过度设计。

## 3. 实例模型与配置

`MinerUInstance` / `InstanceCreate` / `InstanceUpdate` / `InstanceResponse` 新增字段：

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `protocol` | str | `"file_parse"` | `file_parse`（同步）\| `async_gateway`（异步网关） |
| `api_key` | str \| None | None | Bearer token；`async_gateway` 必填 |
| `model` | str \| None | None | 网关 model 名（如 `Mineru-3.4.5-SS`）；`async_gateway` 必填 |
| `poll_interval` | int | 3 | 轮询状态间隔（秒） |

- **安全**：`api_key` 按用户要求在 `InstanceResponse` 中**明文回传**（内网自用），但**绝不写入任何日志**。
- **自定义 url**：`instance.url` 作为网关 base；提交返回的绝对 `status_url` / `result_url` 直接复用，路由自描述，无需额外路径配置。

### DB 迁移
沿用现有 `ALTER TABLE instances ADD COLUMN ...` 的 try/except 迁移模式（`backend` 列即如此添加），在 `database.init_database()` 中为 `protocol` / `api_key` / `model` / `poll_interval` 各加一列。同步更新：
- `database.load_instances()` / `save_instance()` / `update_instance_config()`
- `instance_pool.add_instance()` / `update_instance()`
- `main.load_persisted_data()` 中实例还原逻辑

## 4. 上游协议抽象（新包 `app/services/upstream/`）

```
app/services/upstream/
├── __init__.py        # 导出 get_protocol / UpstreamProtocol
├── base.py            # UpstreamProtocol 抽象基类
├── file_parse.py      # FileParseProtocol（现有同步逻辑）
├── async_gateway.py   # AsyncGatewayProtocol（新）
└── registry.py        # 协议名 → 实现实例
```

### `base.py`
```python
class UpstreamProtocol(ABC):
    @abstractmethod
    async def execute(self, instance: MinerUInstance, payload: dict, *, timeout: int) -> dict:
        """提交（含轮询/取结果），返回最终上游结果字典。失败抛异常。"""

    @abstractmethod
    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        ...
```

### `file_parse.py`（`FileParseProtocol`）
- 搬迁现有 `MinerUClient.submit_task` 逻辑：`backend` 归一（`auto`/空 → 实例 backend）、base64 解码、`POST {url}/file_parse` multipart、返回 `response.json()`。
- `health_check`：`GET {url}/openapi.json`，200 即健康。

### `async_gateway.py`（`AsyncGatewayProtocol`）
- **提交**：`POST {url}/v1/doc/tasks`，`multipart/form-data`：
  - `files` = (`file_name`, 解码后的字节)
  - `model` = `instance.model`
  - 其余映射字段（见 §5）
  - Header：`Authorization: Bearer {instance.api_key}`
  - 响应取 `task_id`、`status_url`、`result_url`（优先用网关返回的绝对 URL；缺失时回退拼 `{url}/v1/doc/tasks/{task_id}` 和 `.../result`）。
- **轮询**：每 `instance.poll_interval` 秒 `GET status_url`，直到 `status ∈ {completed, failed}`。整体受 scheduler 的 `asyncio.wait_for(task_timeout)` 约束，无需自管总超时。
- **取结果**：`status == completed` → `GET result_url` 返回 JSON；`status == failed` → 抛异常（带 `error`）。
- **health_check**：网关无健康端点且需鉴权 → `async_gateway` 实例**跳过主动探测**，enabled 即视为 IDLE。
- 网关 task_id 存入 `task`（新增可选字段 `upstream_task_id`）供排障/取消，**不外泄**给下游。

### `registry.py`
```python
_PROTOCOLS = {"file_parse": FileParseProtocol(), "async_gateway": AsyncGatewayProtocol()}
def get_protocol(name: str) -> UpstreamProtocol: ...  # 未知名回退 file_parse
```

> `MinerUClient` 可保留为 `FileParseProtocol` 内部使用的瘦 HTTP 封装，或直接并入 `file_parse.py`。实现计划阶段决定，倾向并入以减少间接层。

## 5. 载荷映射（中心 payload → 网关表单）

| 网关字段 | 来源 | 说明 |
|---|---|---|
| `files` | `file_base64` 解码 + `file_name` | 字段名必须是 `files`（复数） |
| `model` | `instance.model` | 必填 |
| `backend` | `payload.backend` | `auto`/空 → `instance.backend`；按网关允许值校验 |
| `lang_list` | `payload.lang_list` | |
| `parse_method` | `payload.parse_method` | |
| `start_page_id` / `end_page_id` | payload | |
| `return_md` / `return_middle_json` / `return_model_output` / `return_images` / `return_content_list` | payload | `"true"/"false"` 字符串 → bool |
| `formula_enable` / `table_enable` | payload（若有） | |

网关不接受的字段直接丢弃。

## 6. 统一响应信封（「归一化」）

中心所有面向下游的响应统一为以下信封。`results` / `backend` / `version` 仍在**顶层**，故现有读 `resp["results"][名]["md_content"]` 的消费者不受影响；信封仅额外附加字段。

| 字段 | 类型 | 说明 |
|---|---|---|
| `task_id` | string | 中心任务 ID（UUID） |
| `status` | string | `pending` / `processing` / `completed` / `failed` |
| `backend` | string | 解析后端引擎（取自 `task.result`） |
| `file_names` | string[] | 文件名列表（去扩展名） |
| `created_at` / `started_at` / `completed_at` | string \| null | ISO8601 带时区 |
| `error` | null \| string | 成功为 null |
| `status_url` | string | `{base}/tasks/{task_id}` |
| `result_url` | string | `{base}/tasks/{task_id}/result` |
| `version` | string | 引擎版本（取自 `task.result`） |
| `results` | object | key 为文件名；子字段 `md_content` / `middle_json` / `model_output` / `content_list`（后三者**保持字符串形式 JSON**，不二次解析）/ `images`（key→base64 DataURL） |

### 状态映射
`TaskStatus` → 信封 `status`：`completed→completed`、`pending→pending`、`running→processing`、`failed/timeout/cancelled→failed`。

### 构造与取值
- 构造函数放 `app/utils/envelope.py`：`build_envelope(task, request_base, *, include_results: bool) -> dict`。
- `backend` / `version` / `results` 从 `task.result`（原始上游结果字典 `{backend, version, results}`）提取；未完成时为 null / 省略。
- `status_url` / `result_url` 按请求 base 动态拼接。

### 各返回路径的信封用法
| 路径 | 信封 |
|---|---|
| 同步 `/file_parse`（完成） | 含 results |
| 同步 `/api/tasks`（完成） | 含 results |
| 异步提交（`/file_parse`、`/api/tasks`） | pending，不含 results |
| `GET /tasks/{task_id}`（新增兼容查询） | 当前状态，不含 results 体 |
| `GET /tasks/{task_id}/result`（新增兼容结果） | 含 results |

> **行为变更**（预期内）：现有同步 `/file_parse` 以前返回裸 `{backend, version, results}`，现在外套信封。因 `results`/`backend`/`version` 仍在顶层，读这些键的消费者不受影响；对整个响应体做强校验的消费者会看到新增字段。

## 7. scheduler 接入

`_execute_task` 中：
```python
protocol = get_protocol(instance.protocol)
result = await asyncio.wait_for(
    protocol.execute(instance, task.payload, timeout=self.config.task_timeout),
    timeout=self.config.task_timeout,
)
```
其余（成功/失败/超时/重试/future/DB）全部不变。

> **提示**：`async_gateway` 模式下「排队 + 解析」整体受 `task_timeout` 约束，该值通常需调大（文档说明）。

## 8. 异步 id 与查询

- 中心始终只暴露**自己的 task_id**；网关 task_id 仅内部存储。
- 新增网关风格兼容查询端点（挂在 `app/main.py`，与现有 `/file_parse` 同级）：
  - `GET /tasks/{task_id}` → 信封（当前状态）
  - `GET /tasks/{task_id}/result` → 信封（含 results）
  - 数据来源：队列 / scheduler 运行中任务 / DB（复用 `tasks.py` 既有查询逻辑的数据路径）。
- 走 `/file_parse` 异步提交的消费者据此原地轮询，无需切到 `/api/tasks`。

## 9. 健康检查

`instance_pool.health_check` 按 `instance.protocol` 分支：
- `file_parse`：维持现状（`GET /openapi.json`）。
- `async_gateway`：跳过主动探测，enabled 即 IDLE（`OFFLINE → IDLE`）。

## 10. UI（本次纳入）

`ui/src/components/InstancePanel.vue` + `ui/src/i18n/zh.js` / `en.js`：
- 实例新增/编辑表单加 `protocol` 下拉、`api_key`、`model`、`poll_interval`。
- 仅当 `protocol == async_gateway` 时显示 `api_key` / `model` / `poll_interval`。
- 列表/详情展示 `protocol`。

## 11. 测试

按现有 `tests/` 的 pytest 风格：
- `AsyncGatewayProtocol`：提交 / 轮询 / 取结果（httpx mock）：成功、`failed`、超时、401/404/422、`pending → processing → completed` 流转。
- 载荷映射：字符串→bool、`backend=auto` 回退实例 backend。
- 信封构造：各状态、含/不含 results、`status_url`/`result_url` 拼接。
- scheduler 集成：注入假协议，验证透明透传与 retry。
- DB 迁移：新列读写。
- 兼容查询端点 `GET /tasks/{task_id}` 与 `/result`。

## 12. 影响文件清单

- `app/models/instance.py`（新增字段）
- `app/models/task.py`（可选 `upstream_task_id`）
- `app/services/upstream/`（新包）
- `app/services/scheduler.py`（`_execute_task` 改协议分发）
- `app/services/instance_pool.py`（字段透传 + health 分支）
- `app/services/database.py`（迁移 + 读写字段）
- `app/api/instances.py`（增改查透传新字段）
- `app/api/tasks.py`（同步返回包信封）
- `app/main.py`（`/file_parse` 包信封 + 新增 `/tasks/{task_id}`、`/tasks/{task_id}/result`、实例还原）
- `app/utils/envelope.py`（新，信封构造）
- `ui/src/components/InstancePanel.vue`、`ui/src/i18n/{zh,en}.js`
- `tests/`（新增测试）

