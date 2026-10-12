# app/services/scheduling.py
"""Pure node-selection logic for the scheduler.

candidates 必须由调用方预先过滤为「有空位」(len(active_task_ids) < max_concurrency)
且可用（enabled、非 offline/error/disabled）的节点。
"""
from ..models.instance import MinerUInstance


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
