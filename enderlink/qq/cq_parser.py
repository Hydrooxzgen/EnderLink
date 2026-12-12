"""CQ-code and OneBot v11 message segment parser."""

from __future__ import annotations

import re
from typing import Any

_CQ_PATTERN = re.compile(r"\[CQ:([a-zA-Z0-9_-]+)(?:,([^\]]*))?\]")

_SEGMENT_PLACEHOLDERS = {
    "image": "[图片]",
    "face": "[表情]",
    "mface": "[表情]",
    "bface": "[表情]",
    "sface": "[表情]",
    "record": "[语音]",
    "video": "[视频]",
    "forward": "[转发消息]",
    "file": "[文件]",
    "json": "[卡片消息]",
    "xml": "[卡片消息]",
    "reply": "[回复]",
    "share": "[分享]",
    "location": "[位置]",
}


def unescape_cq(text: str) -> str:
    """Unescape CQ-code entities back into plain characters."""
    if not text:
        return ""
    return (
        text.replace("&#91;", "[")
        .replace("&#93;", "]")
        .replace("&#44;", ",")
        .replace("&amp;", "&")
    )


def _parse_cq_params(raw_params: str | None) -> dict[str, str]:
    """Parse comma-separated key=value pairs inside a CQ tag."""
    params: dict[str, str] = {}
    if not raw_params:
        return params
    for item in raw_params.split(","):
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        params[k.strip()] = unescape_cq(v.strip())
    return params


def _format_segment(seg_type: str, data: dict[str, Any]) -> str:
    """Convert a single OneBot segment into Minecraft-friendly plain text."""
    seg_type = seg_type.lower()
    if seg_type == "text":
        return str(data.get("text") or "")
    if seg_type == "at":
        qq_val = str(data.get("qq") or "")
        if qq_val == "all":
            return "[@全体成员]"
        label = str(data.get("name") or qq_val)
        return f"[@{label}]" if label else "[@]"
    if seg_type == "reply":
        return "[回复] "
    if seg_type in _SEGMENT_PLACEHOLDERS:
        return _SEGMENT_PLACEHOLDERS[seg_type]
    return f"[{seg_type}]"


def parse_onebot_message(message: str | list[dict[str, Any]] | None) -> str:
    """Convert an OneBot v11 message (CQ string or segment array) into clean plain text."""
    if message is None:
        return ""

    if isinstance(message, list):
        parts: list[str] = []
        for seg in message:
            if not isinstance(seg, dict):
                continue
            seg_type = str(seg.get("type") or "")
            data = seg.get("data") or {}
            if seg_type:
                parts.append(_format_segment(seg_type, data))
        text = "".join(parts)
        return re.sub(r"\s+", " ", text).strip()

    raw = str(message)
    parts = []
    last_idx = 0
    for match in _CQ_PATTERN.finditer(raw):
        if match.start() > last_idx:
            parts.append(unescape_cq(raw[last_idx : match.start()]))
        cq_type = match.group(1)
        cq_params = _parse_cq_params(match.group(2))
        parts.append(_format_segment(cq_type, cq_params))
        last_idx = match.end()

    if last_idx < len(raw):
        parts.append(unescape_cq(raw[last_idx:]))

    return re.sub(r"\s+", " ", "".join(parts)).strip()
