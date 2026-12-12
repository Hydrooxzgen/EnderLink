"""QQ adapters for OneBot v11 and QQ Official Bot API."""

from enderlink.qq.base import BaseQQAdapter
from enderlink.qq.official import OfficialQQAdapter
from enderlink.qq.onebot import OneBotV11Adapter

__all__ = ["BaseQQAdapter", "OneBotV11Adapter", "OfficialQQAdapter"]
