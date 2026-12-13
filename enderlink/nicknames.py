"""Persistent custom nickname mapping for QQ users."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

logger = logging.getLogger("enderlink.nicknames")

_MAX_NICKNAME_LEN = 24


class NicknameStore:
    """Stores user_id -> custom display nickname in a UTF-8 JSON file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._mapping: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            self._mapping = {}
            return
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            if not raw:
                self._mapping = {}
                return
            data = json.loads(raw)
            if isinstance(data, dict):
                self._mapping = {
                    str(k): str(v)
                    for k, v in data.items()
                    if str(k).strip() and str(v).strip()
                }
            else:
                self._mapping = {}
        except Exception as exc:
            logger.warning("读取昵称映射文件失败 (%s): %s", self.path, exc)
            self._mapping = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._mapping, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get(self, user_id: str | None) -> str | None:
        """Return custom nickname for user_id if bound."""
        if not user_id:
            return None
        return self._mapping.get(str(user_id))

    def set(self, user_id: str, nickname: str) -> str:
        """Validate, bind, and persist a custom nickname for user_id."""
        uid = str(user_id).strip()
        if not uid:
            raise ValueError("用户 ID 不能为空")
        clean = re.sub(r"[\r\n\t]+", " ", str(nickname)).strip()
        if not clean:
            raise ValueError("昵称不能为空")
        if len(clean) > _MAX_NICKNAME_LEN:
            raise ValueError(f"昵称长度不能超过 {_MAX_NICKNAME_LEN} 个字符")
        self._mapping[uid] = clean
        self._save()
        return clean

    def delete(self, user_id: str | None) -> bool:
        """Remove bound nickname for user_id if present."""
        if not user_id:
            return False
        uid = str(user_id)
        if uid not in self._mapping:
            return False
        del self._mapping[uid]
        self._save()
        return True
