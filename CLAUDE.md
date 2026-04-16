# claude-telegram-daemon — Setup Guide for Claude Code

This repo sets up a persistent Telegram bot that relays messages to Claude Code on your Mac. When you tell Claude Code to "set this up," follow the steps below in order.

**No plugins or Claude Code Channels required.** This is a standalone Python script that talks directly to Telegram and Claude Code's CLI. The user does not need to configure anything inside Claude Code itself.

---

## What you're building

A background service (launchd daemon) that:
- Watches your Telegram bot for incoming messages
- Passes each message to Claude Code in headless mode (runs Claude as a background command, no terminal window needed)
- Sends the reply back to Telegram
- Keeps running even when Claude Code is closed
- Supports **photo attachments both ways**: photos the user sends are saved to `inbox/` and read by Claude; Claude can ship files back by including `📎 SEND: <abs-path>` in its reply (images → inline photos, other file types → documents)

---

## Before starting — ask the user for:

1. Their **Telegram bot token** — they get this from [@BotFather](https://t.me/BotFather) on Telegram (create a new bot, copy the token it gives you)
2. Their **Telegram user ID** — they can get it by messaging [@userinfobot](https://t.me/userinfobot) on Telegram
3. Their preferred **bot label** — used to name the launchd service (e.g. `com.yourname.claude-telegram`). Default to `com.claude.telegram` if they don't have a preference.

Don't proceed until you have all three.

---

## Setup steps

**Step 1 — Create the virtual environment and install dependencies**

```bash
cd /path/to/this/repo
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Step 2 — Create the .env file**

Copy `.env.example` to `.env` and fill in the values the user provided:

```
TELEGRAM_BOT_TOKEN=<token from BotFather>
OWNER_CHAT_ID=<user's Telegram user ID>
```

**Step 3 — Create the access allowlist**

Copy `access.json.example` to `access.json`. Replace `YOUR_TELEGRAM_USER_ID` with the user's numeric Telegram user ID. This is the allowlist — only IDs listed here can interact with the bot.

**Step 4 — Create and install the launchd plist**

Copy `com.yourname.claude-telegram.plist.example` to a new file named after their chosen label (e.g. `com.yourname.claude-telegram.plist`).

Replace in the new file:
- Every `YOUR_USERNAME` → their macOS username (run `whoami` to get it)
- Every `YOUR_PROJECT_PATH` → the path from `/Users/USERNAME/` to this repo (e.g. `Developer/claude-telegram-daemon`)

Then install it:

```bash
cp <their-label>.plist ~/Library/LaunchAgents/<their-label>.plist
launchctl load ~/Library/LaunchAgents/<their-label>.plist
```

**Step 5 — Verify it's running**

```bash
launchctl list | grep claude-telegram
```

A result with a PID (not a `-`) means it's running. Then tell the user to send a message to their bot in Telegram — they should get a reply from Claude.

Watch the log live if needed:

```bash
tail -f logs/telegram_daemon.log
```

**Step 6 — Tell the user about photo/attachment support**

Briefly let them know:
- They can send photos to the bot (with or without a caption) — Claude will actually see and respond to the image.
- They can ask Claude to send them any file from their Mac ("send me the PDF on my desktop", "grab that screenshot"). Images arrive inline; other files arrive as downloadable documents.
- Photos they send are stored in `inbox/` and auto-deleted after 7 days or on `/reset`. Don't use it as long-term storage.

---

## Useful commands (for the user to know)

| What | Command |
|------|---------|
| Check daemon status | `launchctl list \| grep claude-telegram` |
| Watch logs live | `tail -f logs/telegram_daemon.log` |
| Stop the daemon | `launchctl unload ~/Library/LaunchAgents/<label>.plist` |
| Start it again | `launchctl load ~/Library/LaunchAgents/<label>.plist` |
| `/reset` in Telegram | Clears the Claude session, starts fresh |

---

## If something goes wrong

- **Bot not responding:** check `logs/telegram_daemon.log` for errors. Most common: wrong token, or `.venv` path in the plist doesn't match where you installed it.
- **"Conflict: terminated by other getUpdates request":** two daemon instances are running. Run `ps aux | grep telegram_daemon` and kill the stale one, then reload the plist.
- **Claude errors in the log:** verify Claude Code is installed at `~/.local/bin/claude` (`ls ~/.local/bin/claude`). If it's elsewhere, update `CLAUDE_BIN` at the top of `telegram_daemon.py`.
- **Unauthorized access attempt:** the daemon will DM you (via the bot) with the stranger's username and user ID. Add their ID to `access.json` if you want to let them in.

---

## Files the user should never commit

`.gitignore` already covers these, but worth knowing:
- `.env` — contains the bot token
- `access.json` — contains user IDs
- `sessions.json` — auto-generated, just session state
- `logs/` — runtime logs
