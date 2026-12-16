"""库存型触发算法：当前数量 <= 阈值即命中（即时级别 L0）。"""
from __future__ import annotations

from datetime import date

from app.engine.registry import register_trigger
from app.engine.subject import ReminderSubject
from app.engine.trigger import TriggerHit, level_hit


@register_trigger("stock")
class StockTrigger:
    def evaluate(self, subject: ReminderSubject, rule, today: date) -> list[TriggerHit]:
        stock = subject.metric.get("current_stock")
        threshold = subject.metric.get("low_stock_threshold")
        if stock is None or threshold is None:
            return []
        if float(stock) <= float(threshold):
            # 同一补货轮次（round_anchor 不变）只发一次，补货后数量回升即恢复
            return [level_hit(0, None)]
        return []
