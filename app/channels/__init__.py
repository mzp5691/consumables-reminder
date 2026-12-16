"""通道插件包：import 即完成注册（pushplus/wxpusher/wecom_webhook/mock）。"""
from app.channels.base import Channel, SendResult  # noqa: F401
from app.channels.mock import MockChannel  # noqa: F401
from app.channels.pushplus import PushPlusChannel  # noqa: F401
from app.channels.wecom_webhook import WecomWebhookChannel  # noqa: F401
from app.channels.wxpusher import WxpusherChannel  # noqa: F401
