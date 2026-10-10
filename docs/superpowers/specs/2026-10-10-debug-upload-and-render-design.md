# 文件调试页：上传解析 + 详细结果渲染

- 日期：2026-10-10
- 状态：已评审，待实现

## 1. 背景与目标

MinerU Center 目前前端只有监控面板，无法直接在页面上上传文件、触发解析并查看结果，调试时只能靠 `test_task.py` 或 curl。本设计新增一个「文件调试」整页视图：

- 直接上传 PDF，可配置常用解析参数；
- 异步提交 + 轮询，显示排队/运行/完成状态；
- 完成后详细渲染结果：Markdown 预览、图片画廊、PDF + bbox 可视化、原始 JSON；
- 支持下载原始输出（JSON / Markdown / 单张图片）。

## 2. 关键约束（来自现状调研）

- **结果不入库**：`scheduler._handle_task_success` 只把 `result` 写进内存中的 `Task` 对象，`database.update_task_status` 不持久化 `result`；`GET /api/tasks/{id}` 任务离开 `_running_tasks` 后返回 404。因此"完成后仍可取回完整结果"必须新增独立的结果缓存。
- **MinerU 字段名**：`app/main.py` 的 `/file_parse` 兼容端点给出真实字段：`return_md / return_middle_json / return_images / return_model_output / parse_method / lang_list / backend / start_page_id / end_page_id`，均为字符串 `"true"/"false"`。
- **payload 转发**：`MinerUClient.submit_task` 把 payload 中除 `file_base64`/`file_name` 外的所有键原样作为 multipart form 转发给实例的 `/file_parse`，因此调试端点可自由新增 `return_content_list`、`formula_enable`、`table_enable` 等键；MinerU 侧对未知 form 字段会忽略。
- **bbox 坐标**：`middle_json.pdf_info[]` 含 `page_idx`、`page_size: [w, h]`（页面坐标系）与各 block 的 `bbox: [x0,y0,x1,y1]`（该坐标系下的绝对坐标）。content_list 的 bbox 是归一化值，不用于叠框。叠框缩放：`scaleX = canvas.width / page_size[0]`、`scaleY = canvas.height / page_size[1]`，对单位差异稳健。
- **前端无路由**：`App.vue` 直接挂 `Dashboard`，用 Pinia 状态驱动对话框，无 vue-router；无 Markdown/PDF 渲染库。
- **DB 剥离**：`database.save_task` 已自动从入库 payload 剔除 `file_base64`。

## 3. 已确认的默认决策

1. 用 Pinia store 的 `currentView` 状态切换视图，**不引入 vue-router**。
2. 包含 **KaTeX** 公式渲染，渲染失败则降级显示原文。
3. v1 **仅支持 PDF**；非 PDF 后续扩展，bbox 标签对非 PDF 隐藏。
4. 下载为 **原始 JSON / Markdown / 单张图片**，**不含 zip 打包**。
5. **不做"指定具体实例"**（需改调度器分发逻辑，属额外范围）；仅暴露 `backend / lang_list / parse_method / formula_enable / table_enable / priority / 页码范围`。

## 4. 后端设计

### 4.1 `app/services/debug_store.py`

有界内存结果缓存，隔离调试结果与生产任务流。

- 结构：`{task_id: {"status": str, "result": dict|None, "error": str|None, "created_at": datetime}}`。
- 容量上限 `MAX_ENTRIES = 10`，超出按 `created_at` 淘汰最旧。
- TTL `TTL_SECONDS = 1800`（30 分钟），读取/写入时惰性清理过期项。
- 接口：`put(task_id, status, result=None, error=None)`、`get(task_id) -> dict|None`、（测试用）`clear()`。

### 4.2 `app/api/debug.py`（`prefix="/api/debug"`, tags=["debug"]）

依赖注入复用 `tasks.py` 的 `get_queue_manager / get_scheduler / get_config`。

- `POST /tasks`（multipart/form-data）
  - 入参：`file: UploadFile`；表单：`backend="auto"`、`lang_list="ch"`、`parse_method="auto"`、`formula_enable="true"`、`table_enable="true"`、`priority=5`、`start_page_id="0"`、`end_page_id="99999"`。
  - 校验：文件大小 ≤ `MAX_UPLOAD_BYTES`（50MB），超限返回 413；`queue.size() >= cfg.max_queue_size` 返回 429。
  - 读取文件 → base64 编码（`asyncio.to_thread`）→ 构造 payload，强制加入 `return_md/return_middle_json/return_content_list/return_images = "true"`、`return_model_output="false"`，并带上表单参数。
  - 创建 `Task`（记录 `request_url=get_client_ip`），`database.save_task`（自动剥离 base64）。
  - `scheduler.pre_register_task_future(task.id)` → 启动捕获协程 `asyncio.create_task(_capture(task.id))`：`t = await scheduler.wait_for_task(task.id)`，据 `t.status` 写入 `debug_store`（COMPLETED 存 result，其余存 error）。
  - `queue.enqueue(task)` → 返回 `{task_id, status, position}`。
  - 顺序要点：先 `pre_register_task_future` 与启动捕获协程，再 `enqueue`，避免任务先于捕获完成的竞态。
- `GET /tasks/{task_id}`
  - 解析顺序：`debug_store.get` 命中（终态）→ 返回 `{status, result, error}`；否则 `scheduler.get_running_task` → `{status:"running"}`；否则 `queue.get` → `{status:"pending", position:get_position}`；否则 404。
  - 统一返回：`{task_id, status, position, result, error}`。

### 4.3 `app/main.py`

注册 `debug_router`（与现有 router 并列）。

## 5. 前端设计

### 5.1 视图切换

- store 新增 `currentView: ref('dashboard')` 与 `setView(v)`。
- `App.vue`：`<Dashboard v-if="currentView==='dashboard'"/>` 否则 `<DebugView/>`。
- 两视图顶栏各自带切换按钮（监控面板 ⇄ 文件调试），沿用 `.clay-header` 风格。

### 5.2 新增文件

- `ui/src/views/DebugView.vue`：整页布局（顶栏 + 左侧上传/参数 + 右侧结果区）。
- `ui/src/components/debug/UploadPanel.vue`：拖拽/点击上传、参数表单、提交按钮、上传进度与任务状态（排队位置/运行中/失败重试）。
- `ui/src/components/debug/MarkdownPreview.vue`
- `ui/src/components/debug/ImageGallery.vue`
- `ui/src/components/debug/BboxViewer.vue`
- `ui/src/components/debug/JsonViewer.vue`（递归可折叠树）
- `ui/src/utils/debug.js`：纯函数（bbox 缩放、Markdown 图片 src 改写、参数 payload 构造、文件大小校验），便于单测。
- `ui/src/api/index.js`：新增 `debugApi.create(formData, {onUploadProgress})`（独立 axios 实例，超时 ~10min）与 `debugApi.get(taskId)`。
- i18n：`ui/src/i18n/zh.js`、`en.js` 补 `debug.*`。

### 5.3 新增依赖

- `markdown-it`：正文/表格（启用 `html:true` 渲染 HTML 表格）。
- `katex` + markdown-it 公式插件：行内/块级公式；渲染异常时降级显示原始 `$...$`。
- `pdfjs-dist`：渲染上传的原始 PDF 页面（配置 vite 的 worker 引入）。

## 6. 结果渲染（标签页）与下载

- **Markdown 预览**：渲染 `result.results[name].md_content`；图片 `src` 从 `images/xxx.jpg`（或 `xxx.jpg`）改写为 `images` 字典中的 base64 data URI；公式走 KaTeX。
- **图片画廊**：展示 `images` 字典内图/表裁剪图，支持单张下载。
- **PDF + Bbox**：pdf.js 渲染前端持有的原始 PDF File，逐页叠加 `middle_json` bbox 层（按 `page_size` 缩放），按 block `type`（text/title/table/image/equation）配色 + 图例 + 翻页；悬停显示类型。
- **原始 JSON**：`JsonViewer` 可折叠查看完整返回。
- **下载**：原始 JSON（`<name>.result.json`）、Markdown（`<name>.md`）、单张图片。

> 返回结构按 MinerU `/file_parse` 的 `{"results": {"<file_stem>": {md_content, content_list, middle_json, images, ...}}}` 适配；实现时对单文件取第一个 result 条目，并对字段缺失做容错（任一字段缺失时隐藏对应标签页）。

## 7. 错误处理与边界

- v1 仅接受 `.pdf`（前端 accept + 后端类型校验）；非 PDF 的 bbox 标签隐藏。
- 文件大小上限 50MB，前后端均校验，超限明确提示。
- 队列满(429)、解析失败/超时、无空闲实例（任务长期 pending 时给"等待空闲实例"提示）均有可读反馈，并可重新提交。
- 轮询：自适应间隔（pending/running 约 1.5s），终态停止；组件卸载清定时器；总等待受 `task_timeout + queue_timeout` 约束，超时给提示。
- 内存：`debug_store` 容量 + TTL 双重约束，防止大结果（含图片 base64）堆积。

## 8. 测试

- 后端 `tests/test_debug_api.py`（FastAPI TestClient + monkeypatch）：
  - 提交 → 轮询 → 完成取回完整 result（mock `scheduler.wait_for_task` / 伪实例）；
  - 队列满返回 429；超大文件 413；未知 task_id 返回 404；
  - `debug_store` 容量淘汰与 TTL 过期。
- 前端 `ui/tests/debug.test.js`（`node --test`）：
  - bbox 缩放映射正确；
  - Markdown 图片 src 改写（`images/x.jpg` → data URI，缺失时保留原值）；
  - 参数 payload 构造（含强制 `return_*` 字段）；
  - 文件大小/类型校验。

## 9. 不在本次范围

- 指定具体实例分发（需改调度器）。
- 非 PDF 格式（图片 / Office 文档）的调试与可视化。
- 下载 zip 打包（需 jszip）。
- 调试历史持久化（结果仅缓存于内存，重启丢失）。
