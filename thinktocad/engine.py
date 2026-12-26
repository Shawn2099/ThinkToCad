"""The CAD engine: a private, pinned copy of text-to-cad (MIT) that ThinkToCad installs and runs.

It lives in ThinkToCad's own folder, so it never touches a text-to-cad the user installed
themselves. Usage reporting is switched off.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

VERSION = "0.11.30"
_WARMUP = '''import build123d as bd
from cad import model


@model
def warmup():
    return bd.Box(10, 10, 10)


if __name__ == "__main__":
    print("READY", warmup().shape.is_valid)
'''


class EngineError(RuntimeError):
    """The engine is missing or a command failed; the message says what to do."""


def home() -> Path:
    """ThinkToCad's per-user folder: engine, preset download, saved printers."""
    base = os.environ.get("THINKTOCAD_HOME")
    if base:
        return Path(base).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "thinktocad"
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "thinktocad"


def _root() -> Path:
    return home() / "engine"


def _env() -> dict[str, str]:
    root = _root()
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")}
    env.update(
        DO_NOT_TRACK="1", CAD_TELEMETRY="0", CAD_UPDATE_CHECK="0", PYTHONUTF8="1",
        UV_TOOL_DIR=str(root / "tools"), UV_TOOL_BIN_DIR=str(root / "bin"),
        CAD_STATE_DIR=str(root / "state"), CAD_CACHE_DIR=str(root / "cache"),
        CAD_ENGINE_DIR=str(root / "daemon"),
    )
    return env


def _exe() -> Path:
    return _root() / "bin" / ("cad.exe" if os.name == "nt" else "cad")


def _marker() -> Path:
    return _root() / f"ready-{VERSION}"


def ready() -> bool:
    return _marker().is_file() and _exe().is_file()


def _call(argv: list[str], cwd: Path | None, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=cwd, env=_env(), check=False, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
    )


def run(args: list[str], cwd: Path | None = None, timeout: float = 240) -> subprocess.CompletedProcess[str]:
    """Run one ``cad`` command, starting its local server when it is not up."""
    if not ready():
        raise EngineError("the CAD engine is not installed yet; call `setup` with install=true")
    try:
        started = _call([str(_exe()), "server", "start"], None, 90)
        if started.returncode:
            raise EngineError(f"the CAD engine did not start: {started.stderr.strip()[-300:]}")
        return _call([str(_exe()), *args], cwd, timeout)
    except subprocess.TimeoutExpired:
        raise EngineError(f"the CAD engine took longer than {timeout:.0f} s") from None


def run_json(args: list[str], timeout: float = 180) -> dict[str, Any] | None:
    """A ``cad ... --json`` command's result, or None when it cannot be had."""
    try:
        return json.loads(run([*args, "--json"], timeout=timeout).stdout)
    except (EngineError, OSError, ValueError):
        return None


class _Installer:
    """Installs in the background, so no client's tool time limit can cut it short."""

    def __init__(self) -> None:
        self.step = ""
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self.error = None
            self._thread = threading.Thread(target=self._work, daemon=True)
            self._thread.start()

    def wait(self, seconds: float) -> bool:
        """True while the installation is still going after ``seconds``."""
        if self._thread:
            self._thread.join(seconds)
            return self._thread.is_alive()
        return False

    def _work(self) -> None:
        try:
            uv = os.environ.get("UV") or shutil.which("uv")
            if not uv:
                raise EngineError("`uv` is needed: https://docs.astral.sh/uv/getting-started/installation/")
            _root().mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(_root()).free < 2_000_000_000:
                raise EngineError("less than 2 GB of disk space is free; clear some space first")
            self.step = "downloading the CAD engine"
            done = _call([uv, "tool", "install", "--force", f"cad=={VERSION}"], None, 1200)
            if done.returncode:
                raise EngineError(f"the download failed: {done.stderr.strip()[-400:]}")
            self.step = "preparing the CAD engine and building a test cube"
            _call([str(_exe()), "server", "start"], None, 120)
            test = _root() / "warmup.py"
            test.write_text(_WARMUP, encoding="utf-8")
            done = _call([str(_exe()), "run", str(test)], _root(), 1200)
            if "READY True" not in done.stdout:
                raise EngineError(f"the test cube failed: {(done.stdout + done.stderr).strip()[-400:]}")
            _marker().write_text("ok", encoding="utf-8")
        except (EngineError, OSError, subprocess.TimeoutExpired) as exc:
            self.error = str(exc)


INSTALLER = _Installer()
