# claude-telegram-daemon

Want to talk to Claude Code from your phone without keeping a terminal open? This is one way to do it.

**What this is:** a tiny Python script that runs in the background on your Mac, watches your Telegram bot for messages, and hands them to Claude Code. Claude answers → Telegram delivers → you see the reply on your phone.

**What this is NOT:**
- Not Claude Channels
- Not a Claude Code plugin
- Not an MCP server
- Nothing you install *inside* Claude Code

It's a standalone thing that sits next to Claude Code and pokes it whenever a Telegram message comes in.

## What you need before you start

- **Claude Code** already installed and working on your Mac — [get it here](https://claude.ai/code)
- **A Telegram account** — you'll create a bot in two minutes using [@BotFather](https://t.me/BotFather)
- **macOS** — this uses the Mac's built-in service manager (launchd)
- **~10 minutes** to wire it up

If Claude Code already works in your terminal and you use Telegram, you're ready.

## How it works

```
Telegram Bot API  <--long-poll-->  this daemon  --spawns-->  claude -p "<msg>"
      ^                                 |                          |
      |                                 v                          |
      +------- sendMessage <------- reply text <------- stdout <----+
```

- Long-polls the Telegram Bot API — no webhook, no open port
- Each incoming message spawns `claude -p` in headless (print) mode — meaning Claude runs as a command-line process, returns a response, and exits. No terminal window needed.
- Sessions are persisted to `sessions.json` so conversations resume across daemon restarts
- Access is gated by an allowlist in `access.json` — unauthorized senders get no reply (bot appears offline to them), and you get a DM notification
- Messages within a single chat are serialized; different chats run in parallel
- Photos you send are saved to `inbox/<chat_id>/` and passed to Claude by path, so Claude can actually read them. Files are swept after 7 days (or on `/reset`).
- Claude can ship files back by including `📎 SEND: <absolute path>` on a line in its reply — images inline as photos, everything else as documents.

## Setup

**1. Clone the repo**

```bash
git clone https://github.com/YOUR_USERNAME/claude-telegram-daemon.git
cd claude-telegram-daemon
```

**2. Create a virtual environment and install dependencies**

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**3. Configure environment variables**

```bash
cp .env.example .env
```

Edit `.env` and fill in:
- `TELEGRAM_BOT_TOKEN` — the token BotFather gave you
- `OWNER_CHAT_ID` — your Telegram user ID (for unauthorized-access notifications)
- `SKIP_PERMISSIONS` — controls whether Claude can write files and run commands (default: `false`)

**On write access:** by default, Claude is read-only via Telegram — it can answer questions and read files, but can't edit files, create new ones, or run commands that change anything. To unlock full access, set `SKIP_PERMISSIONS=true`.

This is safe to enable **if your allowlist is owner-only.** The only person who can trigger Claude is you, so it's equivalent to running Claude in your own terminal. If you share bot access with other people, leave it off or think carefully about who's in `allowFrom`.

**4. Configure the access allowlist**

```bash
cp access.json.example access.json
```

Edit `access.json` and replace `YOUR_TELEGRAM_USER_ID` with your numeric Telegram user ID (the same one you put in `.env`). Add any other IDs you want to grant access to.

**5. Set up the launchd service**

```bash
cp com.yourname.claude-telegram.plist.example ~/Library/LaunchAgents/com.yourname.claude-telegram.plist
```

Open the copied plist and replace every instance of:
- `YOUR_USERNAME` with your macOS username (run `whoami` if unsure)
- `YOUR_PROJECT_PATH` with the path to this repo *relative to your home folder*

Example: if you cloned to `/Users/alice/Developer/claude-telegram-daemon`, then `YOUR_USERNAME` is `alice` and `YOUR_PROJECT_PATH` is `Developer/claude-telegram-daemon`.

Then load it:

```bash
launchctl load ~/Library/LaunchAgents/com.yourname.claude-telegram.plist
```

The daemon starts immediately and will restart automatically on login. Check `logs/telegram_daemon.log` to confirm it's running.

## Commands

| Command | What it does |
|---------|-------------|
| `/reset` | Clears the Claude session for your chat — starts a fresh conversation *and* wipes any photos you sent in it |

## Photos and attachments

**Sending photos to Claude.** Drop a photo into the chat — with or without a caption. The daemon downloads it to `inbox/<chat_id>/<timestamp>.jpg`, passes the path to Claude in its prompt, and Claude uses its `Read` tool to actually see the image.

- **With a caption**, the caption becomes the message ("what's wrong with this layout?") and the image is context.
- **Without a caption**, Claude either infers your intent from the recent conversation or asks what you want done with it.

**Asking Claude to send you a file.** Ask for any file that exists on your Mac — "send me the PDF from my Desktop," "grab the markdown file I was editing," "send me that screenshot from yesterday." Claude finds the file, includes a `📎 SEND: <absolute path>` line in its reply, and the daemon ships the file to your Telegram.

- **Images** (`.png .jpg .jpeg .gif .webp`) arrive as inline photos you can preview on your phone.
- **Everything else** (`.pdf .md .txt .heic .svg .zip` …) arrives as documents you can download.

**Privacy & cleanup.** Photos you send accumulate in `inbox/<chat_id>/`. To keep them from sitting on disk forever, the daemon:

- Sweeps files older than 7 days on every startup
- Wipes the whole `inbox/<chat_id>/` folder when you `/reset` that chat

So photos live roughly as long as the conversation they're part of. If you need to keep something permanently, save it to your camera roll or a proper folder — don't rely on the inbox.

**Only images are supported incoming.** If you send a video, voice note, sticker, or other media type, the daemon silently drops it (the bot appears to ignore you). Support for more types is a future feature, not a current one.

## Good to know

**5-minute timeout per message.** Each message gets up to 5 minutes to complete. If Claude hits the limit mid-task, it gets killed and you get a timeout message. Your conversation thread is *not* lost — the next message you send resumes the same session. Break big tasks into smaller pieces.

**Long replies come in chunks.** Telegram caps messages at 4096 characters. Claude is prompted to keep replies short, but long outputs (code dumps, file contents, research results) will arrive as multiple messages in sequence. Markdown formatting can look off across message boundaries — a code block might start in one message and close in the next.

**No mid-task prompts.** Claude can't stop mid-task to ask "are you sure?" — there's no interactive channel through Telegram. If a task requires a judgment call, Claude will make one on its own or flag it in the reply.

**One machine at a time.** The daemon must run on the same machine where Claude Code is installed — it can't reach another computer's files or tools. Running the daemon on two machines simultaneously causes conflicts (Telegram only allows one long-poll client per bot token). If you migrate to a new machine, unload the daemon on the old one first.

## Advanced: wiring in persistent memory

Out of the box, the daemon is mostly **stateless beyond the current chat.** Each Telegram thread has its own resumable Claude session (that's what `sessions.json` tracks), so Claude remembers what you said five messages ago. But the bot doesn't know anything about *you* — your projects, your notes, your preferences — unless you say so in the chat.

If you want Claude to show up with context about your life and work, there are two levers you can pull. Both are opt-in. Neither is wired in by default, because "your context" looks different for everyone.

### Lever 1: Set a specific working directory for Claude

Claude Code has a built-in memory system that's keyed by **working directory.** Anything in a `CLAUDE.md` at a given folder — plus whatever's in the auto-memory folder at `~/.claude/projects/<slugged-path>/memory/` — loads automatically when Claude runs *from* that folder.

Right now, `telegram_daemon.py` calls `subprocess.run(...)` without specifying a `cwd`, so Claude inherits whatever directory `launchd` started the daemon in. That's usually this repo folder — probably not where the interesting context in your life lives.

To point Claude at a directory that matters to you, add a constant near the other path constants in `telegram_daemon.py`:

```python
CLAUDE_CWD = Path.home() / "path" / "to" / "your" / "context"
```

Then pass it to the subprocess call inside `ask_claude`:

```python
result = await asyncio.to_thread(
    subprocess.run,
    args,
    capture_output=True,
    text=True,
    timeout=CLAUDE_TIMEOUT_SEC,
    cwd=str(CLAUDE_CWD),  # ← add this line
)
```

Now every message spawns Claude in *that* folder, with *that* memory loaded.

### Lever 2: Point Claude at your knowledge base via the system prompt

If you keep notes somewhere — Obsidian, a folder of markdown, Notion exports, a git repo of your writing — Claude's built-in tools (`Read`, `Glob`, `Grep`) can walk them on demand. You just need to tell it where they live and when to look.

Extend `TELEGRAM_SYSTEM_PROMPT` with a block like:

```python
"KNOWLEDGE BASE: My notes live at /absolute/path/to/your/notes. "
"For substantive questions about my work, values, or topics "
"I've written about, consult those notes before answering. "
"(Optional: describe your retrieval order — e.g. 'check the "
"index file first, then search by topic'.) "
"Skip the notes for casual/logistical messages — lazy reads "
"only when relevant. Keep replies short even with context loaded."
```

The "skip for casual messages" clause matters. Without it, Claude over-consults the knowledge base on every "what time is it" and burns tokens for nothing. The word *lazy* is doing real work there.

### A word on privacy

If you point Claude at real files, **Claude can read them.** Tool calls get logged in `logs/telegram_daemon.log` — which stays on your machine — but still, if your notes contain anything sensitive (journaling, private records, anything you wouldn't want an AI walking through), you probably want to:

- Keep sensitive content outside whatever folder you set as `CLAUDE_CWD`
- Tell Claude explicitly in the system prompt which paths are off-limits
- Honor your own "don't read these" markers (e.g. a frontmatter field like `privacy: sealed` or a naming convention)

The daemon has no opinions about this — you decide what Claude can see.

---

These two levers are the pattern. Adapt them to whatever memory system you already have (or don't). The daemon is a transport layer, not a context layer — anything you can express to Claude Code in your terminal, you can express through this daemon, including "here's my library, consult it."

## Security model

- **Allowlist only** — only Telegram user IDs listed in `access.json` can interact with the bot. Everyone else gets silence.
- **No shell injection** — the message is passed to Claude as a list argument, not interpolated into a shell string. Shell metacharacters in messages are harmless.
- **No open port** — the daemon uses Telegram's long-poll API. There's nothing listening on your machine.
- **Token outside the repo** — `.env` is in `.gitignore`. Your bot token never touches version control.

## Troubleshooting

**Daemon doesn't start / immediately exits**

Check `logs/telegram_daemon.log`. Most common cause: `TELEGRAM_BOT_TOKEN` is missing or wrong, or the `.venv` path in the plist doesn't match your actual venv location.

**Bot receives messages but Claude never responds**

Verify `claude` is on the expected path: `ls ~/.local/bin/claude`. If it's elsewhere, update `CLAUDE_BIN` at the top of `telegram_daemon.py`.

**"Conflict: terminated by other getUpdates request" in the log**

Another instance of the daemon is running. Check with `ps aux | grep telegram_daemon` and kill the stale one, or unload/reload the launchd service:

```bash
launchctl unload ~/Library/LaunchAgents/com.yourname.claude-telegram.plist
launchctl load ~/Library/LaunchAgents/com.yourname.claude-telegram.plist
```

**Messages from authorized users are being rejected**

Open `access.json` and confirm the user ID is a string (quoted), not a number. Example: `"allowFrom": ["123456789"]`.
