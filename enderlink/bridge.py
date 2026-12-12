"""Core bidirectional message bridge between Minecraft and QQ."""

from __future__ import annotations

import logging
import time

from enderlink.config import BridgeConfig
from enderlink.mc.base import BaseMCAdapter
from enderlink.models import ChatMessage
from enderlink.qq.base import BaseQQAdapter

logger = logging.getLogger("enderlink.bridge")


class EchoGuard:
    """Short-lived fingerprint cache to prevent MC <-> QQ message echo loops."""

    def __init__(self, ttl: float = 10.0) -> None:
        self.ttl = max(0.0, ttl)
        self._entries: dict[str, float] = {}

    def _prune(self, now: float) -> None:
        expired = [k for k, exp in self._entries.items() if exp <= now]
        for k in expired:
            del self._entries[k]

    def record(self, text: str) -> None:
        """Record a formatted text sent to MC."""
        if self.ttl <= 0 or not text:
            return
        now = time.monotonic()
        self._prune(now)
        self._entries[text.strip()] = now + self.ttl

    def is_echo(self, text: str) -> bool:
        """Return True if text matches a recently forwarded message within TTL."""
        if self.ttl <= 0 or not text:
            return False
        now = time.monotonic()
        self._prune(now)
        return text.strip() in self._entries


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}h {minutes}m {secs}s"


class EnderLinkBridge:
    """Coordinates bidirectional chat forwarding and built-in QQ commands."""

    def __init__(
        self,
        mc_adapter: BaseMCAdapter,
        qq_adapter: BaseQQAdapter,
        config: BridgeConfig,
    ) -> None:
        self.mc_adapter = mc_adapter
        self.qq_adapter = qq_adapter
        self.config = config
        self._echo_guard = EchoGuard(ttl=config.echo_guard_ttl)

        self.start_time = time.monotonic()
        self.mc_to_qq_count = 0
        self.qq_to_mc_count = 0

        self.mc_adapter.set_message_handler(self.on_mc_message)
        self.qq_adapter.set_message_handler(self.on_qq_message)

    async def start(self) -> None:
        """Start both MC and QQ adapters."""
        self.start_time = time.monotonic()
        await self.mc_adapter.start()
        await self.qq_adapter.start()
        logger.info("EnderLink 互通桥接已就绪")

    async def stop(self) -> None:
        """Stop both QQ and MC adapters gracefully."""
        await self.qq_adapter.stop()
        await self.mc_adapter.stop()
        logger.info("EnderLink 互通桥接已停止")

    def _is_ignored(self, content: str) -> bool:
        return any(content.startswith(prefix) for prefix in self.config.ignore_prefixes if prefix)

    def _truncate(self, content: str) -> str:
        limit = self.config.max_message_length
        if limit > 0 and len(content) > limit:
            return content[:limit] + "..."
        return content

    async def on_mc_message(self, msg: ChatMessage) -> None:
        """Handle an incoming chat message from Minecraft and forward to QQ."""
        content = msg.content.strip()
        if not content or self._is_ignored(content):
            return
        if self._echo_guard.is_echo(content):
            logger.debug("拦截疑似回环消息 (MC): %s", content)
            return

        text = self._truncate(content)
        formatted = self.config.mc_to_qq_format.format(sender=msg.sender, message=text)
        sent = await self.qq_adapter.broadcast(formatted)
        if sent:
            self.mc_to_qq_count += 1
            logger.info("[MC -> QQ] %s: %s", msg.sender, text)
        else:
            logger.debug("MC -> QQ 发送未成功（QQ 端可能尚未连接）")

    async def on_qq_message(self, msg: ChatMessage) -> None:
        """Handle an incoming QQ group message: execute built-in commands or forward to MC."""
        content = msg.content.strip()
        if not content:
            return

        prefix = self.config.command_prefix
        if prefix and content.startswith(prefix):
            cmd_body = content[len(prefix) :].strip()
            cmd_name = cmd_body.split()[0].lower() if cmd_body else ""
            if cmd_name in ("list", "status", "help"):
                reply = await self._handle_command(cmd_name)
                await self.qq_adapter.reply(msg, reply)
                return

        if self._is_ignored(content):
            return

        text = self._truncate(content)
        formatted = self.config.qq_to_mc_format.format(sender=msg.sender, message=text)
        self._echo_guard.record(formatted)

        sent = await self.mc_adapter.send_message(formatted)
        if sent:
            self.qq_to_mc_count += 1
            logger.info("[QQ -> MC] %s: %s", msg.sender, text)
        else:
            logger.debug("QQ -> MC 发送未成功（MC 端可能尚未连接）")

    async def _handle_command(self, cmd_name: str) -> str:
        """Execute a built-in QQ group command and return the reply string."""
        prefix = self.config.command_prefix
        if cmd_name == "list":
            res = await self.mc_adapter.get_players()
            if res.note and res.online == 0 and not res.players:
                return f"[EnderLink] {res.note}"
            cap = f"/{res.max_players}" if res.max_players is not None else ""
            if res.players:
                names = ", ".join(res.players)
                return f"[EnderLink] 在线玩家 ({res.online}{cap}): {names}"
            return f"[EnderLink] 当前在线人数: {res.online}{cap}"

        if cmd_name == "status":
            mc_status = self.mc_adapter.get_status()
            qq_status = self.qq_adapter.get_status()
            uptime = _format_uptime(time.monotonic() - self.start_time)
            mc_state = "已连接" if mc_status.connected else "未连接"
            qq_state = "已连接" if qq_status.connected else "未连接"
            return (
                f"[EnderLink 状态]\n"
                f"运行时长: {uptime}\n"
                f"MC ({mc_status.name}): {mc_state} ({mc_status.detail})\n"
                f"QQ ({qq_status.name}): {qq_state} ({qq_status.detail})\n"
                f"转发统计: MC->QQ {self.mc_to_qq_count} 条 | QQ->MC {self.qq_to_mc_count} 条"
            )

        return (
            f"[EnderLink 指令帮助]\n"
            f"{prefix}list - 查看 MC 在线玩家\n"
            f"{prefix}status - 查看桥接运行状态\n"
            f"{prefix}help - 显示本帮助信息"
        )
