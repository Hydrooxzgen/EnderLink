"""Abstract base class for QQ adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from enderlink.models import AdapterStatus, ChatMessage

MessageHandler = Callable[[ChatMessage], Awaitable[None]]


class BaseQQAdapter(ABC):
    """Common interface for OneBot v11 and Official QQ bot adapters."""

    def __init__(self) -> None:
        self._message_handler: MessageHandler | None = None

    def set_message_handler(self, handler: MessageHandler) -> None:
        """Register async callback invoked when a QQ group message arrives."""
        self._message_handler = handler

    async def _emit_message(self, message: ChatMessage) -> None:
        """Dispatch a ChatMessage to the registered handler if present."""
        if self._message_handler is not None:
            await self._message_handler(message)

    @abstractmethod
    async def start(self) -> None:
        """Start the QQ adapter and begin listening for group messages."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop the QQ adapter and release all resources."""

    @abstractmethod
    async def send_group_message(self, text: str, group_id: str | None = None) -> bool:
        """Send a message to a specific QQ group or all configured groups when group_id is None."""

    @abstractmethod
    async def send_private_message(self, text: str, user_id: str | None = None) -> bool:
        """Send a private message to a specific QQ user or all configured users when user_id is None."""

    async def broadcast(self, text: str) -> bool:
        """Broadcast a message to configured QQ groups and private chat targets."""
        group_ok = await self.send_group_message(text)
        private_ok = await self.send_private_message(text)
        return bool(group_ok or private_ok)

    async def reply(self, msg: ChatMessage, text: str) -> bool:
        """Reply to the originating group or private chat."""
        if msg.chat_type == "private":
            return await self.send_private_message(text, user_id=msg.user_id)
        return await self.send_group_message(text, group_id=msg.group_id)

    @abstractmethod
    def get_status(self) -> AdapterStatus:
        """Return current connection status snapshot."""
