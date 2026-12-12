"""EnderLink entry point."""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import signal
import sys
from pathlib import Path

from enderlink.bridge import EnderLinkBridge
from enderlink.config import AppConfig, load_config
from enderlink.logger import setup_logging
from enderlink.mc.base import BaseMCAdapter
from enderlink.mc.be_ws import MCBEAdapter
from enderlink.mc.je_bot import MCJEAdapter
from enderlink.qq.base import BaseQQAdapter
from enderlink.qq.official import OfficialQQAdapter
from enderlink.qq.onebot import OneBotV11Adapter


def build_mc_adapter(config: AppConfig) -> BaseMCAdapter:
    """Instantiate the configured Minecraft adapter."""
    if config.mc.mode == "be":
        return MCBEAdapter(config.mc.be)
    return MCJEAdapter(config.mc.je)


def build_qq_adapter(config: AppConfig) -> BaseQQAdapter:
    """Instantiate the configured QQ adapter."""
    if config.qq.adapter == "onebot_v11":
        return OneBotV11Adapter(config.qq.onebot_v11)
    return OfficialQQAdapter(config.qq.official)


async def run_bridge(config: AppConfig) -> None:
    """Start EnderLinkBridge and block until an interrupt signal arrives."""
    mc_adapter = build_mc_adapter(config)
    qq_adapter = build_qq_adapter(config)
    bridge = EnderLinkBridge(mc_adapter, qq_adapter, config.bridge)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass

    await bridge.start()
    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        pass
    finally:
        await bridge.stop()


def main(argv: list[str] | None = None) -> int:
    """CLI main function."""
    parser = argparse.ArgumentParser(description="EnderLink - MC (BE/JE) 与 QQ 双向互通桥接")
    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help="YAML 配置文件路径 (默认: config.yaml)",
    )
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    example_path = Path(__file__).resolve().parent / "config.example.yaml"

    if not config_path.exists():
        if example_path.is_file():
            shutil.copyfile(example_path, config_path)
            print(f"未检测到配置文件，已自动生成模板: {config_path}")
            print("请先编辑配置文件中的 MC 与 QQ 参数，然后重新运行 `python main.py`。")
            return 0
        print(f"配置文件不存在: {config_path}", file=sys.stderr)
        return 1

    config = load_config(config_path)
    setup_logging(level=config.logging.level, log_file=config.logging.file or None)
    logger = logging.getLogger("enderlink.main")
    logger.info("加载配置完成: MC=%s, QQ=%s", config.mc.mode, config.qq.adapter)

    try:
        asyncio.run(run_bridge(config))
    except KeyboardInterrupt:
        logger.info("收到退出信号，EnderLink 已关闭")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
