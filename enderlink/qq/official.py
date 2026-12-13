"""QQ Official Bot API adapter (REST + WebSocket Gateway)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from websockets.asyncio.client import connect as ws_connect

from enderlink.config import OfficialQQConfig
from enderlink.models import AdapterStatus, ChatMessage
from enderlink.qq.base import BaseQQAdapter

logger = logging.getLogger("enderlink.qq.official")

_TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
_PROD_API_BASE = "https://api.sgroup.qq.com"
_SANDBOX_API_BASE = "https://sandbox.api.sgroup.qq.com"


@dataclass
class _PassiveReplyContext:
    msg_id: str
    timestamp: float
    seq: int = 1


class OfficialQQAdapter(BaseQQAdapter):
    """QQ adapter using Tencent QQ Official Bot API (REST + WSS Gateway)."""

    def __init__(
        self,
        config: OfficialQQConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=15.0)
        self._api_base = _SANDBOX_API_BASE if config.sandbox else _PROD_API_BASE

        self._access_token: str = ""
        self._token_expires_at: float = 0.0
        self._token_lock = asyncio.Lock()

        self._stop_event = asyncio.Event()
        self._gateway_task: asyncio.Task[Any] | None = None
        self._heartbeat_task: asyncio.Task[Any] | None = None
        self._connected = False
        self._session_id: str | None = None
        self._last_seq: int | None = None

        self._allowed_groups = set(config.group_openids)
        self._allowed_users = set(config.user_openids)
        self._discovered_groups: set[str] = set()
        self._discovered_users: set[str] = set()
        self._passive_ctx: dict[str, _PassiveReplyContext] = {}
        self._c2c_passive_ctx: dict[str, _PassiveReplyContext] = {}

    async def start(self) -> None:
        """Validate credentials and start the Official QQ gateway loop."""
        if not self.config.app_id or not self.config.app_secret:
            raise ValueError("启用 QQ 官方适配器时必须配置 qq.official.app_id 与 app_secret")
        self._stop_event.clear()
        self._gateway_task = asyncio.create_task(self._gateway_loop())
        logger.info("QQ 官方机器人适配器已启动 (sandbox=%s)", self.config.sandbox)

    async def stop(self) -> None:
        """Stop gateway loop, heartbeat task, and HTTP client."""
        self._stop_event.set()
        for task in (self._heartbeat_task, self._gateway_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._heartbeat_task = None
        self._gateway_task = None
        self._connected = False
        if self._owns_client:
            await self._http.aclose()
        logger.info("QQ 官方机器人适配器已停止")

    async def get_access_token(self, force_refresh: bool = False) -> str:
        """Fetch or return a cached AppAccessToken from bots.qq.com."""
        async with self._token_lock:
            now = time.monotonic()
            if not force_refresh and self._access_token and now < self._token_expires_at:
                return self._access_token

            resp = await self._http.post(
                _TOKEN_URL,
                json={
                    "appId": self.config.app_id,
                    "clientSecret": self.config.app_secret,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            token = data.get("access_token")
            if not token:
                raise RuntimeError(f"获取 QQ 官方 access_token 失败: {data}")
            expires_in = int(data.get("expires_in", 7200))
            self._access_token = str(token)
            # Refresh 60s before official expiry
            self._token_expires_at = now + max(30, expires_in - 60)
            return self._access_token

    async def _get_gateway_url(self) -> str:
        """Retrieve WSS gateway URL from Official QQ REST API."""
        token = await self.get_access_token()
        resp = await self._http.get(
            f"{self._api_base}/gateway",
            headers={"Authorization": f"QQBot {token}"},
        )
        resp.raise_for_status()
        data = resp.json()
        url = data.get("url")
        if not url:
            raise RuntimeError(f"获取 QQ 官方 Gateway 地址失败: {data}")
        return str(url)

    async def _gateway_loop(self) -> None:
        """Connect to Official QQ WSS Gateway and maintain session/heartbeat."""
        while not self._stop_event.is_set():
            try:
                gateway_url = await self._get_gateway_url()
                async with ws_connect(gateway_url) as ws:
                    await self._run_gateway_session(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("QQ 官方 Gateway 连接异常: %s", exc)
            finally:
                self._connected = False
                if self._heartbeat_task is not None:
                    self._heartbeat_task.cancel()
                    await asyncio.gather(self._heartbeat_task, return_exceptions=True)
                    self._heartbeat_task = None

            if not self._stop_event.is_set():
                await asyncio.sleep(5.0)

    async def _run_gateway_session(self, ws: Any) -> None:
        """Handle OP codes for a single gateway WebSocket session."""
        async for raw_msg in ws:
            try:
                data = json.loads(raw_msg)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue

            op = data.get("op")
            seq = data.get("s")
            if seq is not None:
                self._last_seq = int(seq)

            if op == 10:  # Hello
                interval_ms = int((data.get("d") or {}).get("heartbeat_interval") or 45000)
                if self._heartbeat_task is not None:
                    self._heartbeat_task.cancel()
                self._heartbeat_task = asyncio.create_task(
                    self._heartbeat_loop(ws, interval_ms / 1000.0)
                )
                token = await self.get_access_token()
                if self._session_id and self._last_seq is not None:
                    auth_payload = {
                        "op": 6,
                        "d": {
                            "token": f"QQBot {token}",
                            "session_id": self._session_id,
                            "seq": self._last_seq,
                        },
                    }
                else:
                    auth_payload = {
                        "op": 2,
                        "d": {
                            "token": f"QQBot {token}",
                            "intents": self.config.intents,
                            "shard": [0, 1],
                        },
                    }
                await ws.send(json.dumps(auth_payload, separators=(",", ":")))
            elif op == 0:  # Dispatch
                event_type = str(data.get("t") or "")
                payload = data.get("d") or {}
                await self.handle_dispatch_event(event_type, payload)
            elif op == 7:  # Reconnect
                logger.info("收到 QQ 官方 Gateway 重连请求 (OP 7)")
                break
            elif op == 9:  # Invalid Session
                can_resume = bool(data.get("d"))
                if not can_resume:
                    self._session_id = None
                    self._last_seq = None
                logger.warning("QQ 官方 Gateway 会话无效 (OP 9, resume=%s)", can_resume)
                break

    async def _heartbeat_loop(self, ws: Any, interval_sec: float) -> None:
        """Send OP 1 heartbeat packets periodically."""
        try:
            while not self._stop_event.is_set():
                await asyncio.sleep(interval_sec)
                await ws.send(json.dumps({"op": 1, "d": self._last_seq}))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def handle_dispatch_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Process a Gateway OP 0 dispatch event."""
        if event_type == "READY":
            self._connected = True
            self._session_id = payload.get("session_id")
            user = (payload.get("user") or {}).get("username") or self.config.app_id
            logger.info("QQ 官方 Gateway 已就绪: %s", user)
            return

        if event_type == "RESUMED":
            self._connected = True
            logger.info("QQ 官方 Gateway 会话已恢复")
            return

        if event_type == "GROUP_AT_MESSAGE_CREATE":
            group_openid = str(payload.get("group_openid") or "")
            if not group_openid:
                return

            if not self._allowed_groups and group_openid not in self._discovered_groups:
                self._discovered_groups.add(group_openid)
                logger.info("发现新的 QQ 官方群 group_openid: %s", group_openid)
            elif self._allowed_groups and group_openid not in self._allowed_groups:
                return

            msg_id = str(payload.get("id") or "")
            if msg_id:
                self._passive_ctx[group_openid] = _PassiveReplyContext(
                    msg_id=msg_id,
                    timestamp=time.monotonic(),
                    seq=1,
                )

            content = str(payload.get("content") or "").strip()
            if not content:
                return

            author = payload.get("author") or {}
            raw_member = author.get("member_openid")
            member_openid = str(raw_member or "QQ用户")
            sender_label = member_openid[:12]

            await self._emit_message(
                ChatMessage(
                    source="qq",
                    sender=sender_label,
                    content=content,
                    chat_type="group",
                    group_id=group_openid,
                    user_id=str(raw_member) if raw_member else None,
                    raw=payload,
                )
            )
            return

        if event_type == "C2C_MESSAGE_CREATE":
            author = payload.get("author") or {}
            user_openid = str(author.get("user_openid") or author.get("id") or "")
            if not user_openid:
                return

            if not self._allowed_users and user_openid not in self._discovered_users:
                self._discovered_users.add(user_openid)
                logger.info("发现新的 QQ 官方私聊 user_openid: %s", user_openid)
            elif self._allowed_users and user_openid not in self._allowed_users:
                return

            msg_id = str(payload.get("id") or "")
            if msg_id:
                self._c2c_passive_ctx[user_openid] = _PassiveReplyContext(
                    msg_id=msg_id,
                    timestamp=time.monotonic(),
                    seq=1,
                )

            content = str(payload.get("content") or "").strip()
            if not content:
                return

            await self._emit_message(
                ChatMessage(
                    source="qq",
                    sender=user_openid[:12],
                    content=content,
                    chat_type="private",
                    user_id=user_openid,
                    raw=payload,
                )
            )

    async def _post_messages(
        self,
        targets: list[str],
        path_template: str,
        passive_store: dict[str, _PassiveReplyContext],
        text: str,
        kind_label: str,
    ) -> bool:
        """Send text messages to Official QQ REST endpoints using passive context when valid."""
        if not targets:
            return False

        token = await self.get_access_token()
        now = time.monotonic()
        sent_any = False

        for target_id in targets:
            body: dict[str, Any] = {
                "content": text,
                "msg_type": 0,
            }
            ctx = passive_store.get(target_id)
            if ctx is not None and (now - ctx.timestamp) <= self.config.passive_reply_ttl:
                body["msg_id"] = ctx.msg_id
                body["msg_seq"] = ctx.seq
                ctx.seq += 1

            url = f"{self._api_base}{path_template.format(target_id=target_id)}"
            try:
                resp = await self._http.post(
                    url,
                    headers={"Authorization": f"QQBot {token}"},
                    json=body,
                )
                if resp.status_code == 401:
                    token = await self.get_access_token(force_refresh=True)
                    resp = await self._http.post(
                        url,
                        headers={"Authorization": f"QQBot {token}"},
                        json=body,
                    )
                if resp.status_code >= 400:
                    logger.warning(
                        "发送 QQ 官方%s (%s) 失败 [%s]: %s (若无近期触发消息，官方接口将限制主动推送)",
                        kind_label,
                        target_id,
                        resp.status_code,
                        resp.text,
                    )
                    continue
                sent_any = True
            except Exception as exc:
                logger.warning("发送 QQ 官方%s (%s) 请求异常: %s", kind_label, target_id, exc)

        return sent_any

    async def send_group_message(self, text: str, group_id: str | None = None) -> bool:
        """Send a message to QQ Official group(s) using passive reply context when available."""
        if group_id:
            targets = [group_id]
        elif self._allowed_groups:
            targets = list(self._allowed_groups)
        else:
            targets = list(self._passive_ctx.keys())

        if not targets:
            logger.debug("QQ 官方适配器暂无可用的目标 group_openid")
            return False

        return await self._post_messages(
            targets=targets,
            path_template="/v2/groups/{target_id}/messages",
            passive_store=self._passive_ctx,
            text=text,
            kind_label="群消息",
        )

    async def send_private_message(self, text: str, user_id: str | None = None) -> bool:
        """Send a C2C private message to QQ Official user(s) using passive reply context when available."""
        if user_id:
            targets = [user_id]
        elif self._allowed_users:
            targets = list(self._allowed_users)
        else:
            targets = list(self._c2c_passive_ctx.keys())

        if not targets:
            logger.debug("QQ 官方适配器暂无可用的目标 user_openid")
            return False

        return await self._post_messages(
            targets=targets,
            path_template="/v2/users/{target_id}/messages",
            passive_store=self._c2c_passive_ctx,
            text=text,
            kind_label="私聊消息",
        )

    def get_status(self) -> AdapterStatus:
        """Return Official QQ Gateway status."""
        env = "沙箱" if self.config.sandbox else "正式"
        return AdapterStatus(
            name="QQ (官方 API)",
            connected=self._connected,
            detail=f"{env}环境，群配置: {len(self._allowed_groups)}，私聊配置: {len(self._allowed_users)}",
        )
