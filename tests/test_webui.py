"""Tests for built-in HTML WebUI HTTP server and config persistence."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from enderlink.bridge import EnderLinkBridge
from enderlink.config import AppConfig, BridgeConfig, WebUIConfig, config_to_dict, load_config, save_config
from enderlink.mc.base import BaseMCAdapter
from enderlink.models import AdapterStatus, PlayerListResult
from enderlink.qq.base import BaseQQAdapter
from enderlink.webui import WebUIServer


class _StubMC(BaseMCAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def send_message(self, text: str) -> bool:
        self.sent.append(text)
        return True

    async def get_players(self) -> PlayerListResult:
        return PlayerListResult(online=1, max_players=10, players=["Steve"])

    def get_status(self) -> AdapterStatus:
        return AdapterStatus(name="StubMC", connected=True, detail="ready")


class _StubQQ(BaseQQAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def send_group_message(self, text: str, group_id: str | None = None) -> bool:
        self.sent.append(text)
        return True

    async def send_private_message(self, text: str, user_id: str | None = None) -> bool:
        self.sent.append(text)
        return True

    def get_status(self) -> AdapterStatus:
        return AdapterStatus(name="StubQQ", connected=True, detail="ready")


@pytest.mark.asyncio
async def test_webui_endpoints_and_config_save(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    initial_cfg = AppConfig()
    save_config(initial_cfg, cfg_path)

    mc = _StubMC()
    qq = _StubQQ()
    bridge = EnderLinkBridge(mc, qq, BridgeConfig())
    bridge.mc_to_qq_count = 3
    bridge.qq_to_mc_count = 5

    reloaded_count = 0

    def on_reload() -> None:
        nonlocal reloaded_count
        reloaded_count += 1

    loop = asyncio.get_running_loop()
    server = WebUIServer(
        config=WebUIConfig(enabled=True, host="127.0.0.1", port=0),
        config_path=cfg_path,
        loop=loop,
        bridge=bridge,
        on_reload=on_reload,
    )
    server.start()
    assert server.bound_port is not None
    base_url = f"http://127.0.0.1:{server.bound_port}"

    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            # 1. Serve HTML page
            html_resp = await client.get("/")
            assert html_resp.status_code == 200
            assert "text/html" in html_resp.headers["content-type"]
            assert '<meta name="color-scheme" content="light dark">' in html_resp.text
            assert "EnderLink" in html_resp.text

            # 2. Read current config
            cfg_resp = await client.get("/api/config")
            assert cfg_resp.status_code == 200
            cfg_data = cfg_resp.json()
            assert cfg_data["ok"] is True
            assert cfg_data["config"]["qq"]["adapter"] == "official"

            # 3. Reject invalid config
            bad_cfg = config_to_dict(initial_cfg)
            bad_cfg["mc"]["mode"] = "invalid_mode"
            bad_resp = await client.post("/api/config", json={"config": bad_cfg, "apply": False})
            assert bad_resp.status_code == 400
            assert bad_resp.json()["ok"] is False

            # 4. Save valid config with apply=True
            new_cfg = config_to_dict(initial_cfg)
            new_cfg["mc"]["mode"] = "je"
            new_cfg["mc"]["je"]["host"] = "play.example.com"
            new_cfg["bridge"]["system_prefix"] = "[公告]"
            save_resp = await client.post("/api/config", json={"config": new_cfg, "apply": True})
            assert save_resp.status_code == 200
            assert save_resp.json() == {"ok": True, "applied": True}

            await asyncio.sleep(0.05)
            assert reloaded_count == 1
            persisted = load_config(cfg_path)
            assert persisted.mc.mode == "je"
            assert persisted.mc.je.host == "play.example.com"
            assert persisted.bridge.system_prefix == "[公告]"

            # 5. Status endpoint
            status_resp = await client.get("/api/status")
            assert status_resp.status_code == 200
            st = status_resp.json()
            assert st["ok"] is True
            assert st["mc"]["connected"] is True
            assert st["qq"]["connected"] is True
            assert st["mc_to_qq_count"] == 3
            assert st["qq_to_mc_count"] == 5

            # 6. Broadcast endpoint
            bc_resp = await client.post("/api/broadcast", json={"message": "WebUI 测试广播"})
            assert bc_resp.status_code == 200
            assert bc_resp.json() == {"ok": True, "mc": True, "qq": True}
            assert mc.sent == ["[系统] WebUI 测试广播"]
            assert qq.sent == ["[系统] WebUI 测试广播", "[系统] WebUI 测试广播"]
    finally:
        server.stop()
