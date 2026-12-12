"""Tests for MCJE mineflayer subprocess adapter IPC."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from enderlink.config import JEConfig
from enderlink.mc.je_bot import MCJEAdapter
from enderlink.models import ChatMessage

_MOCK_WORKER_CODE = """
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    cmd = msg.get("cmd")
    if cmd == "connect":
        print(json.dumps({"type": "ready", "username": msg.get("username", "Bot")}), flush=True)
        print(json.dumps({"type": "chat", "sender": msg.get("username", "Bot"), "message": "self"}), flush=True)
        print(json.dumps({"type": "chat", "sender": "PlayerA", "message": "hi from je"}), flush=True)
    elif cmd == "list":
        print(json.dumps({
            "type": "list_result",
            "requestId": msg.get("requestId"),
            "connected": True,
            "players": ["EnderLinkBot", "PlayerA", "PlayerB"],
            "selfUsername": "EnderLinkBot",
        }), flush=True)
    elif cmd == "chat":
        print(json.dumps({"type": "log", "level": "info", "message": "ECHO:" + msg.get("text", "")}), flush=True)
    elif cmd == "stop":
        break
"""


@pytest.mark.asyncio
async def test_mcje_adapter_ipc_protocol() -> None:
    received: list[ChatMessage] = []

    async def on_msg(msg: ChatMessage) -> None:
        received.append(msg)

    async def spawn_mock_proc():
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            _MOCK_WORKER_CODE,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    adapter = MCJEAdapter(
        JEConfig(username="EnderLinkBot", exclude_self_from_list=True),
        process_factory=spawn_mock_proc,
    )
    adapter.set_message_handler(on_msg)
    await adapter.start()

    try:
        # Wait briefly for ready + initial chat events
        for _ in range(20):
            if adapter.get_status().connected and received:
                break
            await asyncio.sleep(0.05)

        assert adapter.get_status().connected is True
        assert len(received) == 1
        assert received[0].sender == "PlayerA"
        assert received[0].content == "hi from je"

        players = await adapter.get_players()
        assert players.online == 2
        assert players.players == ["PlayerA", "PlayerB"]

        sent = await adapter.send_message("[QQ] <Bob> hello je")
        assert sent is True
    finally:
        await adapter.stop()
