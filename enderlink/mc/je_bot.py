"""Minecraft Java Edition adapter powered by a Node.js mineflayer subprocess."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from enderlink.config import JEConfig
from enderlink.mc.base import BaseMCAdapter
from enderlink.models import AdapterStatus, ChatMessage, PlayerListResult

logger = logging.getLogger("enderlink.mc.je")

_DEFAULT_BOT_DIR = Path(__file__).resolve().parents[2] / "je_bot"


class MCJEAdapter(BaseMCAdapter):
    """Manages the Node.js mineflayer worker process over NDJSON stdin/stdout."""

    def __init__(
        self,
        config: JEConfig,
        bot_dir: Path | None = None,
        process_factory: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self.bot_dir = bot_dir or _DEFAULT_BOT_DIR
        self._process_factory = process_factory
        self._proc: Any = None
        self._stdout_task: asyncio.Task[Any] | None = None
        self._stderr_task: asyncio.Task[Any] | None = None
        self._write_lock = asyncio.Lock()
        self._connected = False
        self._status_detail = "未启动"
        self._bot_username = config.username
        self._list_futures: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def start(self) -> None:
        """Spawn the Node.js bot worker and send the initial connect command."""
        if self._process_factory is None:
            await self._ensure_dependencies()
            bot_script = self.bot_dir / "bot.js"
            if not bot_script.is_file():
                raise FileNotFoundError(f"未找到 MCJE 机器人脚本: {bot_script}")

            node_exe = shutil.which(self.config.node_path) or self.config.node_path
            self._proc = await asyncio.create_subprocess_exec(
                node_exe,
                str(bot_script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self.bot_dir),
            )
        else:
            self._proc = await self._process_factory()

        self._stdout_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

        await self._send_cmd(
            {
                "cmd": "connect",
                "host": self.config.host,
                "port": self.config.port,
                "username": self.config.username,
                "auth": self.config.auth,
                "version": self.config.version,
                "reconnectDelay": self.config.reconnect_delay,
                "fabricSpoof": self.config.fabric_spoof,
            }
        )
        logger.info("MCJE 机器人子进程已启动，目标服务器 %s:%s", self.config.host, self.config.port)

    def _missing_dependency_reason(self) -> str | None:
        """Check whether je_bot npm dependencies are missing or outdated."""
        node_modules = self.bot_dir / "node_modules"
        if not node_modules.is_dir():
            return "node_modules 不存在"
        if not (node_modules / "mineflayer").is_dir():
            return "缺少 mineflayer 依赖"
        pkg = self.bot_dir / "package.json"
        lock_marker = node_modules / ".package-lock.json"
        if pkg.is_file() and lock_marker.is_file():
            if pkg.stat().st_mtime > lock_marker.stat().st_mtime:
                return "package.json 已更新"
        return None

    async def _ensure_dependencies(self) -> None:
        """Ensure je_bot npm dependencies exist or install if auto_install is enabled."""
        reason = self._missing_dependency_reason()
        if reason is None:
            return

        if not self.config.auto_install:
            raise RuntimeError(
                f"MCJE 依赖未就绪 ({reason})，请先进入 {self.bot_dir} 目录执行 `npm install`，"
                "或在 config.yaml 中将 mc.je.auto_install 设为 true。"
            )

        npm_exe = shutil.which("npm.cmd") or shutil.which("npm")
        if not npm_exe:
            raise RuntimeError("未找到 npm，请先安装 Node.js 并手动执行 `npm install`。")

        logger.info("检测到 MCJE 依赖问题 (%s)，正在自动安装 npm 依赖 (%s)...", reason, self.bot_dir)
        proc = await asyncio.create_subprocess_exec(
            npm_exe,
            "install",
            cwd=str(self.bot_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        if proc.returncode != 0:
            text = out.decode("utf-8", errors="replace") if out else ""
            raise RuntimeError(f"npm install 失败 (exit {proc.returncode}): {text}")

    async def stop(self) -> None:
        """Stop the Node.js bot process and cancel reader tasks."""
        for fut in self._list_futures.values():
            if not fut.done():
                fut.cancel()
        self._list_futures.clear()

        if self._proc is not None:
            try:
                await self._send_cmd({"cmd": "stop"})
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            except Exception:
                try:
                    self._proc.terminate()
                    await asyncio.wait_for(self._proc.wait(), timeout=2.0)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass

        for task in (self._stdout_task, self._stderr_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        self._stdout_task = None
        self._stderr_task = None
        self._proc = None
        self._connected = False
        self._status_detail = "已停止"
        logger.info("MCJE 机器人已停止")

    async def _send_cmd(self, payload: dict[str, Any]) -> None:
        """Write an NDJSON command line to the subprocess stdin."""
        if self._proc is None or self._proc.stdin is None:
            raise ConnectionError("MCJE 子进程未运行")
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        async with self._write_lock:
            self._proc.stdin.write(line.encode("utf-8"))
            await self._proc.stdin.drain()

    async def _read_stdout(self) -> None:
        """Read NDJSON events from the Node.js worker stdout."""
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                raw = await self._proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    logger.debug("[je_bot stdout] %s", line)
                    continue
                if isinstance(data, dict):
                    await self._handle_event(data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("读取 MCJE 子进程输出失败: %s", exc)
        finally:
            self._connected = False

    async def _read_stderr(self) -> None:
        """Forward Node.js stderr lines into Python logger."""
        if self._proc is None or self._proc.stderr is None:
            return
        try:
            while True:
                raw = await self._proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    logger.warning("[je_bot stderr] %s", line)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _handle_event(self, data: dict[str, Any]) -> None:
        """Dispatch a parsed NDJSON event from bot.js."""
        event_type = data.get("type")
        if event_type == "ready":
            self._connected = True
            self._bot_username = str(data.get("username") or self.config.username)
            self._status_detail = f"已登录为 {self._bot_username}"
            logger.info("MCJE 机器人已进入世界: %s", self._bot_username)
        elif event_type == "status":
            self._connected = bool(data.get("connected"))
            self._status_detail = str(data.get("detail") or "")
            logger.info("MCJE 状态变更: connected=%s (%s)", self._connected, self._status_detail)
        elif event_type == "log":
            level = str(data.get("level") or "info").lower()
            msg = str(data.get("message") or "")
            if level == "error":
                logger.error("[je_bot] %s", msg)
            elif level in ("warn", "warning"):
                logger.warning("[je_bot] %s", msg)
            else:
                logger.info("[je_bot] %s", msg)
        elif event_type == "chat":
            sender = str(data.get("sender") or "")
            message = str(data.get("message") or "")
            if not sender or not message or sender == self._bot_username:
                return
            await self._emit_message(
                ChatMessage(
                    source="mc",
                    sender=sender,
                    content=message,
                    raw=data,
                )
            )
        elif event_type == "list_result":
            req_id = str(data.get("requestId") or "")
            fut = self._list_futures.get(req_id)
            if fut is not None and not fut.done():
                fut.set_result(data)

    async def send_message(self, text: str) -> bool:
        """Send chat text into MCJE via the mineflayer bot."""
        if not self._connected or self._proc is None:
            return False
        clean = text.replace("\r", " ").replace("\n", " ").strip()
        if not clean:
            return False
        try:
            await self._send_cmd({"cmd": "chat", "text": clean})
            return True
        except Exception as exc:
            logger.warning("发送消息到 MCJE 失败: %s", exc)
            return False

    async def get_players(self) -> PlayerListResult:
        """Query online players from mineflayer bot.players."""
        if not self._connected or self._proc is None:
            return PlayerListResult(online=0, players=[], note="MCJE 机器人未连接")

        req_id = str(uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._list_futures[req_id] = fut
        try:
            await self._send_cmd({"cmd": "list", "requestId": req_id})
            res = await asyncio.wait_for(fut, timeout=5.0)
        except Exception as exc:
            return PlayerListResult(online=0, players=[], note=f"查询在线玩家失败: {exc}")
        finally:
            self._list_futures.pop(req_id, None)

        if not res.get("connected", True):
            return PlayerListResult(online=0, players=[], note="MCJE 机器人尚未进入世界")

        players = [str(p) for p in (res.get("players") or []) if str(p)]
        self_name = str(res.get("selfUsername") or self._bot_username)
        if self.config.exclude_self_from_list and self_name:
            players = [p for p in players if p != self_name]
        return PlayerListResult(online=len(players), players=players)

    def get_status(self) -> AdapterStatus:
        """Return current MCJE bot connection status."""
        return AdapterStatus(
            name="MCJE (Mineflayer Bot)",
            connected=self._connected,
            detail=self._status_detail,
        )
