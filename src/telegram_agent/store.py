"""Where telegram-agent keeps its state: one JSON file, readable only by you.

The bot token is never stored here. It is read from the environment (TG_TOKEN) or from
the .env file you point setup at, each time it is needed.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path
from typing import Any, Iterator

TOKEN_NAMES = ("TG_TOKEN", "TELEGRAM_AGENT_TOKEN")


def config_dir() -> Path:
    base = os.environ.get("TELEGRAM_AGENT_HOME")
    if base:
        return Path(base).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "telegram-agent"


def _ensure_dir() -> Path:
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def state_path() -> Path:
    return config_dir() / "state.json"


def load() -> dict[str, Any]:
    try:
        return json.loads(state_path().read_text())
    except FileNotFoundError:
        return {}


def save(state: dict[str, Any]) -> None:
    d = _ensure_dir()
    tmp = d / "state.json.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, state_path())


@contextlib.contextmanager
def edit() -> Iterator[dict[str, Any]]:
    """Change the state without losing what another process wrote meanwhile.

    A `wait` can run for hours while `poll`, `on` or `off` change the state, so every change
    re-reads the file under a lock and saves it before releasing the lock.
    """
    d = _ensure_dir()
    fd = os.open(d / "state.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        state = load()
        yield state
        save(state)
    finally:
        os.close(fd)


@contextlib.contextmanager
def receiving_lock() -> Iterator[None]:
    """Only one process may read updates at a time, or Telegram answers 409."""
    d = _ensure_dir()
    fd = os.open(d / "receive.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("another telegram-agent wait is already running") from None
        yield
    finally:
        os.close(fd)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        for sep in ("=", ":"):
            if sep in line:
                key, value = line.split(sep, 1)
                break
        else:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def find_token(state: dict[str, Any]) -> str:
    for name in TOKEN_NAMES:
        if os.environ.get(name):
            return os.environ[name]
    env_file = state.get("env_file")
    if env_file:
        path = Path(env_file).expanduser()
        if path.exists():
            values = read_env_file(path)
            for name in TOKEN_NAMES:
                if values.get(name):
                    return values[name]
    raise SystemExit(
        "no bot token found: set TG_TOKEN, or run `telegram-agent setup --env-file PATH` "
        "with a .env file that contains TG_TOKEN")
