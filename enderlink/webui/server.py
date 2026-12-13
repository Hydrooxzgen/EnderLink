"""Zero-dependency HTTP server for EnderLink HTML settings GUI."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from enderlink.config import WebUIConfig, config_from_dict, config_to_dict, load_config, save_config

if TYPE_CHECKING:
    from enderlink.bridge import EnderLinkBridge

logger = logging.getLogger("enderlink.webui")

_HTML_PATH = Path(__file__).resolve().parent / "index.html"


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class WebUIServer:
    """Serves the EnderLink configuration HTML page and JSON REST API."""

    def __init__(
        self,
        config: WebUIConfig,
        config_path: Path,
        loop: asyncio.AbstractEventLoop,
        bridge: EnderLinkBridge | None = None,
        on_reload: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.config_path = Path(config_path)
        self.loop = loop
        self._bridge = bridge
        self._on_reload = on_reload
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.bound_port: int | None = None

    def set_bridge(self, bridge: EnderLinkBridge | None) -> None:
        """Update the active EnderLinkBridge instance used by status and broadcast endpoints."""
        with self._lock:
            self._bridge = bridge

    def get_bridge(self) -> EnderLinkBridge | None:
        with self._lock:
            return self._bridge

    def start(self) -> None:
        """Start the HTTP server in a background daemon thread."""
        if self._httpd is not None:
            return

        owner = self

        class RequestHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                logger.debug("[WebUI] " + format, *args)

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, html_bytes: bytes) -> None:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html_bytes)

            def _read_json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                return data

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                if path in ("/", "/index.html"):
                    if not _HTML_PATH.is_file():
                        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "WebUI 页面文件缺失"})
                        return
                    self._send_html(_HTML_PATH.read_bytes())
                    return

                if path == "/api/config":
                    try:
                        cfg = load_config(owner.config_path)
                        self._send_json(HTTPStatus.OK, {"ok": True, "config": config_to_dict(cfg)})
                    except Exception as exc:
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/status":
                    bridge = owner.get_bridge()
                    if bridge is None:
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "ready": False,
                                "uptime_seconds": 0,
                                "mc": {"name": "MC", "connected": False, "detail": "未就绪"},
                                "qq": {"name": "QQ", "connected": False, "detail": "未就绪"},
                                "mc_to_qq_count": 0,
                                "qq_to_mc_count": 0,
                            },
                        )
                        return
                    mc_status = bridge.mc_adapter.get_status()
                    qq_status = bridge.qq_adapter.get_status()
                    uptime = max(0, int(time.monotonic() - bridge.start_time))
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "ready": True,
                            "uptime_seconds": uptime,
                            "mc": {
                                "name": mc_status.name,
                                "connected": mc_status.connected,
                                "detail": mc_status.detail,
                            },
                            "qq": {
                                "name": qq_status.name,
                                "connected": qq_status.connected,
                                "detail": qq_status.detail,
                            },
                            "mc_to_qq_count": bridge.mc_to_qq_count,
                            "qq_to_mc_count": bridge.qq_to_mc_count,
                        },
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口: {path}"})

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                if path == "/api/config":
                    try:
                        payload = self._read_json_body()
                        raw_cfg = payload.get("config", payload)
                        apply_now = bool(payload.get("apply", False))
                        cfg = config_from_dict(raw_cfg)
                        save_config(cfg, owner.config_path)
                        applied = False
                        if apply_now and owner._on_reload is not None:
                            owner.loop.call_soon_threadsafe(owner._on_reload)
                            applied = True
                        self._send_json(HTTPStatus.OK, {"ok": True, "applied": applied})
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/broadcast":
                    bridge = owner.get_bridge()
                    if bridge is None:
                        self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "桥接服务尚未就绪"})
                        return
                    try:
                        payload = self._read_json_body()
                        msg = str(payload.get("message") or "").strip()
                        if not msg:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "广播内容不能为空"})
                            return
                        fut = asyncio.run_coroutine_threadsafe(bridge.send_system_message(msg), owner.loop)
                        mc_ok, qq_ok = fut.result(timeout=5.0)
                        self._send_json(HTTPStatus.OK, {"ok": True, "mc": mc_ok, "qq": qq_ok})
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口: {path}"})

        self._httpd = _QuietThreadingHTTPServer((self.config.host, self.config.port), RequestHandler)
        self.bound_port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="enderlink-webui", daemon=True)
        self._thread.start()
        logger.info("WebUI 配置界面已启动: http://%s:%s", self.config.host, self.bound_port)

    def stop(self) -> None:
        """Stop the HTTP server and wait briefly for the serving thread to finish."""
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            try:
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        logger.info("WebUI 配置界面已停止")
