#!/usr/bin/env python3
"""
Telegram Daemon — long-poll Telegram and relay messages to headless Claude.

Runs as a persistent launchd service on macOS, independent of whether Claude
Code is open.

Architecture:
    Telegram Bot API  <--long-poll-->  this daemon  --spawns-->  claude -p "<msg>"
          ^                                 |                          |
          |                                 v                          |
          +------- sendMessage <------- reply text <------- stdout <----+
"""

import asyncio
import json
import logging
import os
import subprocess
import uuid
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

# ─────────────────────────── paths and config ───────────────────────────

DAEMON_DIR = Path(__file__).parent
load_dotenv(DAEMON_DIR / ".env")  # load before any os.environ reads below

SESSIONS_FILE = DAEMON_DIR / "sessions.json"
LOG_FILE = DAEMON_DIR / "logs" / "telegram_daemon.log"

CLAUDE_BIN = Path.home() / ".local" / "bin" / "claude"
CLAUDE_TIMEOUT_SEC = 300
TELEGRAM_MAX_MSG_LEN = 4096

# Telegram user ID for the bot owner — unauthorized-access notifications
# get sent here. Set via OWNER_CHAT_ID in your .env file.
# For 1-on-1 DMs with a bot, chat_id == user_id, so this works as a send target.
OWNER_CHAT_ID = int(os.environ.get("OWNER_CHAT_ID", "0"))

# Appended to Claude's system prompt on every message — teaches Claude it's
# replying over Telegram on a phone, not in a terminal. Keeps replies short,
# conversational, and free of markdown that Telegram won't render nicely.
TELEGRAM_SYSTEM_PROMPT = (
    "You are replying to a message over Telegram on the user's phone, not in a terminal. "
    "Keep replies short — usually 2-4 sentences. Lead with the answer. "
    "No markdown tables, no code fences unless the user explicitly asks for code. "
    "No trailing summaries or recaps. Match the user's energy: direct, casual. "
    "If a reply would need to be long, ask if they want the "
    "full version instead of dumping it."
)


# ─────────────────────────── logging ───────────────────────────

LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        # StreamHandler removed: launchd already captures stdout → LOG_FILE via
        # StandardOutPath. Having both would write each line twice.
        # logging.StreamHandler(),
    ],
)
log = logging.getLogger("telegram-daemon")

# httpx and telegram are chatty — quiet them down so our logs stay readable
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)


# ─────────────────────────── concurrency ───────────────────────────

# One asyncio.Lock per chat_id. Serializes messages within a single
# conversation (so two rapid-fire messages don't race), while allowing
# different chats to process in parallel.
_chat_locks: dict[int, asyncio.Lock] = {}

# Lock for atomic reads/writes of sessions.json
_sessions_lock = asyncio.Lock()


def get_chat_lock(chat_id: int) -> asyncio.Lock:
    """Lazily create a lock for this chat_id on first use inside the event loop."""
    if chat_id not in _chat_locks:
        _chat_locks[chat_id] = asyncio.Lock()
    return _chat_locks[chat_id]


# ─────────────────────────── access control ───────────────────────────

ACCESS_FILE = DAEMON_DIR / "access.json"

def load_access() -> dict:
    """Read access.json fresh each call — edits take effect live without restart."""
    if not ACCESS_FILE.exists():
        return {"allowFrom": []}
    return json.loads(ACCESS_FILE.read_text())


def is_allowed(sender_id: int, access: dict) -> bool:
    """Check if a Telegram user ID is in the allowlist."""
    return str(sender_id) in access.get("allowFrom", [])


# ─────────────────────────── sessions ───────────────────────────

def load_sessions() -> dict[str, str]:
    """Return the chat_id → claude session_id map."""
    if not SESSIONS_FILE.exists():
        return {}
    return json.loads(SESSIONS_FILE.read_text())


def save_sessions(sessions: dict[str, str]) -> None:
    SESSIONS_FILE.write_text(json.dumps(sessions, indent=2))


async def get_session_id(chat_id: int) -> str | None:
    """Look up the existing Claude session UUID for a chat, or None if first contact."""
    async with _sessions_lock:
        return load_sessions().get(str(chat_id))


async def set_session_id(chat_id: int, session_id: str) -> None:
    """Persist a new chat_id → session_id mapping."""
    async with _sessions_lock:
        sessions = load_sessions()
        sessions[str(chat_id)] = session_id
        save_sessions(sessions)


# ─────────────────────────── headless Claude ───────────────────────────

async def ask_claude(message: str, chat_id: int) -> str:
    """
    Send `message` to headless Claude. Resumes an existing session for this chat
    if one exists, otherwise creates a new one with a fresh UUID we control.
    Returns the reply text.
    """
    session_id = await get_session_id(chat_id)

    # Base command: print mode, JSON output so we can detect errors cleanly.
    # Passing args as a list means no shell is invoked — `message` cannot be
    # interpreted as shell metacharacters.
    args: list[str] = [
        str(CLAUDE_BIN),
        "-p",
        message,
        "--output-format",
        "json",
        "--append-system-prompt",
        TELEGRAM_SYSTEM_PROMPT,
    ]

    # --dangerously-skip-permissions: headless Claude has no TTY, so there's
    # no way to show permission prompts. Without this, destructive ops (Write,
    # Edit, Bash that mutates) are blocked. Set SKIP_PERMISSIONS=true in .env
    # to enable — only safe if your allowlist is strict (owner-only access).
    if os.environ.get("SKIP_PERMISSIONS", "").lower() in ("true", "1", "yes"):
        args.append("--dangerously-skip-permissions")

    new_uuid: str | None = None
    if session_id is None:
        # First message from this chat — create a new session with a UUID we own
        new_uuid = str(uuid.uuid4())
        args += ["--session-id", new_uuid]
        log.info(f"chat {chat_id}: new session {new_uuid}")
    else:
        args += ["--resume", session_id]
        log.info(f"chat {chat_id}: resuming session {session_id}")

    try:
        # subprocess.run is blocking — offload to a thread so the event loop
        # stays free to handle other chats in parallel.
        result = await asyncio.to_thread(
            subprocess.run,
            args,
            capture_output=True,
            text=True,
            timeout=CLAUDE_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        log.error(f"chat {chat_id}: claude timed out after {CLAUDE_TIMEOUT_SEC}s")
        return "⏱️ Sorry, that took too long. Try breaking it into smaller pieces."

    if result.returncode != 0:
        err = (result.stderr or "")[:500]
        log.error(f"chat {chat_id}: claude exited {result.returncode}: {err}")
        return f"⚠️ Claude errored (exit {result.returncode}). Check the daemon log."

    # Parse JSON output — shape: {"result": "...", "is_error": bool, "session_id": "...", ...}
    stdout_text = result.stdout or ""
    try:
        response = json.loads(stdout_text)
        result_text = (response.get("result") or "").strip()
        if response.get("is_error"):
            log.error(f"chat {chat_id}: claude reported is_error=true: {result_text[:200]}")
    except json.JSONDecodeError:
        log.error(f"chat {chat_id}: failed to parse claude JSON, falling back to raw")
        result_text = stdout_text.strip()

    # Persist the mapping after the first successful exchange
    if session_id is None and new_uuid is not None:
        await set_session_id(chat_id, new_uuid)

    return result_text or "(Claude returned an empty reply.)"


# ─────────────────────────── Telegram handlers ───────────────────────────

async def send_chunked(update: Update, text: str) -> None:
    """Telegram caps messages at 4096 chars — split longer replies across messages."""
    if not update.message:
        return
    for i in range(0, len(text), TELEGRAM_MAX_MSG_LEN):
        await update.message.reply_text(text[i : i + TELEGRAM_MAX_MSG_LEN])


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Main handler: access check → per-chat lock → headless Claude → reply."""
    msg = update.message
    if not msg or not msg.text or not msg.from_user:
        return

    chat_id = msg.chat.id
    sender_id = msg.from_user.id
    username = msg.from_user.username or "unknown"

    log.info(f"← chat {chat_id} from @{username} ({sender_id}): {msg.text[:80]}")

    if not is_allowed(sender_id, load_access()):
        await handle_unauthorized(update, sender_id, chat_id, username)
        return

    # Serial per chat, parallel across chats
    async with get_chat_lock(chat_id):
        try:
            reply = await ask_claude(msg.text, chat_id)
            await send_chunked(update, reply)
            log.info(f"→ chat {chat_id}: sent {len(reply)} chars")
        except Exception:
            log.exception(f"chat {chat_id}: unhandled error in on_message")
            await msg.reply_text("💥 Daemon error. Check the logs.")


async def on_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/reset command — clear the Claude session for this chat."""
    if not update.message or not update.message.from_user:
        return

    chat_id = update.message.chat.id
    sender_id = update.message.from_user.id

    if not is_allowed(sender_id, load_access()):
        return  # Silently ignore /reset from unauthorized users

    await reset_session(update, chat_id)


async def reset_session(update: Update, chat_id: int) -> None:
    """Clear the Claude session for this chat — /reset command handler."""
    # Delete the mapping under the lock so two rapid /reset commands can't race.
    async with _sessions_lock:
        sessions = load_sessions()
        had_session = str(chat_id) in sessions
        sessions.pop(str(chat_id), None)
        save_sessions(sessions)

    log.info(f"chat {chat_id}: session reset (had_session={had_session})")

    if not update.message:
        return

    # Playful if there was actually something to reset, softer if not.
    if had_session:
        await update.message.reply_text("🧠✨ Memory wiped. Fresh start!")
    else:
        await update.message.reply_text("Already fresh — nothing to reset ✨")


async def handle_unauthorized(
    update: Update, sender_id: int, chat_id: int, username: str
) -> None:
    """
    Handle a message from someone not in the allowlist.

    Strategy: silent drop + notify owner.
      - The stranger gets NO reply — the bot appears dead to them, so they
        don't even know it exists. Most private option.
      - The owner gets a Telegram DM from the bot ("someone just tried to DM you")
        so they're aware and can add them to the allowlist if they recognize them.
    """
    if not update.message:
        return

    msg_text = update.message.text or "(no text)"

    # Log it loudly so it also shows up in daemon logs during debugging
    log.warning(
        f"🚨 unauthorized DM from @{username} ({sender_id}) chat {chat_id}: {msg_text[:100]}"
    )

    if not OWNER_CHAT_ID:
        return  # No owner configured — skip notification

    # Send the owner a heads-up via the bot itself. update.get_bot() gives us the Bot
    # instance, which can send messages to any chat — here, the owner's own chat.
    try:
        await update.get_bot().send_message(
            chat_id=OWNER_CHAT_ID,
            text=(
                f"⚠️ Unauthorized DM attempt\n\n"
                f"From: @{username}\n"
                f"User ID: {sender_id}\n"
                f"Chat ID: {chat_id}\n\n"
                f"Message:\n{msg_text[:500]}\n\n"
                f"To allow them, add {sender_id} to allowFrom in access.json."
            ),
        )
    except Exception:
        log.exception("failed to notify owner about unauthorized DM")
    # Stranger gets nothing — no reply. The bot appears offline to them.


# ─────────────────────────── main ───────────────────────────

def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        log.error("TELEGRAM_BOT_TOKEN not set. Copy .env.example to .env and fill it in.")
        raise SystemExit(1)

    log.info("telegram-daemon starting — long-polling")

    # Force HTTP/1.1 — python-telegram-bot v22 uses HTTP/2 by default, which
    # multiplexes requests over one socket. Under a rapid retry loop this causes
    # Telegram to see two simultaneous getUpdates requests and raise Conflict.
    # HTTP/1.1 enforces one-request-per-connection, eliminating the ambiguity.
    request = HTTPXRequest(http_version="1.1")
    app = Application.builder().token(token).request(request).build()
    app.add_handler(CommandHandler("reset", on_reset))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    # run_polling manages the long-poll loop, offset tracking, and graceful shutdown
    app.run_polling(
        drop_pending_updates=True,  # ignore queued messages from when daemon was off
        allowed_updates=["message"],
    )


if __name__ == "__main__":
    main()
