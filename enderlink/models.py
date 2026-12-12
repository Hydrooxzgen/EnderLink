"""Shared data models for EnderLink adapters and bridge core."""

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(slots=True)
class ChatMessage:
    """Unified chat message exchanged between MC and QQ adapters."""

    source: Literal["mc", "qq"]
    sender: str
    content: str
    chat_type: Literal["group", "private"] = "group"
    group_id: str | None = None
    user_id: str | None = None
    raw: dict[str, Any] | None = None


@dataclass(slots=True)
class PlayerListResult:
    """Online player list returned by an MC adapter."""

    online: int
    max_players: int | None = None
    players: list[str] = field(default_factory=list)
    note: str = ""


@dataclass(slots=True)
class AdapterStatus:
    """Runtime connection status snapshot of an adapter."""

    name: str
    connected: bool
    detail: str = ""
