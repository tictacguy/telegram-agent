"""telegram-agent: talk to a coding agent through your own Telegram bot."""

from __future__ import annotations

import argparse
import contextlib
import json
import secrets
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__, store
from .api import Bot, TelegramError, split_text

PHOTO_LIMIT = 10 * 1024 * 1024
DOWNLOAD_LIMIT = 20 * 1024 * 1024
CAPTION_LIMIT = 1024
KEEP_POLLS = 50
UPDATES = ["message", "poll_answer"]


def inbox_dir() -> Path:
    return store.config_dir() / "inbox"


def bot_for(state: dict[str, Any], timeout: float = 30.0) -> Bot:
    return Bot(store.find_token(state), timeout=timeout)


def require_paired(state: dict[str, Any]) -> None:
    if not state.get("chat_id"):
        raise SystemExit("not paired yet: run `telegram-agent setup` first")


# ---------------------------------------------------------------- updates

def read_event(bot: Bot, update: dict[str, Any], state: dict[str, Any]) -> dict[str, Any] | None:
    """Turn an update into an event, or None if it is not from the paired user."""
    user_id = state.get("user_id")
    if "poll_answer" in update:
        ans = update["poll_answer"]
        poll = state.get("polls", {}).get(ans.get("poll_id"))
        if not poll or (ans.get("user") or {}).get("id") != user_id or not ans.get("option_ids"):
            return None
        chosen = [poll["options"][i] for i in ans["option_ids"] if i < len(poll["options"])]
        return {"type": "poll_answer", "question": poll["question"], "chosen": chosen}
    msg = update.get("message")
    if not msg:
        return None
    if (msg.get("chat") or {}).get("id") != state.get("chat_id"):
        return None
    if (msg.get("from") or {}).get("id") != user_id:
        return None
    event: dict[str, Any] = {"type": "message", "text": msg.get("text") or msg.get("caption") or ""}
    files = []
    if msg.get("photo"):
        files.append((max(msg["photo"], key=lambda p: p.get("file_size", 0)), ".jpg"))
    if msg.get("document"):
        doc = msg["document"]
        files.append((doc, Path(doc.get("file_name") or "file").suffix))
    for meta, suffix in files:
        if meta.get("file_size", 0) > DOWNLOAD_LIMIT:
            event.setdefault("notes", []).append("a file was too large to download")
            continue
        try:
            info = bot.call("getFile", {"file_id": meta["file_id"]})
            name = f"{msg['message_id']}-{secrets.token_hex(3)}{suffix}"
            path = bot.download(info["file_path"], inbox_dir() / name)
            event.setdefault("files", []).append(str(path))
        except TelegramError as err:
            event.setdefault("notes", []).append(f"could not download a file ({err.description})")
    if msg.get("voice") or msg.get("audio") or msg.get("video"):
        event.setdefault("notes", []).append("voice, audio and video are not supported")
    return event


def fetch(bot: Bot, state: dict[str, Any], timeout: int) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"timeout": timeout, "allowed_updates": UPDATES}
    if state.get("offset"):
        params["offset"] = state["offset"]
    try:
        updates = bot.call("getUpdates", params, timeout=timeout + 15)
    except TelegramError as err:
        if err.code == 409:
            raise SystemExit("Telegram says another client is reading this bot's updates "
                             "(a webhook or another program). Stop it and try again.") from None
        raise
    if not updates:
        return []
    events = []
    with store.edit() as fresh:  # polls sent meanwhile by another process are in here
        for update in updates:
            fresh["offset"] = update["update_id"] + 1
            event = read_event(bot, update, fresh)
            if event:
                events.append(event)
    state.update(fresh)
    return events


def print_events(events: list[dict[str, Any]], as_json: bool) -> None:
    for event in events:
        if as_json:
            print(json.dumps(event, ensure_ascii=False))
            continue
        if event["type"] == "poll_answer":
            print(f"[poll] {event['question']} -> {', '.join(event['chosen'])}")
        else:
            print(f"[message] {event['text']}".rstrip())
        for path in event.get("files", []):
            print(f"  file: {path}")
        for note in event.get("notes", []):
            print(f"  note: {note}")


# ---------------------------------------------------------------- commands

def cmd_setup(args: argparse.Namespace) -> int:
    state = store.load()
    if args.env_file:
        path = Path(args.env_file).expanduser().resolve()
        if not path.exists():
            raise SystemExit(f"{path} does not exist")
        state["env_file"] = str(path)
    bot = bot_for(state)
    me = bot.call("getMe")
    hook = bot.call("getWebhookInfo")
    if hook.get("url"):
        raise SystemExit("this bot has a webhook set, so it cannot read updates here. "
                         "Remove the webhook (deleteWebhook) and run setup again.")
    code = f"{secrets.randbelow(10**6):06d}"
    state.update({"bot_username": me.get("username"), "chat_id": None, "user_id": None,
                  "enabled": False})
    # Skip anything sent before this setup started.
    pending = bot.call("getUpdates", {"timeout": 0, "allowed_updates": UPDATES})
    if pending:
        state["offset"] = pending[-1]["update_id"] + 1
    store.save(state)
    print(f"Bot: @{me.get('username')}")
    print(f"Open https://t.me/{me.get('username')}?start={code} and press Start,")
    print(f"or send this to the bot: /start {code}")
    print(f"Waiting up to {args.timeout} seconds...")
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        wait = max(1, min(30, int(deadline - time.monotonic())))
        params: dict[str, Any] = {"timeout": wait, "allowed_updates": UPDATES}
        if state.get("offset"):
            params["offset"] = state["offset"]
        for update in bot.call("getUpdates", params, timeout=wait + 15):
            state["offset"] = update["update_id"] + 1
            msg = update.get("message") or {}
            chat = msg.get("chat") or {}
            if chat.get("type") == "private" and (msg.get("text") or "").strip() == f"/start {code}":
                state["chat_id"] = chat["id"]
                state["user_id"] = (msg.get("from") or {}).get("id")
                store.save(state)
                bot.call("sendMessage", {"chat_id": chat["id"],
                                         "text": "Paired. Turn me on with `telegram-agent on`."})
                print("Paired.")
                return 0
        store.save(state)
    print("No pairing message arrived. Run setup again.", file=sys.stderr)
    return 1


def cmd_on(args: argparse.Namespace) -> int:
    with store.edit() as state:
        require_paired(state)
        state["enabled"] = True
    bot_for(state).call("sendMessage", {"chat_id": state["chat_id"],
                                        "text": "Telegram mode is on: updates and questions come here."})
    print("on")
    return 0


def cmd_off(args: argparse.Namespace) -> int:
    state = store.load()
    if state.get("chat_id") and state.get("enabled"):
        try:
            bot_for(state).call("sendMessage", {"chat_id": state["chat_id"],
                                                "text": "Telegram mode is off."})
        except (TelegramError, SystemExit):
            pass
    with store.edit() as fresh:
        fresh["enabled"] = False
    print("off")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = store.load()
    on = bool(state.get("enabled") and state.get("chat_id"))
    if not args.quiet:
        paired = f"paired with @{state.get('bot_username')}" if state.get("chat_id") else "not paired"
        print(f"{'on' if on else 'off'} ({paired})")
    return 0 if on else 1


def _skip_if_off(state: dict[str, Any], if_on: bool) -> bool:
    return if_on and not state.get("enabled")


def cmd_send(args: argparse.Namespace) -> int:
    state = store.load()
    require_paired(state)
    if _skip_if_off(state, args.if_on):
        return 0
    text = " ".join(args.text) if args.text and args.text != ["-"] else sys.stdin.read()
    chunks = split_text(text)
    if not chunks:
        raise SystemExit("nothing to send")
    bot = bot_for(state)
    for chunk in chunks:
        bot.call("sendMessage", {"chat_id": state["chat_id"], "text": chunk,
                                 "disable_notification": args.silent})
    return 0


def cmd_photo(args: argparse.Namespace) -> int:
    state = store.load()
    require_paired(state)
    if _skip_if_off(state, args.if_on):
        return 0
    bot = bot_for(state, timeout=120)
    caption = args.caption or ""
    rest = ""
    if len(caption) > CAPTION_LIMIT:
        caption, rest = caption[:CAPTION_LIMIT], caption[CAPTION_LIMIT:]
    for raw in args.paths:
        path = Path(raw).expanduser()
        if not path.is_file():
            raise SystemExit(f"{path} is not a file")
        params = {"chat_id": state["chat_id"], "caption": caption or None}
        as_photo = path.stat().st_size <= PHOTO_LIMIT and not args.document
        try:
            if not as_photo:
                raise TelegramError("sendPhoto", "too large for a photo")
            bot.call("sendPhoto", params, files={"photo": path})
        except TelegramError as err:
            if as_photo and "PHOTO" not in err.description.upper():
                raise
            bot.call("sendDocument", params, files={"document": path})
        caption = ""
    for chunk in split_text(rest):
        bot.call("sendMessage", {"chat_id": state["chat_id"], "text": chunk})
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    state = store.load()
    require_paired(state)
    if _skip_if_off(state, args.if_on):
        return 0
    if not 2 <= len(args.options) <= 10:
        raise SystemExit("a poll needs between 2 and 10 options")
    if len(args.question) > 300 or any(len(o) > 100 for o in args.options):
        raise SystemExit("question up to 300 characters, options up to 100")
    # Take the receiving lock before sending, so a poll is never sent to a wait that cannot start.
    with store.receiving_lock() if args.wait is not None else contextlib.nullcontext():
        bot = bot_for(state)
        msg = bot.call("sendPoll", {
            "chat_id": state["chat_id"], "question": args.question,
            "options": [{"text": o} for o in args.options],
            "is_anonymous": False, "allows_multiple_answers": args.multiple})
        with store.edit() as fresh:
            polls = fresh.setdefault("polls", {})
            polls[msg["poll"]["id"]] = {"question": args.question, "options": args.options}
            for old in list(polls)[:-KEEP_POLLS]:
                del polls[old]
        if not args.no_hint:
            bot.call("sendMessage", {"chat_id": state["chat_id"], "disable_notification": True,
                                     "text": "Vote above, or reply with a message."})
        if args.wait is None:
            return 0
        return _receive(fresh, args.wait, args.json)


def _receive(state: dict[str, Any], timeout: int, as_json: bool) -> int:
    """Long-poll until something arrives. The caller holds the receiving lock."""
    bot = bot_for(state, timeout=70)
    deadline = None if timeout <= 0 else time.monotonic() + timeout
    while True:
        left = 50 if deadline is None else int(deadline - time.monotonic())
        if left <= 0:
            print("timeout", file=sys.stderr)
            return 2
        try:
            events = fetch(bot, state, min(50, left))
        except TelegramError as err:
            print(f"telegram error: {err}, retrying", file=sys.stderr)
            time.sleep(5)
            continue
        if events:
            print_events(events, as_json)
            return 0


def cmd_wait(args: argparse.Namespace) -> int:
    state = store.load()
    require_paired(state)
    with store.receiving_lock():
        return _receive(store.load(), args.timeout, args.json)


def cmd_inbox(args: argparse.Namespace) -> int:
    state = store.load()
    require_paired(state)
    with store.receiving_lock():
        events = fetch(bot_for(state), state, 0)
    print_events(events, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="telegram-agent", description=__doc__)
    p.add_argument("--version", action="version", version=f"telegram-agent {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("setup", help="check the token and pair the bot with your Telegram account")
    s.add_argument("--env-file", help=".env file that contains TG_TOKEN")
    s.add_argument("--timeout", type=int, default=300, help="seconds to wait for /start")
    s.set_defaults(func=cmd_setup)

    sub.add_parser("on", help="turn Telegram mode on").set_defaults(func=cmd_on)
    sub.add_parser("off", help="turn Telegram mode off").set_defaults(func=cmd_off)
    s = sub.add_parser("status", help="show whether Telegram mode is on (exit 0 if on)")
    s.add_argument("-q", "--quiet", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("send", help="send a message (text from arguments or stdin)")
    s.add_argument("text", nargs="*")
    s.add_argument("--silent", action="store_true", help="no notification sound")
    s.add_argument("--if-on", action="store_true", help="do nothing if Telegram mode is off")
    s.set_defaults(func=cmd_send)

    s = sub.add_parser("photo", help="send one or more images")
    s.add_argument("paths", nargs="+")
    s.add_argument("--caption")
    s.add_argument("--document", action="store_true", help="send as a file, uncompressed")
    s.add_argument("--if-on", action="store_true")
    s.set_defaults(func=cmd_photo)

    s = sub.add_parser("poll", help="ask a question with options")
    s.add_argument("question")
    s.add_argument("options", nargs="+")
    s.add_argument("--multiple", action="store_true", help="allow more than one answer")
    s.add_argument("--wait", type=int, metavar="SECONDS",
                   help="wait for the answer (0 = no limit)")
    s.add_argument("--no-hint", action="store_true")
    s.add_argument("--json", action="store_true")
    s.add_argument("--if-on", action="store_true")
    s.set_defaults(func=cmd_poll)

    s = sub.add_parser("wait", help="wait for your next message or vote, print it and exit")
    s.add_argument("--timeout", type=int, default=0, help="seconds (0 = no limit)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_wait)

    s = sub.add_parser("inbox", help="print what arrived since the last read, without waiting")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_inbox)
    return p


def main(argv: list[str] | None = None) -> int:
    # Lines must show up at once even when the output goes to a file or a pipe.
    sys.stdout.reconfigure(line_buffering=True)
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except TelegramError as err:
        print(f"telegram error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
