"""Configuration dataclasses and YAML loader for EnderLink."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

import yaml


@dataclass
class BEConfig:
    """Minecraft Bedrock Edition WebSocket server configuration."""

    host: str = "0.0.0.0"
    port: int = 8800
    send_mode: Literal["me", "tellraw"] = "me"
    handshake_delay: float = 1.0
    command_timeout: float = 10.0
    notify_on_connect: bool = True
    server_name: str = "EnderLink"


@dataclass
class JEConfig:
    """Minecraft Java Edition mineflayer bot configuration."""

    host: str = "127.0.0.1"
    port: int = 25565
    username: str = "EnderLinkBot"
    auth: Literal["offline", "microsoft"] = "offline"
    version: str = ""
    reconnect_delay: float = 5.0
    exclude_self_from_list: bool = True
    auto_install: bool = True
    fabric_spoof: bool = True
    node_path: str = "node"


@dataclass
class MCConfig:
    """Minecraft adapter selection and sub-configs."""

    mode: Literal["be", "je"] = "be"
    be: BEConfig = field(default_factory=BEConfig)
    je: JEConfig = field(default_factory=JEConfig)


@dataclass
class OneBotConfig:
    """OneBot v11 WebSocket configuration."""

    mode: Literal["reverse_ws", "forward_ws"] = "reverse_ws"
    host: str = "0.0.0.0"
    port: int = 8080
    path: str = "/onebot/v11/ws"
    ws_url: str = "ws://127.0.0.1:3001"
    access_token: str = ""
    group_ids: list[int | str] = field(default_factory=list)
    user_ids: list[int | str] = field(default_factory=list)
    reconnect_delay: float = 5.0


@dataclass
class OfficialQQConfig:
    """QQ Official Bot API configuration."""

    app_id: str = ""
    app_secret: str = ""
    sandbox: bool = False
    group_openids: list[str] = field(default_factory=list)
    user_openids: list[str] = field(default_factory=list)
    intents: int = 1 << 25
    passive_reply_ttl: int = 280


@dataclass
class QQConfig:
    """QQ adapter selection and sub-configs."""

    adapter: Literal["onebot_v11", "official"] = "official"
    onebot_v11: OneBotConfig = field(default_factory=OneBotConfig)
    official: OfficialQQConfig = field(default_factory=OfficialQQConfig)


@dataclass
class BridgeConfig:
    """Bridge formatting, command, and safety configuration."""

    mc_to_qq_format: str = "[MC] <{sender}> {message}"
    qq_to_mc_format: str = "[QQ] <{sender}> {message}"
    system_prefix: str = "[系统]"
    command_prefix: str = "#"
    ignore_prefixes: list[str] = field(default_factory=list)
    max_message_length: int = 500
    echo_guard_ttl: float = 10.0


@dataclass
class LoggingConfig:
    """Logging configuration."""

    level: str = "INFO"
    file: str = "logs/enderlink.log"


@dataclass
class WebUIConfig:
    """Built-in HTML configuration WebUI server settings."""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8880
    open_browser: bool = False


@dataclass
class AppConfig:
    """Root application configuration."""

    mc: MCConfig = field(default_factory=MCConfig)
    qq: QQConfig = field(default_factory=QQConfig)
    bridge: BridgeConfig = field(default_factory=BridgeConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    webui: WebUIConfig = field(default_factory=WebUIConfig)


def _merge_dataclass(cls: type[Any], data: dict[str, Any] | None) -> Any:
    """Instantiate a dataclass by merging matching keys from a YAML dict."""
    if not data:
        return cls()
    valid_names = {f.name for f in fields(cls)}
    kwargs = {k: v for k, v in data.items() if k in valid_names and v is not None}
    return cls(**kwargs)


def config_from_dict(raw: dict[str, Any]) -> AppConfig:
    """Validate and construct an AppConfig from a plain mapping."""
    if not isinstance(raw, dict):
        raise ValueError("配置根节点必须是映射 (dict)")

    mc_raw = raw.get("mc") or {}
    qq_raw = raw.get("qq") or {}

    mc_cfg = MCConfig(
        mode=str(mc_raw.get("mode", "be")).lower(),  # type: ignore[arg-type]
        be=_merge_dataclass(BEConfig, mc_raw.get("be")),
        je=_merge_dataclass(JEConfig, mc_raw.get("je")),
    )
    qq_cfg = QQConfig(
        adapter=str(qq_raw.get("adapter", "official")).lower(),  # type: ignore[arg-type]
        onebot_v11=_merge_dataclass(OneBotConfig, qq_raw.get("onebot_v11")),
        official=_merge_dataclass(OfficialQQConfig, qq_raw.get("official")),
    )
    bridge_cfg = _merge_dataclass(BridgeConfig, raw.get("bridge"))
    logging_cfg = _merge_dataclass(LoggingConfig, raw.get("logging"))
    webui_cfg = _merge_dataclass(WebUIConfig, raw.get("webui"))

    if mc_cfg.mode not in ("be", "je"):
        raise ValueError(f"不支持的 mc.mode: {mc_cfg.mode!r}，可选值为 'be' 或 'je'")
    if mc_cfg.be.send_mode not in ("me", "tellraw"):
        raise ValueError(f"不支持的 mc.be.send_mode: {mc_cfg.be.send_mode!r}，可选值为 'me' 或 'tellraw'")
    if qq_cfg.adapter not in ("onebot_v11", "official"):
        raise ValueError(f"不支持的 qq.adapter: {qq_cfg.adapter!r}，可选值为 'onebot_v11' 或 'official'")
    if qq_cfg.onebot_v11.mode not in ("reverse_ws", "forward_ws"):
        raise ValueError(
            f"不支持的 qq.onebot_v11.mode: {qq_cfg.onebot_v11.mode!r}，可选值为 'reverse_ws' 或 'forward_ws'"
        )

    for label, port_val in (
        ("mc.be.port", mc_cfg.be.port),
        ("mc.je.port", mc_cfg.je.port),
        ("qq.onebot_v11.port", qq_cfg.onebot_v11.port),
        ("webui.port", webui_cfg.port),
    ):
        port_int = int(port_val)
        if not (1 <= port_int <= 65535):
            raise ValueError(f"{label} 必须在 1~65535 之间，当前为 {port_val}")

    return AppConfig(
        mc=mc_cfg,
        qq=qq_cfg,
        bridge=bridge_cfg,
        logging=logging_cfg,
        webui=webui_cfg,
    )


def config_to_dict(cfg: AppConfig) -> dict[str, Any]:
    """Serialize an AppConfig instance to a plain nested dictionary."""
    return asdict(cfg)


def load_config(path: str | Path) -> AppConfig:
    """Load and validate an AppConfig from a YAML file."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {cfg_path}")

    with cfg_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    return config_from_dict(raw)


def save_config(cfg: AppConfig, path: str | Path) -> None:
    """Persist an AppConfig instance to a YAML file in UTF-8."""
    cfg_path = Path(path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    data = config_to_dict(cfg)
    with cfg_path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
