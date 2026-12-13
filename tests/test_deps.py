"""Tests for automatic Python and MCJE dependency detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from enderlink.config import JEConfig
from enderlink.deps import ensure_python_dependencies, find_missing_python_deps
from enderlink.mc.je_bot import MCJEAdapter


def test_find_missing_python_deps() -> None:
    assert find_missing_python_deps(("websockets", "httpx", "yaml")) == []
    assert find_missing_python_deps(("websockets", "__nonexistent_pkg_xyz__")) == [
        "__nonexistent_pkg_xyz__"
    ]


def test_ensure_python_dependencies_raises_when_auto_install_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "enderlink.deps.find_missing_python_deps",
        lambda required=(): ["websockets"],
    )
    with pytest.raises(RuntimeError, match="缺少 Python 依赖"):
        ensure_python_dependencies(tmp_path, auto_install=False)


def test_je_auto_install_default_and_detection(tmp_path: Path) -> None:
    assert JEConfig().auto_install is True

    adapter = MCJEAdapter(JEConfig(auto_install=False), bot_dir=tmp_path)
    assert adapter._missing_dependency_reason() == "node_modules 不存在"

    (tmp_path / "node_modules").mkdir()
    assert adapter._missing_dependency_reason() == "缺少 mineflayer 依赖"

    (tmp_path / "node_modules" / "mineflayer").mkdir()
    assert adapter._missing_dependency_reason() is None
