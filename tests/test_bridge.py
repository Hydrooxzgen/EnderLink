"""Tests for EnderLinkBridge core forwarding, echo guard, and QQ commands."""

from __future__ import annotations

import pytest

from enderlink.bridge import EchoGuard, EnderLinkBridge
from enderlink.config import BridgeConfig, QQConfig
from enderlink.mc.base import BaseMCAdapter
from enderlink.models import AdapterStatus, ChatMessage, PlayerListResult
from enderlink.qq.base import BaseQQAdapter


class FakeMCAdapter(BaseMCAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []
        self.players = PlayerListResult(online=2, max_players=20, players=["Steve", "Alex"])

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def send_message(self, text: str) -> bool:
        self.sent.append(text)
        return True

    async def get_players(self) -> PlayerListResult:
        return self.players

    def get_status(self) -> AdapterStatus:
        return AdapterStatus(name="FakeMC", connected=True, detail="ok")


class FakeQQAdapter(BaseQQAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, str, str | None]] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def send_group_message(self, text: str, group_id: str | None = None) -> bool:
        self.sent.append(("group", text, group_id))
        return True

    async def send_private_message(self, text: str, user_id: str | None = None) -> bool:
        self.sent.append(("private", text, user_id))
        return True

    def get_status(self) -> AdapterStatus:
        return AdapterStatus(name="FakeQQ", connected=True, detail="ok")


def test_default_qq_adapter_is_official() -> None:
    assert QQConfig().adapter == "official"


def test_echo_guard() -> None:
    guard = EchoGuard(ttl=5.0)
    guard.record("[QQ] <Alice> hello")
    assert guard.is_echo("[QQ] <Alice> hello") is True
    assert guard.is_echo("different") is False


@pytest.mark.asyncio
async def test_bridge_forwarding_and_echo_suppression() -> None:
    mc = FakeMCAdapter()
    qq = FakeQQAdapter()
    bridge = EnderLinkBridge(
        mc,
        qq,
        BridgeConfig(
            mc_to_qq_format="[MC] <{sender}> {message}",
            qq_to_mc_format="[QQ] <{sender}> {message}",
            ignore_prefixes=["/"],
            max_message_length=20,
            echo_guard_ttl=10.0,
        ),
    )

    # QQ -> MC
    await qq._emit_message(ChatMessage(source="qq", sender="Alice", content="hello world", group_id="1001"))
    assert mc.sent == ["[QQ] <Alice> hello world"]
    assert bridge.qq_to_mc_count == 1

    # Echo back from MC should be suppressed
    await mc._emit_message(ChatMessage(source="mc", sender="Bot", content="[QQ] <Alice> hello world"))
    assert qq.sent == []

    # Ignored prefix should not forward
    await mc._emit_message(ChatMessage(source="mc", sender="Steve", content="/help"))
    assert qq.sent == []

    # Normal MC -> QQ with truncation
    await mc._emit_message(
        ChatMessage(source="mc", sender="Steve", content="12345678901234567890EXTRA")
    )
    assert qq.sent == [
        ("group", "[MC] <Steve> 12345678901234567890...", None),
        ("private", "[MC] <Steve> 12345678901234567890...", None),
    ]
    assert bridge.mc_to_qq_count == 1


@pytest.mark.asyncio
async def test_bridge_qq_commands() -> None:
    mc = FakeMCAdapter()
    qq = FakeQQAdapter()
    bridge = EnderLinkBridge(mc, qq, BridgeConfig(command_prefix="#"))

    await qq._emit_message(ChatMessage(source="qq", sender="Alice", content="#list", group_id="G1"))
    await qq._emit_message(ChatMessage(source="qq", sender="Alice", content="#status", group_id="G2"))
    await qq._emit_message(ChatMessage(source="qq", sender="Alice", content="#help", group_id="G3"))
    await qq._emit_message(
        ChatMessage(source="qq", sender="Bob", content="#list", chat_type="private", user_id="U1")
    )

    # Commands must not be forwarded to MC
    assert mc.sent == []
    assert len(qq.sent) == 4
    assert qq.sent[0] == ("group", "[EnderLink] 在线玩家 (2/20): Steve, Alex", "G1")
    assert qq.sent[1][0] == "group" and "[EnderLink 状态]" in qq.sent[1][1] and qq.sent[1][2] == "G2"
    assert qq.sent[2][0] == "group" and "#list" in qq.sent[2][1] and qq.sent[2][2] == "G3"
    assert qq.sent[3] == ("private", "[EnderLink] 在线玩家 (2/20): Steve, Alex", "U1")
