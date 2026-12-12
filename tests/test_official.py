"""Tests for QQ Official Bot API adapter."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from enderlink.config import OfficialQQConfig
from enderlink.models import ChatMessage
from enderlink.qq.official import OfficialQQAdapter


@pytest.mark.asyncio
async def test_official_qq_token_dispatch_and_passive_reply() -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    token_counter = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_counter
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((request.method, str(request.url), body))

        if str(request.url) == "https://bots.qq.com/app/getAppAccessToken":
            token_counter += 1
            return httpx.Response(
                200,
                json={"access_token": f"tok-{token_counter}", "expires_in": 7200},
            )
        if str(request.url) == "https://api.sgroup.qq.com/v2/groups/GRP_OPEN_1/messages":
            return httpx.Response(200, json={"id": "reply-1"})
        if str(request.url) == "https://api.sgroup.qq.com/v2/users/USR_OPEN_1/messages":
            return httpx.Response(200, json={"id": "c2c-reply-1"})
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)

    received: list[ChatMessage] = []

    async def on_msg(msg: ChatMessage) -> None:
        received.append(msg)

    adapter = OfficialQQAdapter(
        OfficialQQConfig(
            app_id="1001",
            app_secret="sec",
            sandbox=False,
            group_openids=["GRP_OPEN_1"],
            user_openids=["USR_OPEN_1"],
            passive_reply_ttl=280,
        ),
        http_client=client,
    )
    adapter.set_message_handler(on_msg)

    try:
        t1 = await adapter.get_access_token()
        t2 = await adapter.get_access_token()
        assert t1 == "tok-1"
        assert t2 == "tok-1"
        assert token_counter == 1

        await adapter.handle_dispatch_event(
            "GROUP_AT_MESSAGE_CREATE",
            {
                "id": "msg-abc-123",
                "group_openid": "GRP_OPEN_1",
                "content": "  #list  ",
                "author": {"member_openid": "MEMBER_XYZ_987654"},
            },
        )
        assert len(received) == 1
        assert received[0].group_id == "GRP_OPEN_1"
        assert received[0].content == "#list"
        assert received[0].sender == "MEMBER_XYZ_9"

        ok1 = await adapter.send_group_message("在线玩家: Steve", group_id="GRP_OPEN_1")
        ok2 = await adapter.send_group_message("[MC] <Steve> hello")
        assert ok1 is True
        assert ok2 is True

        post_calls = [c for c in calls if "/v2/groups/GRP_OPEN_1/messages" in c[1]]
        assert len(post_calls) == 2
        assert post_calls[0][2]["msg_id"] == "msg-abc-123"
        assert post_calls[0][2]["msg_seq"] == 1
        assert post_calls[1][2]["msg_id"] == "msg-abc-123"
        assert post_calls[1][2]["msg_seq"] == 2

        # C2C private chat dispatch + passive reply
        await adapter.handle_dispatch_event(
            "C2C_MESSAGE_CREATE",
            {
                "id": "c2c-msg-1",
                "content": "hello from private",
                "author": {"user_openid": "USR_OPEN_1"},
            },
        )
        assert len(received) == 2
        assert received[1].chat_type == "private"
        assert received[1].user_id == "USR_OPEN_1"
        assert received[1].content == "hello from private"

        ok_c2c = await adapter.send_private_message("[MC] <Steve> hi dm")
        assert ok_c2c is True
        c2c_calls = [c for c in calls if "/v2/users/USR_OPEN_1/messages" in c[1]]
        assert len(c2c_calls) == 1
        assert c2c_calls[0][2]["msg_id"] == "c2c-msg-1"
        assert c2c_calls[0][2]["msg_seq"] == 1
        assert c2c_calls[0][2]["content"] == "[MC] <Steve> hi dm"
    finally:
        await client.aclose()
