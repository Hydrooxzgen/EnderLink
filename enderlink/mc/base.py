"""Abstract base class for Minecraft adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from enderlink.models import AdapterStatus, ChatMessage, PlayerListResult

MessageHandler = Callable[[ChatMessage], Awaitable[None]]


class BaseMCAdapter(ABC):
    """Common interface for MCBE and MCJE adapters."""

    def __init__(self) -> None:
        self._message_handler: MessageHandler | None = None

    def set_message_handler(self, handler: MessageHandler) -> None:
        """Register async callback invoked when an in-game chat message arrives."""
        self._message_handler = handler

    async def _emit_message(self, message: ChatMessage) -> None:
        """Dispatch a ChatMessage to the registered handler if present."""
        if self._message_handler is not None:
            await self._message_handler(message)

    @abstractmethod
    async def start(self) -> None:
        """Start the adapter and begin listening for game events."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop the adapter and release all resources."""

    @abstractmethod
    async def send_message(self, text: str) -> bool:
        """Send a chat message into Minecraft. Returns True if at least one target accepted it."""

    @abstractmethod
    async def get_players(self) -> PlayerListResult:
        """Query currently online players."""

    @abstractmethod
    def get_status(self) -> AdapterStatus:
        """Return current connection status snapshot."""
