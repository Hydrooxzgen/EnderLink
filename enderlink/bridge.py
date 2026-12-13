"""Core bidirectional message bridge between Minecraft and QQ."""

from __future__ import annotations

import logging
import time

from enderlink.config import BridgeConfig
from enderlink.mc.base import BaseMCAdapter
from enderlink.models import ChatMessage
from enderlink.nicknames import NicknameStore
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
        nickname_store: NicknameStore | None = None,
    ) -> None:
        self.mc_adapter = mc_adapter
        self.qq_adapter = qq_adapter
        self.config = config
        self.nickname_store = nickname_store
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
            logger.warning("MC -> QQ 未送达（收到 %s 的消息，但 QQ 无可用目标或被动回复窗口已过期）", msg.sender)

    async def on_qq_message(self, msg: ChatMessage) -> None:
        """Handle an incoming QQ group message: execute built-in commands or forward to MC."""
        content = msg.content.strip()
        if not content:
            return

        prefix = self.config.command_prefix
        if prefix and content.startswith(prefix):
            cmd_body = content[len(prefix) :].strip()
            cmd_name = cmd_body.split()[0].lower() if cmd_body else ""
            if cmd_name == "nick":
                arg = cmd_body[len(cmd_name) :].strip()
                reply = self._handle_nick_command(msg, arg)
                await self.qq_adapter.reply(msg, reply)
                return
            if cmd_name in ("list", "status", "help"):
                reply = await self._handle_command(cmd_name)
                await self.qq_adapter.reply(msg, reply)
                return

        if self._is_ignored(content):
            return

        display_sender = self._resolve_qq_sender(msg)
        text = self._truncate(content)
        formatted = self.config.qq_to_mc_format.format(sender=display_sender, message=text)
        self._echo_guard.record(formatted)

        sent = await self.mc_adapter.send_message(formatted)
        if sent:
            self.qq_to_mc_count += 1
            logger.info("[QQ -> MC] %s: %s", display_sender, text)
        else:
            logger.warning("QQ -> MC 未送达（MC 端尚未连接或机器人尚未进入世界）")

    def _resolve_qq_sender(self, msg: ChatMessage) -> str:
        if self.nickname_store is not None and msg.user_id:
            bound = self.nickname_store.get(msg.user_id)
            if bound:
                return bound
        return msg.sender

    def _handle_nick_command(self, msg: ChatMessage, arg: str) -> str:
        prefix = self.config.command_prefix
        if not msg.user_id:
            return "[EnderLink] 无法识别你的用户 ID，无法绑定昵称。"
        if self.nickname_store is None:
            return "[EnderLink] 当前未启用昵称持久化存储。"
        if not arg:
            current = self.nickname_store.get(msg.user_id)
            cur_text = current if current else f"未绑定（默认显示: {msg.sender}）"
            return (
                f"[EnderLink] 当前昵称: {cur_text}\n"
                f"绑定/修改: {prefix}nick <新昵称>\n"
                f"清除绑定: {prefix}nick reset"
            )
        if arg.lower() in ("reset", "clear"):
            removed = self.nickname_store.delete(msg.user_id)
            if removed:
                return f"[EnderLink] 已清除自定义昵称，恢复默认显示 ({msg.sender})。"
            return "[EnderLink] 你当前尚未绑定自定义昵称。"
        try:
            saved = self.nickname_store.set(msg.user_id, arg)
        except ValueError as exc:
            return f"[EnderLink] 设置昵称失败: {exc}"
        return f"[EnderLink] 昵称已绑定为: {saved}"

    async def send_system_message(self, text: str) -> tuple[bool, bool]:
        """Broadcast a console system message to both MC and QQ with system_prefix."""
        content = text.strip()
        if not content:
            return False, False

        truncated = self._truncate(content)
        prefix = self.config.system_prefix.strip()
        formatted = f"{prefix} {truncated}".strip() if prefix else truncated

        self._echo_guard.record(formatted)
        mc_ok = await self.mc_adapter.send_message(formatted)
        qq_ok = await self.qq_adapter.broadcast(formatted)
        return mc_ok, qq_ok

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
            f"{prefix}nick <昵称> - 绑定/修改你在游戏中的显示昵称\n"
            f"{prefix}help - 显示本帮助信息"
        )
