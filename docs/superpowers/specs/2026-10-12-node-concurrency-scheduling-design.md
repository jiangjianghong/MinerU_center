# 节点并发配置 + 可配置调度策略 设计文档

日期：2026-10-12
状态：已评审待实现

## 背景与问题

当前系统支持配置多个上游节点（`MinerUInstance`），任务由 `Scheduler` 从优先队列取出后分发给节点。
但调度模型是「每节点一次只跑一个任务」：节点有 `IDLE/BUSY` 二元状态和单个 `current_task_id` 指针，
`InstancePool.get_idle_instance()` 简单返回第一个 `IDLE` 节点。没有任何并发上限配置，也没有负载/优先级概念。

实际上单个上游节点本身支持多并发处理。因此需要：
1. 给每个节点加「并发上限」配置，让中心可以同时派多个任务给同一节点。
2. 加可配置的调度策略 + 节点调度优先级，控制任务往哪些节点铺开。

## 配置项

### 全局配置（`CenterConfig`，存 config KV 表）
- `schedule_strategy`：枚举，取值 `least_loaded`（负载优先）/ `fill_first`（填满优先）/ `round_robin`（轮询）。默认 `least_loaded`。

### 节点配置（`MinerUInstance`，持久化到 instances 表）
- `max_concurrency: int`：并发上限，默认 `1`（`ge=1`），向后兼容——现有节点迁移后仍是一次一个。
- `schedule_priority: int`：调度优先级，默认 `0`。数字越大越优先，**允许多个节点相等**。

## 调度策略语义

候选节点 = `enabled` 且状态非 `offline/error/disabled` 且 `在途数 < max_concurrency`。
在候选节点中按所选策略挑一个：

- **负载优先 `least_loaded`**：按占用率 `在途数 / max_concurrency` 升序选最低的；占用率完全相等时，`schedule_priority` 高者优先；仍相等用稳定兜底（节点 `id` 顺序）。
- **填满优先 `fill_first`**：先填 `schedule_priority` 最高的节点；同优先级内选「已有在途数最多但未满」的那个，把它填满再换下一个；仍相等用 `id` 兜底。
- **轮询 `round_robin`**：候选节点按（`schedule_priority` 降序，`id`）排成环，游标依次轮转派发；同优先级内循环。游标状态存在 `InstancePool` 内存中。

## 架构改动

### 在途任务跟踪
`MinerUInstance` 增加 `active_task_ids: set[str]`（运行时状态，不持久化，重启清空）。在途数 = `len(active_task_ids)`。
- 状态语义：`在途=0 → IDLE`；`在途>0 → BUSY`。可用性判断不再看 `BUSY`，而是直接看 `在途数 < max_concurrency`。
- 原先依赖单个 `current_task_id` 的逻辑（删除拦截、改 URL 拦截、超时释放、UI 显示）全部改为基于 `active_task_ids` 集合判断。

### 选节点逻辑
新增纯函数模块 `app/services/scheduling.py`，提供 `select_instance(candidates, strategy, rr_cursor) -> MinerUInstance | None`，不依赖全局状态，便于单测。
`InstancePool` 新增：
- `get_available_instance(strategy)`：筛候选 + 调 `select_instance`，内部维护轮询游标。
- `assign_task(instance_id, task_id)`：加入 `active_task_ids`，更新状态为 BUSY，`total_tasks += 1`。
- `release_task(instance_id, task_id)`：从 `active_task_ids` 移除，空了则置 IDLE。
`get_idle_instance()` 由 `get_available_instance()` 取代。

### 调度主循环
`Scheduler._dispatch_pending_tasks` 改为：只要还有待处理任务且存在有空位的节点，就按策略选节点并派发。
派发后在途数立即 +1，同一 tick 内下一次选择即可看到更新后的负载，天然实现「单节点同时拿多个任务」和按策略铺开。
- `_dispatch_task`：改调 `pool.assign_task(...)`，不再手动设 `current_task_id`。
- `_execute_task` 的 `finally` / `_release_instance`：改调 `pool.release_task(instance_id, task_id)`，按具体 task_id 释放。
- 超时处理 `_handle_task_timeout(task, instance)`：按该 task_id 释放，不影响同节点其他在途任务。

## 持久化

- `instances` 表用幂等 `ALTER TABLE` 新增两列：`max_concurrency`（默认 1）、`schedule_priority`（默认 0），沿用 `database.py:49-59` 现有迁移写法。
- `save_instance` / `update_instance_config` / `load_instances` 带上这两个字段。
- `active_task_ids` 不持久化。
- `schedule_strategy` 存进现有 config KV 表，随 `CenterConfig` 读写。

## API

- `InstanceCreate` / `InstanceUpdate` 增加 `max_concurrency`、`schedule_priority`。
- `InstanceResponse` 增加 `max_concurrency`、`schedule_priority`，并新增派生字段 `active_task_count`（当前在途数）供前端显示。
- `instances.py` 的 `add_instance` / `update_instance` 透传新字段。
- 删除节点 / 改节点 URL 的拦截条件由「`current_task_id` 非空」改为「`active_task_ids` 非空」。
- 全局配置接口暴露并可修改 `schedule_strategy`。

## 前端

- `InstancePanel.vue` 增/改对话框：加「并发上限」「调度优先级」两个数字输入框，常显（不受 `protocol` 影响）。
- 节点卡片 / 列表显示 `在途/上限`（如 `2/4`）。
- 全局设置面板加「调度策略」下拉（三选一）。
- `stores/index.js`、`api/index.js` 透传新字段。
- 补 `i18n/zh.js`、`i18n/en.js` 对应文案。

## 校验与边界

- `max_concurrency`：`ge=1`，设上限 `le=1000` 防误填。
- `schedule_priority`：`ge=0`，默认 0，允许相等。
- 迁移默认值保证旧数据：`max_concurrency=1`、`schedule_priority=0`，行为与现状一致。

## 测试

- `scheduling.select_instance` 单测：三种策略 × 不同优先级 / 容量 / 负载组合，覆盖：优先级相等的兜底、高优先级节点打满后溢出到低优先级、轮询游标推进与回绕、无可用节点返回 None。
- `InstancePool.assign_task` / `release_task` 对在途数与状态的更新。
- 调度循环集成测试：多个待处理任务被派到同一节点直到打满，再按策略铺到其他节点。

## 不在本次范围

- `database.update_instance_stats` 当前定义了但从未被调用，`total_tasks/failed_tasks` 运行时不回写——属已有问题，本次不处理。
- `api_key` 明文存储与返回——已有现状，本次不处理。
