"""Minecraft Bedrock Edition WebSocket server adapter (referenced from EnderBridge)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any
from uuid import uuid4

import websockets
from websockets.asyncio.server import Server, ServerConnection, serve as ws_serve
from websockets.exceptions import WebSocketException
from websockets.protocol import State

from enderlink.config import BEConfig
from enderlink.logger import get_quiet_ws_logger
from enderlink.mc.base import BaseMCAdapter
from enderlink.models import AdapterStatus, ChatMessage, PlayerListResult

logger = logging.getLogger("enderlink.mc.be")

# MCBE WebSocket rejects or disconnects on command strings exceeding 461 UTF-8 bytes
_MAX_COMMAND_BYTES = 461
_MC_WS_COMMAND_VERSION = 17104896


def split_by_bytes(text: str, max_bytes: int) -> list[str]:
    """Split text into chunks whose UTF-8 encoded length does not exceed max_bytes."""
    if not text:
        return []
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    result: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = start + 1
        while end <= length and len(text[start:end].encode("utf-8")) <= max_bytes:
            end += 1
        if end - 1 <= start:
            end = start + 2
        cut = min(end - 1, length)
        # Avoid splitting surrogate pairs if any exist in Python strings
        if cut > start and 0xD800 <= ord(text[cut - 1]) <= 0xDBFF:
            cut -= 1
        if cut <= start:
            cut = start + 1
        result.append(text[start:cut])
        start = cut
    return result


def parse_list_output(text: str, fallback_players: Any = None) -> PlayerListResult:
    """Parse MCBE /list statusMessage (English or Chinese) into a PlayerListResult."""
    online = 0
    max_players: int | None = None
    players: list[str] = []

    if text:
        # English: "There are 2 of a max of 20 players online: Player1, Player2"
        m_en = re.search(
            r"There are\s+(\d+)\s+of a max of\s+(\d+)\s+players?\s+online:\s*(.*)$",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        # Chinese: "目前有 1/8 个玩家在线：\nPlayer1"
        m_zh = re.search(
            r"目前有\s*(\d+)\s*/\s*(\d+)\s*个玩家在线[：:]\s*(.*)$",
            text,
            re.DOTALL,
        )
        names_raw = ""
        if m_en:
            online = int(m_en.group(1))
            max_players = int(m_en.group(2))
            names_raw = m_en.group(3).strip()
        elif m_zh:
            online = int(m_zh.group(1))
            max_players = int(m_zh.group(2))
            names_raw = m_zh.group(3).strip()
        else:
            m_generic = re.search(r"(?:players? online|玩家在线)[：:]\s*(.+)$", text, re.IGNORECASE | re.DOTALL)
            if m_generic:
                names_raw = m_generic.group(1).strip()

        if names_raw:
            players = [n.strip() for n in re.split(r"[,，\r\n]+", names_raw) if n.strip()]
            if online == 0:
                online = len(players)

    if not players and fallback_players:
        if isinstance(fallback_players, str):
            players = [n.strip() for n in re.split(r"[,，\r\n]+", fallback_players) if n.strip()]
        elif isinstance(fallback_players, list):
            players = [str(n).strip() for n in fallback_players if str(n).strip()]
        if online == 0:
            online = len(players)

    return PlayerListResult(online=online, max_players=max_players, players=players)


class BEClientConnection:
    """Wraps a single MCBE WebSocket client connection."""

    def __init__(self, ws: ServerConnection) -> None:
        self.ws = ws
        self.id = str(uuid4())
        self.remote_ip = ws.remote_address[0] if ws.remote_address else "unknown"
        self.initialized = False
        self._send_lock = asyncio.Lock()
        self._command_futures: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._subscribed_events: set[str] = set()

    @property
    def is_open(self) -> bool:
        return self.ws.state == State.OPEN

    async def send_json(self, payload: dict[str, Any]) -> None:
        """Serialize and send a JSON packet safely under lock."""
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        async with self._send_lock:
            await self.ws.send(text)

    async def subscribe(self, event_name: str) -> None:
        """Subscribe to an MCBE game event."""
        if event_name in self._subscribed_events or not self.is_open:
            return
        self._subscribed_events.add(event_name)
        packet = {
            "body": {"eventName": event_name},
            "header": {
                "requestId": str(uuid4()),
                "messagePurpose": "subscribe",
                "version": 1,
                "messageType": "commandRequest",
            },
        }
        await self.send_json(packet)

    async def send_command(self, command: str, request_id: str | None = None) -> str:
        """Send a commandRequest packet without waiting for response."""
        if not self.is_open:
            raise ConnectionError("MCBE WebSocket 未连接")
        if len(command.encode("utf-8")) > _MAX_COMMAND_BYTES:
            raise ValueError(f"MCBE 命令长度超过 {_MAX_COMMAND_BYTES} 字节限制")
        req_id = request_id or str(uuid4())
        packet = {
            "body": {
                "origin": {"type": "player"},
                "commandLine": command,
                "version": _MC_WS_COMMAND_VERSION,
            },
            "header": {
                "requestId": req_id,
                "messagePurpose": "commandRequest",
                "version": 1,
                "messageType": "commandRequest",
            },
        }
        await self.send_json(packet)
        return req_id

    async def run_command(self, command: str, timeout: float = 10.0) -> dict[str, Any]:
        """Send a command and await its commandResponse packet."""
        req_id = str(uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._command_futures[req_id] = fut
        try:
            await self.send_command(command, request_id=req_id)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._command_futures.pop(req_id, None)

    async def send_chat(self, text: str, send_mode: str = "me") -> None:
        """Send chat text into MCBE, safely splitting chunks to stay under packet byte limits."""
        clean = text.replace("\r", " ").replace("\n", " ").strip()
        if not clean:
            return

        if send_mode == "tellraw":
            # Reserve enough margin for tellraw JSON wrapper & escaping
            for chunk in split_by_bytes(clean, 360):
                cmd = self._build_tellraw_command(chunk)
                # Shrink further if JSON escaping inflated byte length
                if len(cmd.encode("utf-8")) > _MAX_COMMAND_BYTES:
                    for sub in split_by_bytes(chunk, 180):
                        await self.send_command(self._build_tellraw_command(sub))
                else:
                    await self.send_command(cmd)
        else:
            # Prefix with §r so leading '[' / '{' / '@' does not trigger MCBE /me syntax errors
            for chunk in split_by_bytes(clean, 417):
                safe_chunk = chunk if chunk.startswith("§") else f"§r{chunk}"
                await self.send_command(f"me {safe_chunk}")

    @staticmethod
    def _build_tellraw_command(text: str) -> str:
        payload = json.dumps({"rawtext": [{"text": text}]}, ensure_ascii=False, separators=(",", ":"))
        return f"tellraw @a {payload}"

    def resolve_command_response(self, data: dict[str, Any]) -> bool:
        """Resolve pending Future for a commandResponse packet. Returns True if matched."""
        req_id = data.get("header", {}).get("requestId")
        if not req_id:
            return False
        fut = self._command_futures.get(req_id)
        if fut is not None and not fut.done():
            fut.set_result(data)
            return True
        return False

    def cancel_pending(self) -> None:
        """Cancel all pending command futures on disconnect."""
        for fut in self._command_futures.values():
            if not fut.done():
                fut.cancel()
        self._command_futures.clear()


class MCBEAdapter(BaseMCAdapter):
    """WebSocket server adapter for Minecraft Bedrock Edition."""

    def __init__(self, config: BEConfig) -> None:
        super().__init__()
        self.config = config
        self._server: Server | None = None
        self._connections: set[BEClientConnection] = set()
        self._primary: BEClientConnection | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.bound_port: int | None = None

    async def start(self) -> None:
        """Start the MCBE WebSocket server."""
        self._server = await ws_serve(
            self._handle_connection,
            self.config.host,
            self.config.port,
            logger=get_quiet_ws_logger(),
        )
        sockets = self._server.sockets
        if sockets:
            self.bound_port = sockets[0].getsockname()[1]
        else:
            self.bound_port = self.config.port
        logger.info("MCBE WebSocket 服务端已启动: ws://%s:%s", self.config.host, self.bound_port)

    async def stop(self) -> None:
        """Gracefully close connected MCBE clients and stop the WebSocket server."""
        for conn in list(self._connections):
            if conn.is_open:
                try:
                    await asyncio.wait_for(conn.run_command("closewebsocket", timeout=1.5), timeout=1.5)
                except Exception:
                    pass
                try:
                    await conn.ws.close(1000, "Server shutting down")
                except Exception:
                    pass
            conn.cancel_pending()

        self._connections.clear()
        self._primary = None

        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        logger.info("MCBE WebSocket 服务端已停止")

    async def _handle_connection(self, ws: ServerConnection) -> None:
        """Handle an incoming MCBE WebSocket client lifecycle."""
        conn = BEClientConnection(ws)
        self._connections.add(conn)
        logger.info("MCBE 客户端已接入: %s (当前连接数: %d)", conn.remote_ip, len(self._connections))

        msg_task = asyncio.create_task(self._message_loop(conn))
        self._tasks.add(msg_task)
        msg_task.add_done_callback(self._tasks.discard)

        try:
            # Delay initialization to let MCBE finish its internal WS handshake
            await asyncio.sleep(self.config.handshake_delay)
            if not conn.is_open:
                return

            if self._primary is None:
                self._primary = conn

            await conn.subscribe("PlayerMessage")
            conn.initialized = True

            if self.config.notify_on_connect:
                try:
                    await conn.send_chat(f"[{self.config.server_name}] 已连接 QQ 互通服务", send_mode="me")
                except Exception:
                    pass

            await msg_task
        except asyncio.CancelledError:
            msg_task.cancel()
            raise
        except WebSocketException:
            pass
        except Exception as exc:
            logger.error("MCBE 连接处理异常 (%s): %s", conn.remote_ip, exc)
        finally:
            msg_task.cancel()
            conn.cancel_pending()
            self._connections.discard(conn)
            if self._primary is conn:
                self._primary = next((c for c in self._connections if c.initialized and c.is_open), None)
            logger.info("MCBE 客户端已断开: %s (剩余连接数: %d)", conn.remote_ip, len(self._connections))

    async def _message_loop(self, conn: BEClientConnection) -> None:
        """Receive and dispatch incoming JSON packets from an MCBE client."""
        try:
            async for raw_msg in conn.ws:
                if not conn.initialized:
                    # Still allow commandResponse during/after init if any, ignore uninitialized events
                    pass
                try:
                    text = raw_msg.decode("utf-8") if isinstance(raw_msg, bytes) else str(raw_msg)
                    data = json.loads(text)
                except Exception:
                    continue

                if not isinstance(data, dict):
                    continue

                header = data.get("header") or {}
                purpose = header.get("messagePurpose")

                if purpose == "commandResponse":
                    if not conn.resolve_command_response(data):
                        body = data.get("body") or {}
                        status_code = body.get("statusCode", 0)
                        if status_code:
                            logger.warning(
                                "MCBE 命令执行失败 (statusCode=%s): %s",
                                status_code,
                                body.get("statusMessage") or data,
                            )
                elif purpose == "event" and conn.initialized:
                    event_name = header.get("eventName")
                    if event_name == "PlayerMessage":
                        await self._on_player_message(conn, data)
        except WebSocketException:
            return

    async def _on_player_message(self, conn: BEClientConnection, data: dict[str, Any]) -> None:
        """Filter and forward MCBE PlayerMessage chat events."""
        # Only forward from primary client when multiple clients are attached to avoid duplicates
        if self._primary is not None and conn is not self._primary:
            return

        body = data.get("body") or {}
        sender = body.get("sender")
        msg = body.get("message")
        msg_type = body.get("type")

        if not sender or not msg or msg_type != "chat":
            return

        # Filter system / /me / say outputs to prevent echo loops
        if sender in ("Server", "server") or sender.startswith("* "):
            return

        await self._emit_message(
            ChatMessage(
                source="mc",
                sender=str(sender),
                content=str(msg),
                raw=data,
            )
        )

    async def send_message(self, text: str) -> bool:
        """Broadcast chat message to all initialized MCBE clients."""
        targets = [c for c in list(self._connections) if c.initialized and c.is_open]
        if not targets:
            return False

        sent_any = False
        for conn in targets:
            try:
                await conn.send_chat(text, send_mode=self.config.send_mode)
                sent_any = True
            except Exception as exc:
                logger.warning("发送消息到 MCBE 客户端 (%s) 失败: %s", conn.remote_ip, exc)
        return sent_any

    async def get_players(self) -> PlayerListResult:
        """Query online players from primary MCBE client via /list."""
        conn = self._primary
        if conn is None or not conn.initialized or not conn.is_open:
            return PlayerListResult(online=0, players=[], note="MCBE 客户端未连接")

        try:
            resp = await conn.run_command("list", timeout=self.config.command_timeout)
        except Exception as exc:
            return PlayerListResult(online=0, players=[], note=f"查询在线玩家失败: {exc}")

        body = resp.get("body") or {}
        status_msg = str(body.get("statusMessage") or "")
        fallback_players = body.get("players")
        return parse_list_output(status_msg, fallback_players=fallback_players)

    def get_status(self) -> AdapterStatus:
        """Return MCBE WebSocket adapter status."""
        active = [c for c in self._connections if c.initialized and c.is_open]
        return AdapterStatus(
            name="MCBE (WebSocket)",
            connected=len(active) > 0,
            detail=f"监听端口 {self.bound_port or self.config.port}，已连接客户端: {len(active)}",
        )
