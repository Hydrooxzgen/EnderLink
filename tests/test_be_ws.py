"""Tests for MCBE WebSocket adapter and utilities."""

from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.client import connect as ws_connect

from enderlink.config import BEConfig
from enderlink.mc.be_ws import MCBEAdapter, parse_list_output, split_by_bytes
from enderlink.models import ChatMessage


def test_split_by_bytes_ascii_cjk_emoji() -> None:
    ascii_chunks = split_by_bytes("abcdefghij", 4)
    assert ascii_chunks == ["abcd", "efgh", "ij"]

    cjk = "你好世界测试文本"
    cjk_chunks = split_by_bytes(cjk, 6)
    assert "".join(cjk_chunks) == cjk
    assert all(len(c.encode("utf-8")) <= 6 for c in cjk_chunks)

    emoji_text = "hi😀🎉ok"
    emoji_chunks = split_by_bytes(emoji_text, 5)
    assert "".join(emoji_chunks) == emoji_text
    assert all(len(c.encode("utf-8")) <= 5 for c in emoji_chunks)


def test_parse_list_output_english_and_chinese() -> None:
    en = "There are 2 of a max of 20 players online: Steve, Alex"
    res_en = parse_list_output(en)
    assert res_en.online == 2
    assert res_en.max_players == 20
    assert res_en.players == ["Steve", "Alex"]

    zh = "目前有 2/8 个玩家在线：\nHydro, 测试玩家"
    res_zh = parse_list_output(zh)
    assert res_zh.online == 2
    assert res_zh.max_players == 8
    assert res_zh.players == ["Hydro", "测试玩家"]


@pytest.mark.asyncio
async def test_mcbe_adapter_end_to_end() -> None:
    received: list[ChatMessage] = []

    async def on_msg(msg: ChatMessage) -> None:
        received.append(msg)

    adapter = MCBEAdapter(
        BEConfig(
            host="127.0.0.1",
            port=0,
            handshake_delay=0.05,
            notify_on_connect=False,
            command_timeout=2.0,
        )
    )
    adapter.set_message_handler(on_msg)
    await adapter.start()
    assert adapter.bound_port is not None

    try:
        async with ws_connect(f"ws://127.0.0.1:{adapter.bound_port}") as client:
            # Should receive subscribe("PlayerMessage") after handshake_delay
            sub_raw = await asyncio.wait_for(client.recv(), timeout=2.0)
            sub_pkt = json.loads(sub_raw)
            assert sub_pkt["header"]["messagePurpose"] == "subscribe"
            assert sub_pkt["body"]["eventName"] == "PlayerMessage"

            # Send valid player chat + filtered messages
            for sender, text, msg_type in [
                ("Server", "ignored server msg", "chat"),
                ("* Bot", "ignored /me echo", "chat"),
                ("Steve", "ignored tell", "tell"),
                ("Steve", "Hello QQ!", "chat"),
            ]:
                await client.send(
                    json.dumps(
                        {
                            "header": {"messagePurpose": "event", "eventName": "PlayerMessage"},
                            "body": {"sender": sender, "message": text, "type": msg_type},
                        }
                    )
                )

            await asyncio.sleep(0.1)
            assert len(received) == 1
            assert received[0].sender == "Steve"
            assert received[0].content == "Hello QQ!"

            # Send message from QQ -> MC
            sent = await adapter.send_message("[QQ] <Alice> hi mc")
            assert sent is True
            cmd_raw = await asyncio.wait_for(client.recv(), timeout=2.0)
            cmd_pkt = json.loads(cmd_raw)
            assert cmd_pkt["header"]["messagePurpose"] == "commandRequest"
            assert cmd_pkt["body"]["commandLine"] == "me §r[QQ] <Alice> hi mc"

            # Query online players via /list
            players_task = asyncio.create_task(adapter.get_players())
            list_req_raw = await asyncio.wait_for(client.recv(), timeout=2.0)
            list_req = json.loads(list_req_raw)
            assert list_req["body"]["commandLine"] == "list"
            req_id = list_req["header"]["requestId"]

            await client.send(
                json.dumps(
                    {
                        "header": {"messagePurpose": "commandResponse", "requestId": req_id},
                        "body": {
                            "statusCode": 0,
                            "statusMessage": "There are 2 of a max of 10 players online: Steve, Alex",
                        },
                    }
                )
            )
            players_res = await players_task
            assert players_res.online == 2
            assert players_res.max_players == 10
            assert players_res.players == ["Steve", "Alex"]
    finally:
        await adapter.stop()
