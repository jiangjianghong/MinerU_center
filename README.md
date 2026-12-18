# MinerU Center

MinerU Center 是一个统一管理多个 MinerU 实例的中心服务，提供请求队列管理、负载均衡、热配置等功能。

## 数据持久化

项目使用 SQLite 保存配置、实例和任务历史：

```text
宿主机：    <项目目录>/data/mineru_center.db
容器内：    /app/data/mineru_center.db
Compose：   ./data:/app/data
```

使用同一个项目目录执行代码或镜像更新时，数据不会因为容器重建而丢失。
任务列表中的“请求端 IP”记录提交任务的客户端地址；在反向代理后运行时优先使用 `X-Forwarded-For`。
不要删除 `data` 目录，也不要在没有复制该目录的情况下切换部署目录。应用启动时会将无法恢复的遗留排队/处理中任务自动标记为失败。

**关键词**：MInerU 并行，MinerU 任务队列，MinerU 负载均衡，MinerU 热配置，MinerU 实时监控

![alt text](image.png)
## 功能特性

- **任务队列管理**：基于优先级的任务队列，支持配置队列大小限制
- **实例池管理**：管理多个 MinerU 实例，支持健康检查
- **负载均衡**：自动将任务分发到空闲实例
- **热配置**：无需重启即可更新服务配置
- **实时监控**：前端通过 REST 自适应轮询获取队列和实例状态
- **重试机制**：失败任务自动重试，支持配置重试策略

## 项目结构

```
MinerU_center/
├── app/                     # 后端代码
│   ├── main.py              # FastAPI 入口
│   ├── config.py            # 配置管理
│   ├── models/              # 数据模型
│   ├── services/            # 核心服务
│   ├── api/                 # API 路由
│   └── utils/               # 工具函数
├── ui/                      # 前端代码 (Vue 3 + Element Plus)
│   ├── src/
│   │   ├── main.js
│   │   ├── App.vue
│   │   ├── api/             # API 客户端
│   │   ├── components/      # 组件
│   │   ├── views/           # 页面
│   │   ├── stores/          # 状态管理
│   │   └── i18n/            # 国际化
│   ├── index.html
│   ├── package.json
│   └── vite.config.js
├── pyproject.toml
├── app.py
└── README.md
```

## 快速开始

### 环境要求

- Python 3.10+
- Node.js 18+
- [uv](https://github.com/astral-sh/uv) (Python 包管理器)

### 安装与运行

```bash
cd MinerU_center

# 安装后端依赖
uv sync

# 构建前端
cd ui
npm install
npm run build
cd ..

# 启动服务
uv run python app.py
```

服务启动后访问 http://localhost:8000/ui

### 开发模式

```bash
# 终端 1：启动后端
uv run python app.py

# 终端 2：启动前端开发服务器
cd ui
npm run dev
```

前端开发服务器运行在 http://localhost:5173，会自动代理 API 请求到后端。

## API 接口

### MinerU 3.x 官方兼容接口（推荐下游直接调用）

完全兼容 MinerU 3.4.5 `mineru-api` 请求参数与响应格式，支持多文件上传、`lang_list` 多语言（不传或为空时默认使用 `["ch"]`）、`response_format_zip` 与全部解析开关；`backend` 默认为 `auto`，预设支持 `pipeline`、`vlm-engine`、`hybrid-engine`、`vlm-http-client`、`hybrid-http-client` 及自定义字符串（透传到上游时若节点与请求均为 `auto` 则自动省略，由上游节点使用自身默认引擎）：

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/tasks` | 官方异步提交（`multipart/form-data`），立即返回 `202 Accepted`（含 `task_id`、`status_url`、`result_url`、`queued_ahead`、`message`） |
| POST | `/file_parse` | 兼容官方同步解析接口（与 MinerU 3.4.5 对齐，无 `async` 参数；异步调用请使用 `POST /tasks`）；成功返回 `200`（JSON 或 ZIP + `X-MinerU-Task-*` 头），失败返回 `409`，队列满返回 `429` |
| GET | `/tasks/{task_id}` | 查询任务状态（含 `queued_ahead`，不含 `results`） |
| GET | `/tasks/{task_id}/result` | 获取任务结果：未完成返回 `202`、失败返回 `409`、完成返回 `200` 裸结果 JSON（`{backend, version, results}`）或 `.zip` 文件 |
| GET | `/health` | 兼容健康检查，返回 `protocol_version`、队列/运行/完成/失败统计、保留周期等 |

### 管理中心任务接口

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/tasks` | 提交任务（JSON） |
| GET | `/api/tasks/{task_id}` | 获取任务状态/结果（支持已落盘完成的任务） |
| GET | `/api/tasks` | 获取任务列表 |
| DELETE | `/api/tasks/{task_id}` | 取消任务（排队中或运行中均可取消） |
| POST | `/api/tasks/cleanup` | 立即清理过期终态任务产物，返回 `{"cleaned": N}` |

**提交任务请求体：**
```json
{
  "async": false,
  "priority": 5,
  "payload": {
    "file_name": "sample.pdf",
    "file_base64": "<base64>",
    "backend": "auto"
  }
}
```

### 调试接口

页面「文件调试」功能使用，支持直接上传文件、异步解析并轮询结果（含完整原始输出，用于前端详细渲染）。

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/debug/tasks` | 上传文件（multipart）提交调试解析，支持可选 `instance_id` 指定可用节点，返回 `task_id`、`排队位置` 与节点信息 |
| GET | `/api/debug/tasks/{task_id}` | 轮询调试任务状态；完成后返回完整解析结果 |

调试结果仅在内存中短暂缓存（默认保留最近 10 条、30 分钟），服务重启后丢失。

### 实例接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/instances` | 获取所有实例 |
| POST | `/api/instances` | 添加实例 |
| DELETE | `/api/instances/{id}` | 移除实例 |
| POST | `/api/instances/{id}/enable` | 启用实例 |
| POST | `/api/instances/{id}/disable` | 禁用实例 |

实例请求体除 `name`/`url` 外，支持 `backend`（默认 `auto`）、`protocol`（默认 `mineru_async`）、`api_key`、`model`、`poll_interval`、`max_concurrency`、`schedule_priority`。

### 上游调用协议（2×3 路由矩阵）

实例支持三种上游协议：
- `mineru_async`（默认）：MinerU 3.x 官方异步协议（`POST /tasks` → 轮询 `GET /tasks/{id}` → `GET /tasks/{id}/result`）。
- `file_parse`：同步调用上游 `POST /file_parse`。
- `async_gateway`：第三方异步网关（`POST /v1/doc/tasks` → 轮询 → 取结果），需配置 `api_key`、`model`、`poll_interval`。

**上下游路由规则**：**仅当**下游发起同步请求且上游实例配置为 `file_parse` 时，中心才同步转发到上游 `/file_parse`；若下游为异步请求且实例为 `file_parse`，中心自动改走 `mineru_async`（`/tasks`）以避免长连接阻塞风险；其余情况均走实例配置的异步协议。

### 环境变量（`MINERU_CENTER_` 前缀）

- `MINERU_CENTER_TASKS_DIR`：任务上传与结果磁盘缓存目录（默认 `data/tasks`）
- `MINERU_CENTER_MAX_UPLOAD_BYTES`：单次上传最大字节数（默认 `1073741824` 即 1GB，`0` 表示不限制）
- `MINERU_CENTER_TASK_RETENTION_SECONDS`：终态任务产物磁盘保留秒数（默认 `86400` 即 24 小时，`0` 表示不自动清理）
- `MINERU_CENTER_TASK_CLEANUP_INTERVAL_SECONDS`：过期产物清理扫描间隔秒数（默认 `300`）

### 配置接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/config` | 获取当前配置 |
| PATCH | `/api/config` | 更新配置（热更新） |

### 统计接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/stats` | 获取队列、任务和实例统计快照（前端自适应轮询） |

## 配置项说明

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `task_timeout` | 300 | 任务执行超时时间（秒） |
| `queue_timeout` | 600 | 排队超时时间（秒） |
| `max_queue_size` | 100 | 最大队列长度 |
| `enable_priority` | true | 是否启用优先级调度 |
| `max_retries` | 3 | 最大重试次数 |
| `retry_delay` | 5 | 重试间隔（秒） |
| `health_check_interval` | 30 | 健康检查间隔（秒） |
| `instance_timeout` | 10 | 实例请求超时（秒） |
| `schedule_strategy` | least_loaded | 节点分发策略（`least_loaded` / `fill_first` / `round_robin`） |
| `max_upload_bytes` | 1073741824 | 单任务上传大小限制（字节，默认 1GB，`0` 为不限制，支持热更新） |
| `task_retention_seconds` | 86400 | 终态任务产物保留秒数（默认 24 小时，`0` 关闭自动清理，支持热更新） |
| `task_cleanup_interval_seconds` | 300 | 过期产物清理检查间隔（秒，最小 10，支持热更新） |

## 使用示例

### 官方异步提交与轮询（推荐）
```bash
curl -X POST http://localhost:8000/tasks \
  -F "files=@sample.pdf" \
  -F "backend=auto"
```

### 提交管理中心 JSON 任务
```bash
curl -X POST http://localhost:8000/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"async": true, "priority": 8, "payload": {"file_name": "sample.pdf", "file_base64": "<base64>"}}'
```

### 添加 MinerU 实例
```bash
curl -X POST http://localhost:8000/api/instances \
  -H "Content-Type: application/json" \
  -d '{"name": "MinerU-1", "url": "http://localhost:8080"}'
```

### 更新配置
```bash
curl -X PATCH http://localhost:8000/api/config \
  -H "Content-Type: application/json" \
  -d '{"max_retries": 5, "task_timeout": 600}'
```

## 界面说明

界面支持中英文切换，默认显示中文。点击右上角的语言按钮可以切换语言。

## 许可证

MIT
