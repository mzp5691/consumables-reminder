"""触发算法包：import 即完成注册（cycle/expiry/stock）。"""
from app.engine.triggers.cycle_trigger import CycleTrigger  # noqa: F401
from app.engine.triggers.expiry_trigger import ExpiryTrigger  # noqa: F401
from app.engine.triggers.stock_trigger import StockTrigger  # noqa: F401
