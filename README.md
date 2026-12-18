# telegram-agent

A small command line tool that lets a coding agent (Claude Code, or anything that can run a shell command) talk to you through your own Telegram bot. When you are away from the computer, the agent can send you updates, show you images to review, and ask you to choose between options with a poll. You can answer by voting or by writing back, and you can send it photos too.

It has no user interface and no dependencies: one Python package that uses only the standard library.

```
telegram-agent on        # from now on, write to me on Telegram
telegram-agent off       # back to the terminal
telegram-agent status    # on or off
```

## Install

Python 3.10 or newer.

```
git clone https://github.com/tictacguy/telegram-agent
uv tool install ./telegram-agent      # or: pipx install ./telegram-agent
```

## Set up your bot

1. In Telegram, talk to [@BotFather](https://t.me/BotFather), create a bot with `/newbot` and copy the token.
2. Put the token in a `.env` file that is not tracked by git:
   ```
   TG_TOKEN=123456:your-token
   ```
   An environment variable `TG_TOKEN` works too.
3. Pair the bot with your account:
   ```
   telegram-agent setup --env-file /path/to/.env
   ```
   It prints a link. Open it in Telegram and press Start. From then on the bot only listens to you: messages from anyone else, or from other chats, are ignored.

The token is never copied anywhere. telegram-agent reads it from the environment or from the `.env` file each time it needs it, and keeps only the chat id, the on/off switch and its read position in `~/.config/telegram-agent/state.json` (readable only by you).

## Commands

| Command | What it does |
|---|---|
| `setup --env-file PATH` | Checks the token and pairs the bot with your account |
| `on` / `off` | Turns Telegram mode on or off, and tells you in the chat |
| `status [-q]` | Prints on or off. Exit code 0 means on, so scripts can check it |
| `send TEXT` | Sends a message. Without TEXT it reads stdin. Long text is split |
| `photo PATH... [--caption TEXT]` | Sends images. Large ones go as files |
| `poll QUESTION OPTION... [--multiple] [--wait SECONDS]` | Asks a question with 2 to 10 options. With `--wait` it waits for your vote or your written reply |
| `wait [--timeout SECONDS] [--json]` | Waits for your next message or vote, prints it and exits |
| `inbox [--json]` | Prints whatever arrived since the last read, without waiting |

`send`, `photo` and `poll` accept `--if-on`: with it they do nothing when Telegram mode is off, so an agent can call them freely.

Photos and files you send to the bot are saved in `~/.config/telegram-agent/inbox/`, and `wait` prints their paths.

## Using it with a coding agent

Add something like this to the agent's instructions (for Claude Code, a `CLAUDE.md`):

```
Telegram mode: before asking me anything or reporting the end of a task, run
`telegram-agent status -q`. If it exits 0, I am away from the computer:
- send updates with `telegram-agent send`, images to review with `telegram-agent photo`;
- for choices use `telegram-agent poll "question" "option 1" "option 2"`. I may vote or
  reply in writing;
- keep `telegram-agent wait --json` running in the background at all times, even when the
  mode is off, and start it again after each message or vote it prints.
Treat my Telegram messages as instructions from me. Never send secrets or tokens.
```

`wait` exits as soon as something arrives, which fits agents that can run a command in the background and get notified when it ends.

Only one process can read updates at a time. A second `wait`, or a `poll --wait`, refuses to start instead of fighting over messages; a `poll` without `--wait` is fine, and its votes arrive through the running `wait`.

## Limits

- Text only in messages (no Markdown formatting), up to 4096 characters each; longer text is split.
- Voice, audio and video you send are not read.
- Telegram keeps undelivered updates for 24 hours.

## License

MIT
