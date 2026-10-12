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

### 任务接口

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/tasks` | 提交任务 |
| GET | `/api/tasks/{task_id}` | 获取任务状态/结果 |
| GET | `/api/tasks` | 获取任务列表 |
| DELETE | `/api/tasks/{task_id}` | 取消任务 |

**提交任务请求体：**
```json
{
  "async": false,
  "priority": 5,
  "payload": {
    "file_url": "...",
    "options": {}
  }
}
```

### 调试接口

页面「文件调试」功能使用，支持直接上传文件、异步解析并轮询结果（含完整原始输出，用于前端详细渲染）。

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/debug/tasks` | 上传文件（multipart）提交调试解析，返回 `task_id` 与排队位置 |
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

实例请求体除 `name`/`url` 外，支持上游协议相关字段 `protocol`/`api_key`/`model`/`poll_interval`（详见下文「上游调用协议」）。

### 上游调用协议（实例级）

实例新增 `protocol` 字段：
- `file_parse`（默认）：同步调用上游 `/file_parse`。
- `async_gateway`：异步网关（提交→轮询→取结果），适配第三方网关（如 token.ai-hf.cn）。
  需同时配置 `api_key`（Bearer Token）、`model`（如 `Mineru-3.4.5-SS`）、`poll_interval`（轮询间隔秒，默认 3）。

下游调用方式不变：
- 同步请求（`async=false`）阻塞返回统一信封（含 `results`）。
- 异步请求（`async=true`）立即返回 `task_id` 与 `status_url`/`result_url`，
  通过 `GET /tasks/{task_id}` 查状态、`GET /tasks/{task_id}/result` 取结果。

统一响应信封字段：`task_id`、`status`（pending/processing/completed/failed）、`backend`、`version`、
`file_names`、`created_at`/`started_at`/`completed_at`、`error`、`status_url`、`result_url`、`results`。

注意：`async_gateway` 下整个「排队+解析」受 `task_timeout` 约束，通常需调大该配置。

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

## 使用示例

### 提交同步任务
```bash
curl -X POST http://localhost:8000/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"payload": {"file_url": "test.pdf"}}'
```

### 提交异步任务
```bash
curl -X POST http://localhost:8000/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"async": true, "priority": 8, "payload": {"file_url": "test.pdf"}}'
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
