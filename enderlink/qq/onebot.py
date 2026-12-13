"""OneBot v11 WebSocket adapter (supports reverse_ws and forward_ws)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import websockets
from websockets.asyncio.client import ClientConnection as WSClientConnection, connect as ws_connect
from websockets.asyncio.server import Server, ServerConnection, serve as ws_serve
from websockets.exceptions import WebSocketException
from websockets.protocol import State

from enderlink.config import OneBotConfig
from enderlink.logger import get_quiet_ws_logger
from enderlink.models import AdapterStatus, ChatMessage
from enderlink.qq.base import BaseQQAdapter
from enderlink.qq.cq_parser import parse_onebot_message

logger = logging.getLogger("enderlink.qq.onebot")


class OneBotV11Adapter(BaseQQAdapter):
    """QQ adapter communicating over OneBot v11 WebSocket (reverse or forward)."""

    def __init__(self, config: OneBotConfig) -> None:
        super().__init__()
        self.config = config
        self._server: Server | None = None
        self._active_ws: ServerConnection | WSClientConnection | None = None
        self._send_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._worker_task: asyncio.Task[Any] | None = None
        self.bound_port: int | None = None
        self._allowed_groups = {str(g) for g in config.group_ids}
        self._allowed_users = {str(u) for u in config.user_ids}

    async def start(self) -> None:
        """Start reverse WS server or forward WS client loop."""
        self._stop_event.clear()
        if self.config.mode == "reverse_ws":
            self._server = await ws_serve(
                self._handle_reverse_ws,
                self.config.host,
                self.config.port,
                logger=get_quiet_ws_logger(),
            )
            sockets = self._server.sockets
            self.bound_port = sockets[0].getsockname()[1] if sockets else self.config.port
            logger.info(
                "OneBot v11 反向 WS 服务端已启动: ws://%s:%s%s",
                self.config.host,
                self.bound_port,
                self.config.path,
            )
        else:
            self._worker_task = asyncio.create_task(self._forward_ws_loop())
            logger.info("OneBot v11 正向 WS 客户端已启动: %s", self.config.ws_url)

    async def stop(self) -> None:
        """Stop OneBot v11 server/client and close active WebSocket."""
        self._stop_event.set()
        if self._worker_task is not None:
            self._worker_task.cancel()
            await asyncio.gather(self._worker_task, return_exceptions=True)
            self._worker_task = None

        if self._active_ws is not None:
            try:
                await self._active_ws.close(1000, "Adapter stopping")
            except Exception:
                pass
            self._active_ws = None

        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        logger.info("OneBot v11 适配器已停止")

    def _check_reverse_request(self, ws: ServerConnection) -> tuple[bool, str]:
        """Validate path and access_token for incoming reverse WS connections."""
        req = getattr(ws, "request", None)
        raw_path = getattr(req, "path", "/") if req is not None else "/"
        parsed = urlparse(raw_path)

        expected_path = (self.config.path or "/").rstrip("/") or "/"
        actual_path = (parsed.path or "/").rstrip("/") or "/"
        if self.config.path and actual_path != expected_path:
            return False, f"Invalid path: {actual_path}"

        token = self.config.access_token
        if token:
            headers = getattr(req, "headers", {}) if req is not None else {}
            auth_header = headers.get("Authorization", "")
            query_tokens = parse_qs(parsed.query).get("access_token", [])
            bearer_ok = auth_header == f"Bearer {token}"
            query_ok = token in query_tokens
            if not (bearer_ok or query_ok):
                return False, "Unauthorized access_token"

        return True, ""

    async def _handle_reverse_ws(self, ws: ServerConnection) -> None:
        """Handle an incoming OneBot v11 reverse WebSocket client."""
        ok, reason = self._check_reverse_request(ws)
        if not ok:
            logger.warning("拒绝非法 OneBot 反向 WS 连接: %s", reason)
            await ws.close(1008, reason)
            return

        remote = ws.remote_address[0] if ws.remote_address else "unknown"
        logger.info("OneBot v11 客户端已接入: %s", remote)
        self._active_ws = ws
        try:
            await self._read_loop(ws)
        except WebSocketException:
            pass
        finally:
            if self._active_ws is ws:
                self._active_ws = None
            logger.info("OneBot v11 客户端已断开: %s", remote)

    async def _forward_ws_loop(self) -> None:
        """Maintain persistent forward WebSocket connection with automatic reconnect."""
        headers: dict[str, str] = {}
        if self.config.access_token:
            headers["Authorization"] = f"Bearer {self.config.access_token}"

        while not self._stop_event.is_set():
            try:
                async with ws_connect(
                    self.config.ws_url,
                    additional_headers=headers or None,
                ) as ws:
                    self._active_ws = ws
                    logger.info("OneBot v11 正向 WS 已连接: %s", self.config.ws_url)
                    await self._read_loop(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("OneBot v11 正向 WS 连接断开/失败: %s", exc)
            finally:
                self._active_ws = None

            if not self._stop_event.is_set():
                await asyncio.sleep(self.config.reconnect_delay)

    async def _read_loop(self, ws: ServerConnection | WSClientConnection) -> None:
        """Read and dispatch OneBot v11 JSON events."""
        async for raw_msg in ws:
            try:
                text = raw_msg.decode("utf-8") if isinstance(raw_msg, bytes) else str(raw_msg)
                data = json.loads(text)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue

            # Action response packet
            if "retcode" in data and "post_type" not in data:
                if data.get("retcode") != 0:
                    logger.warning("OneBot API 调用返回异常: %s", data)
                continue

            if data.get("post_type") != "message":
                continue

            msg_type = data.get("message_type")
            if msg_type == "group":
                await self._handle_group_message(data)
            elif msg_type == "private":
                await self._handle_private_message(data)

    @staticmethod
    def _extract_sender_and_content(data: dict[str, Any]) -> tuple[str, str] | None:
        """Extract sender display name and parsed text, filtering self echoes and empty messages."""
        user_id = data.get("user_id")
        self_id = data.get("self_id")
        if self_id is not None and str(user_id) == str(self_id):
            return None

        sender_info = data.get("sender") or {}
        sender_name = (
            str(sender_info.get("card") or "").strip()
            or str(sender_info.get("nickname") or "").strip()
            or str(user_id or "QQ用户")
        )

        raw_content = data.get("message")
        if raw_content is None:
            raw_content = data.get("raw_message")
        content = parse_onebot_message(raw_content)
        if not content:
            return None
        return sender_name, content

    async def _handle_group_message(self, data: dict[str, Any]) -> None:
        """Filter and emit an OneBot group message event."""
        group_id = data.get("group_id")
        if group_id is None:
            return
        group_str = str(group_id)

        if self._allowed_groups:
            if group_str not in self._allowed_groups:
                return
        elif self._allowed_users:
            return

        extracted = self._extract_sender_and_content(data)
        if extracted is None:
            return
        sender_name, content = extracted

        await self._emit_message(
            ChatMessage(
                source="qq",
                sender=sender_name,
                content=content,
                chat_type="group",
                group_id=group_str,
                user_id=str(data.get("user_id")) if data.get("user_id") is not None else None,
                raw=data,
            )
        )

    async def _handle_private_message(self, data: dict[str, Any]) -> None:
        """Filter and emit an OneBot private message event."""
        user_id = data.get("user_id")
        if user_id is None:
            return
        user_str = str(user_id)

        if self._allowed_users:
            if user_str not in self._allowed_users:
                return
        elif self._allowed_groups:
            return

        extracted = self._extract_sender_and_content(data)
        if extracted is None:
            return
        sender_name, content = extracted

        await self._emit_message(
            ChatMessage(
                source="qq",
                sender=sender_name,
                content=content,
                chat_type="private",
                user_id=user_str,
                raw=data,
            )
        )

    async def _send_action_to_targets(
        self,
        action: str,
        id_field: str,
        targets: list[str],
        text: str,
        kind_label: str,
    ) -> bool:
        """Send an OneBot v11 message action to one or more target IDs."""
        ws = self._active_ws
        if ws is None or ws.state != State.OPEN or not targets:
            return False

        sent_any = False
        for tid in targets:
            try:
                tid_value: int | str = int(tid) if tid.isdigit() else tid
                payload = {
                    "action": action,
                    "params": {
                        id_field: tid_value,
                        "message": text,
                    },
                    "echo": str(uuid4()),
                }
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                async with self._send_lock:
                    await ws.send(encoded)
                sent_any = True
            except Exception as exc:
                logger.warning("发送 OneBot %s (%s) 失败: %s", kind_label, tid, exc)
        return sent_any

    async def send_group_message(self, text: str, group_id: str | None = None) -> bool:
        """Send a group message via OneBot v11 send_group_msg WebSocket action."""
        targets = [str(group_id)] if group_id else list(self._allowed_groups)
        return await self._send_action_to_targets(
            action="send_group_msg",
            id_field="group_id",
            targets=targets,
            text=text,
            kind_label="群消息",
        )

    async def send_private_message(self, text: str, user_id: str | None = None) -> bool:
        """Send a private message via OneBot v11 send_private_msg WebSocket action."""
        targets = [str(user_id)] if user_id else list(self._allowed_users)
        return await self._send_action_to_targets(
            action="send_private_msg",
            id_field="user_id",
            targets=targets,
            text=text,
            kind_label="私聊消息",
        )

    def get_status(self) -> AdapterStatus:
        """Return current OneBot v11 connection status."""
        connected = self._active_ws is not None and self._active_ws.state == State.OPEN
        if self.config.mode == "reverse_ws":
            detail = f"反向 WS 端口 {self.bound_port or self.config.port}{self.config.path}"
        else:
            detail = f"正向 WS {self.config.ws_url}"
        return AdapterStatus(
            name="QQ (OneBot v11)",
            connected=connected,
            detail=detail,
        )
