"""A small Telegram Bot API client built on the standard library.

The token is part of every request URL, so errors raised here never include the URL
or the token: callers only ever see the method name and Telegram's description.
"""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

API_ROOT = "https://api.telegram.org"


class TelegramError(Exception):
    """A request to Telegram failed. The message never contains the token."""

    def __init__(self, method: str, description: str, code: int | None = None):
        super().__init__(f"{method}: {description}")
        self.method = method
        self.description = description
        self.code = code


class Bot:
    def __init__(self, token: str, timeout: float = 30.0):
        if not token or ":" not in token:
            raise ValueError("this does not look like a bot token")
        self._token = token
        self.timeout = timeout

    def __repr__(self) -> str:  # never show the token
        return "Bot(<token hidden>)"

    def _url(self, method: str) -> str:
        return f"{API_ROOT}/bot{self._token}/{method}"

    def call(self, method: str, params: dict[str, Any] | None = None,
             files: dict[str, Path] | None = None, timeout: float | None = None) -> Any:
        if files:
            body, ctype = encode_multipart(params or {}, files)
        else:
            body = json.dumps(params or {}).encode()
            ctype = "application/json"
        req = urllib.request.Request(self._url(method), data=body,
                                     headers={"Content-Type": ctype}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as err:
            try:
                payload = json.loads(err.read().decode())
            except (ValueError, OSError):
                raise TelegramError(method, f"HTTP {err.code}", err.code) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as err:
            reason = getattr(err, "reason", err)
            raise TelegramError(method, f"network error ({type(reason).__name__})") from None
        if not payload.get("ok"):
            raise TelegramError(method, str(payload.get("description", "unknown error")),
                                payload.get("error_code"))
        return payload["result"]

    def download(self, file_path: str, dest: Path) -> Path:
        url = f"{API_ROOT}/file/bot{self._token}/{file_path}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                data = resp.read()
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError):
            raise TelegramError("download", "could not download the file") from None
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return dest


def encode_multipart(fields: dict[str, Any], files: dict[str, Path]) -> tuple[bytes, str]:
    boundary = "----telegram-agent-" + secrets.token_hex(12)
    parts: list[bytes] = []
    for name, value in fields.items():
        if value is None:
            continue
        if not isinstance(value, str):
            value = json.dumps(value)
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode()
            + value.encode() + b"\r\n")
    for name, path in files.items():
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        safe_name = path.name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        parts.append(
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
             f"filename=\"{safe_name}\"\r\nContent-Type: {ctype}\r\n\r\n").encode()
            + path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def split_text(text: str, limit: int = 4000) -> list[str]:
    """Split a message into chunks Telegram accepts, preferring line breaks."""
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    chunks.append(text)
    return chunks
