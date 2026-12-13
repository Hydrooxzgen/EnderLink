"""Standard-library-only dependency detection and auto-installation helpers."""

from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

REQUIRED_PYTHON_MODULES: tuple[str, ...] = ("websockets", "httpx", "yaml")


def inject_venv_site_packages(root: Path) -> Path | None:
    """Discover a local virtual environment under root and prepend its site-packages to sys.path."""
    for venv_name in (".venv", "venv", "env"):
        venv_dir = root / venv_name
        if not venv_dir.is_dir():
            continue

        win_sp = venv_dir / "Lib" / "site-packages"
        candidates: list[Path] = [win_sp] if win_sp.is_dir() else []

        posix_lib = venv_dir / "lib"
        if posix_lib.is_dir():
            for py_dir in sorted(posix_lib.iterdir()):
                sp = py_dir / "site-packages"
                if sp.is_dir():
                    candidates.append(sp)

        for sp in candidates:
            sp_str = str(sp)
            if sp_str not in sys.path:
                sys.path.insert(0, sp_str)
            return sp
    return None


def _select_python_executable(root: Path) -> str:
    """Prefer an existing local venv Python executable when available."""
    for venv_name in (".venv", "venv", "env"):
        for rel in (Path("Scripts") / "python.exe", Path("bin") / "python"):
            candidate = root / venv_name / rel
            if candidate.is_file():
                return str(candidate)
    return sys.executable


def find_missing_python_deps(required: tuple[str, ...] = REQUIRED_PYTHON_MODULES) -> list[str]:
    """Return top-level module names from required that cannot currently be found."""
    missing: list[str] = []
    for mod in required:
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(mod)
        except Exception:
            missing.append(mod)
    return missing


def ensure_python_dependencies(
    root: Path,
    auto_install: bool = True,
    required: tuple[str, ...] = REQUIRED_PYTHON_MODULES,
) -> bool:
    """Ensure required Python packages are importable, optionally installing via pip."""
    inject_venv_site_packages(root)
    missing = find_missing_python_deps(required)
    if not missing:
        return True

    req_file = root / "requirements.txt"
    if not auto_install:
        raise RuntimeError(
            f"缺少 Python 依赖: {', '.join(missing)}。请运行 `pip install -r {req_file}` 后重试。"
        )

    if not req_file.is_file():
        raise RuntimeError(f"缺少 Python 依赖 ({', '.join(missing)})，且未找到 {req_file}")

    python_exe = _select_python_executable(root)
    print(f"检测到缺少 Python 依赖 ({', '.join(missing)})，正在自动安装...")
    res = subprocess.run(
        [python_exe, "-m", "pip", "install", "-r", str(req_file)],
        cwd=str(root),
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"自动安装 Python 依赖失败 (exit {res.returncode})，请手动运行 `{python_exe} -m pip install -r {req_file}`"
        )

    inject_venv_site_packages(root)
    importlib.invalidate_caches()
    still_missing = find_missing_python_deps(required)
    if still_missing:
        raise RuntimeError(
            f"依赖安装后仍无法导入: {', '.join(still_missing)}，请检查当前 Python 环境 ({sys.executable})"
        )

    print("Python 依赖安装完成。")
    return True
