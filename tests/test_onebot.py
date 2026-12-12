"""Tests for OneBot v11 adapter and CQ message parser."""

from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.client import connect as ws_connect

from enderlink.config import OneBotConfig
from enderlink.models import ChatMessage
from enderlink.qq.cq_parser import parse_onebot_message, unescape_cq
from enderlink.qq.onebot import OneBotV11Adapter


def test_cq_parser_string_and_segments() -> None:
    assert unescape_cq("a&#91;b&#93;&#44;&amp;c") == "a[b],&c"

    cq_msg = "看图[CQ:image,file=abc.jpg] [CQ:at,qq=12345] 1&#44;2 &amp; 3"
    assert parse_onebot_message(cq_msg) == "看图[图片] [@12345] 1,2 & 3"

    seg_msg = [
        {"type": "reply", "data": {"id": "99"}},
        {"type": "text", "data": {"text": "你好 "}},
        {"type": "at", "data": {"qq": "all"}},
        {"type": "face", "data": {"id": "14"}},
    ]
    assert parse_onebot_message(seg_msg) == "[回复] 你好 [@全体成员][表情]"


@pytest.mark.asyncio
async def test_onebot_reverse_ws_end_to_end() -> None:
    received: list[ChatMessage] = []

    async def on_msg(msg: ChatMessage) -> None:
        received.append(msg)

    adapter = OneBotV11Adapter(
        OneBotConfig(
            mode="reverse_ws",
            host="127.0.0.1",
            port=0,
            path="/onebot/v11/ws",
            access_token="secret-token",
            group_ids=[10001],
            user_ids=[20002],
        )
    )
    adapter.set_message_handler(on_msg)
    await adapter.start()
    assert adapter.bound_port is not None

    try:
        url = f"ws://127.0.0.1:{adapter.bound_port}/onebot/v11/ws"
        async with ws_connect(
            url,
            additional_headers={"Authorization": "Bearer secret-token"},
        ) as client:
            # Allowed group message
            await client.send(
                json.dumps(
                    {
                        "post_type": "message",
                        "message_type": "group",
                        "group_id": 10001,
                        "user_id": 20002,
                        "self_id": 99999,
                        "sender": {"card": "群昵称", "nickname": "原昵称"},
                        "message": "大家好[CQ:face,id=1]",
                    }
                )
            )
            # Disallowed group message
            await client.send(
                json.dumps(
                    {
                        "post_type": "message",
                        "message_type": "group",
                        "group_id": 99999,
                        "user_id": 20002,
                        "self_id": 99999,
                        "sender": {"nickname": "Other"},
                        "message": "should ignore",
                    }
                )
            )
            # Self echo message
            await client.send(
                json.dumps(
                    {
                        "post_type": "message",
                        "message_type": "group",
                        "group_id": 10001,
                        "user_id": 99999,
                        "self_id": 99999,
                        "sender": {"nickname": "Bot"},
                        "message": "self echo",
                    }
                )
            )

            await asyncio.sleep(0.1)
            assert len(received) == 1
            assert received[0].sender == "群昵称"
            assert received[0].content == "大家好[表情]"
            assert received[0].group_id == "10001"

            # Send group message back to QQ
            ok = await adapter.send_group_message("[MC] <Steve> hi")
            assert ok is True
            action_raw = await asyncio.wait_for(client.recv(), timeout=2.0)
            action = json.loads(action_raw)
            assert action["action"] == "send_group_msg"
            assert action["params"]["group_id"] == 10001
            assert action["params"]["message"] == "[MC] <Steve> hi"

            # Private message from allowed user -> MC
            await client.send(
                json.dumps(
                    {
                        "post_type": "message",
                        "message_type": "private",
                        "user_id": 20002,
                        "self_id": 99999,
                        "sender": {"nickname": "私聊好友"},
                        "message": "私聊测试",
                    }
                )
            )
            await asyncio.sleep(0.1)
            assert len(received) == 2
            assert received[1].chat_type == "private"
            assert received[1].user_id == "20002"
            assert received[1].sender == "私聊好友"
            assert received[1].content == "私聊测试"

            # Send private message back to QQ
            ok_dm = await adapter.send_private_message("[MC] <Steve> hi dm")
            assert ok_dm is True
            dm_raw = await asyncio.wait_for(client.recv(), timeout=2.0)
            dm_action = json.loads(dm_raw)
            assert dm_action["action"] == "send_private_msg"
            assert dm_action["params"]["user_id"] == 20002
            assert dm_action["params"]["message"] == "[MC] <Steve> hi dm"
    finally:
        await adapter.stop()
