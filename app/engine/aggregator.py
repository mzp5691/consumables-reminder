"""聚合器：命中数超阈值时合并推送，但每条对象仍独立留痕。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DispatchEntry:
    """一次发送计划：一条消息内容 + 其覆盖的 notification 行（逐条留痕）。"""

    content: str
    rows: list = field(default_factory=list)  # list[Notification]


def should_aggregate(hit_count: int, aggregate_threshold: int) -> bool:
    """threshold=0 表示不聚合；命中数 >= 阈值时聚合。"""
    return aggregate_threshold > 0 and hit_count >= aggregate_threshold


def build_batch_ref(scan_run_id: int, seq: int) -> str:
    """聚合组标识（batch_ref 列长度 40）。"""
    return f"agg_{scan_run_id}_{seq}"
