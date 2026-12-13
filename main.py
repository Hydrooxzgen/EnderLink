"""EnderLink entry point."""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import signal
import sys
import threading
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING

from enderlink.deps import ensure_python_dependencies

if TYPE_CHECKING:
    from enderlink.bridge import EnderLinkBridge
    from enderlink.config import AppConfig
    from enderlink.mc.base import BaseMCAdapter
    from enderlink.qq.base import BaseQQAdapter

ROOT = Path(__file__).resolve().parent


def build_mc_adapter(config: AppConfig) -> BaseMCAdapter:
    """Instantiate the configured Minecraft adapter."""
    from enderlink.mc.be_ws import MCBEAdapter
    from enderlink.mc.je_bot import MCJEAdapter

    if config.mc.mode == "be":
        return MCBEAdapter(config.mc.be)
    return MCJEAdapter(config.mc.je)


def build_qq_adapter(config: AppConfig) -> BaseQQAdapter:
    """Instantiate the configured QQ adapter."""
    from enderlink.qq.official import OfficialQQAdapter
    from enderlink.qq.onebot import OneBotV11Adapter

    if config.qq.adapter == "onebot_v11":
        return OneBotV11Adapter(config.qq.onebot_v11)
    return OfficialQQAdapter(config.qq.official)


async def _console_input_loop(bridge_ref: list[EnderLinkBridge], stop_event: asyncio.Event) -> None:
    """Read lines from interactive stdin and broadcast them with system prefix."""
    if sys.stdin is None or not sys.stdin.isatty():
        return

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue()

    def _stdin_reader() -> None:
        while not stop_event.is_set():
            try:
                line = sys.stdin.readline()
            except Exception:
                line = ""
            try:
                loop.call_soon_threadsafe(queue.put_nowait, line)
            except RuntimeError:
                break
            if line == "":
                break

    threading.Thread(target=_stdin_reader, name="enderlink-stdin", daemon=True).start()
    print(
        f"命令行已就绪：直接输入消息并回车即可广播，"
        "输入 exit 或按 Ctrl+C 退出。"
    )

    while not stop_event.is_set():
        line = await queue.get()
        if line == "":
            break
        text = line.strip()
        if not text:
            continue
        if text.lower() in ("exit", "quit"):
            stop_event.set()
            break
        active = bridge_ref[0]
        if active is not None:
            await active.send_system_message(text)


async def run_bridge(config: AppConfig, config_path: Path) -> None:
    """Start EnderLinkBridge and optional WebUI, handling hot reload and shutdown."""
    from enderlink.bridge import EnderLinkBridge
    from enderlink.config import load_config
    from enderlink.logger import setup_logging
    from enderlink.nicknames import NicknameStore
    from enderlink.webui import WebUIServer

    logger = logging.getLogger("enderlink.main")
    stop_event = asyncio.Event()
    reload_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    nickname_store = NicknameStore(config_path.resolve().parent / "nicknames.json")

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass

    def _create_bridge(cfg: AppConfig) -> EnderLinkBridge:
        return EnderLinkBridge(
            build_mc_adapter(cfg),
            build_qq_adapter(cfg),
            cfg.bridge,
            nickname_store=nickname_store,
        )

    bridge_ref: list[EnderLinkBridge] = [_create_bridge(config)]
    webui: WebUIServer | None = None

    if config.webui.enabled:
        webui = WebUIServer(
            config=config.webui,
            config_path=config_path,
            loop=loop,
            bridge=bridge_ref[0],
            on_reload=reload_event.set,
        )
        webui.start()
        if config.webui.open_browser:
            open_host = "127.0.0.1" if config.webui.host == "0.0.0.0" else config.webui.host
            try:
                webbrowser.open(f"http://{open_host}:{webui.bound_port}")
            except Exception:
                pass

    try:
        await bridge_ref[0].start()
    except Exception as exc:
        logger.error("桥接启动失败: %s（若已启用 WebUI，可在网页中修改配置后重新生效）", exc)

    console_task = asyncio.create_task(_console_input_loop(bridge_ref, stop_event))
    try:
        while not stop_event.is_set():
            stop_task = asyncio.create_task(stop_event.wait())
            reload_task = asyncio.create_task(reload_event.wait())
            _, pending = await asyncio.wait(
                {stop_task, reload_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            if reload_event.is_set() and not stop_event.is_set():
                reload_event.clear()
                logger.info("正在加载配置并重启服务...")
                try:
                    await bridge_ref[0].stop()
                except Exception as exc:
                    logger.warning("停止旧桥接时出错: %s", exc)
                try:
                    new_cfg = load_config(config_path)
                    setup_logging(level=new_cfg.logging.level, log_file=new_cfg.logging.file or None)
                    new_bridge = _create_bridge(new_cfg)
                    bridge_ref[0] = new_bridge
                    if webui is not None:
                        webui.set_bridge(new_bridge)
                    await new_bridge.start()
                    logger.info("加载完成: MC=%s, QQ=%s", new_cfg.mc.mode, new_cfg.qq.adapter)
                except Exception as exc:
                    logger.error("加载失败: %s（请检查 WebUI 中的配置）", exc)
    except asyncio.CancelledError:
        pass
    finally:
        stop_event.set()
        console_task.cancel()
        await asyncio.gather(console_task, return_exceptions=True)
        try:
            await bridge_ref[0].stop()
        except Exception:
            pass
        if webui is not None:
            webui.stop()


def main(argv: list[str] | None = None) -> int:
    """CLI main function."""
    parser = argparse.ArgumentParser(description="EnderLink - MC (BE/JE) 与 QQ 双向互通桥接")
    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help="YAML 配置文件路径 (默认: config.yaml)",
    )
    parser.add_argument(
        "--no-auto-install",
        action="store_true",
        help="禁用启动时自动安装缺失的 Python 依赖",
    )
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    example_path = ROOT / "config.example.yaml"

    if not config_path.exists():
        if example_path.is_file():
            shutil.copyfile(example_path, config_path)
            print(f"未检测到配置文件，已自动生成模板: {config_path}")
            print("请先编辑配置文件中的 MC 与 QQ 参数，然后重新运行 `python main.py`。")
            return 0
        print(f"配置文件不存在: {config_path}", file=sys.stderr)
        return 1

    try:
        ensure_python_dependencies(ROOT, auto_install=not args.no_auto_install)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1

    from enderlink.config import load_config
    from enderlink.logger import setup_logging

    config = load_config(config_path)
    setup_logging(level=config.logging.level, log_file=config.logging.file or None)
    logger = logging.getLogger("enderlink.main")
    logger.info("加载配置完成: MC=%s, QQ=%s", config.mc.mode, config.qq.adapter)

    try:
        asyncio.run(run_bridge(config, config_path))
    except KeyboardInterrupt:
        logger.info("EnderLink 已关闭")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
