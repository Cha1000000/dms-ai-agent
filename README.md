<p align="center">
  <img src="assets/banner.png" alt="DMS AI Agent — your agent CLI in your DankMaterialShell bar" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-4F7BFF"></a>
  <img alt="niri" src="https://img.shields.io/badge/compositor-niri-9B5CFF">
  <img alt="DMS" src="https://img.shields.io/badge/DankMaterialShell-%E2%89%A51.4-3EE0FF">
  <a href="https://github.com/Francisdelca/dms-agent"><img alt="fork of dms-agent" src="https://img.shields.io/badge/fork%20of-Francisdelca%2Fdms--agent-E14BFF"></a>
</p>

**DMS AI Agent** is a desktop assistant for [DankMaterialShell](https://danklinux.com) powered by
[Claude Code](https://docs.claude.com/en/docs/claude-code) — or, if you prefer another agent CLI,
by CheapVibeCode, Qoder or Kimi Code, or by any agent you add yourself through the provider
registry: an ACP agent such as Gemini or OpenCode, Codex, or an OpenAI-compatible gateway (see
[Providers](#providers)). Click the pill in your bar (or hit a hotkey), type or say what you need —
"open Telegram on workspace 2", "how much disk space is left", "find the PDFs I downloaded today" —
and watch the agent do it, step by step.

It is a fork of [Francisdelca/dms-agent](https://github.com/Francisdelca/dms-agent) that fixes a few
bugs and adds the things that were missing for daily use. It is maintained independently: the
original has not changed since April 2026, and nothing is merged from it automatically.

## What's different from the original

| | Original | This fork |
|---|---|---|
| While the agent works | only "Processing..." | compact floating activity bar right above the input card showing live reasoning steps, human-readable tool actions, and an elapsed timer — disappears once the answer is ready |
| Cancel | hid the request, Claude kept running in the background | really stops the agent |
| History | always empty (path hardcoded to the author's home) | lists and resumes your agent chats |
| Monitors | chat always opened on the first monitor | a pill on every bar, chat opens where you clicked |
| Hotkey | manual edit of the niri config | set in plugin settings, opens on the focused monitor |
| Voice | — | mic button with adaptive silence auto-stop, two-way voice dialog (with 5 s follow-up window), hands-free Wake Word (`wake.py`, Vosk CPU), local Whisper STT and Silero v5 / Edge / Piper TTS speech output |
| Transcribing others | — | a second button listens to the speakers, for the far side of a call your mic cannot hear |
| Showing the agent your screen | — | attach shots of the focused window to a message; the agent reads them |
| Attachments | — | paperclip opens the desktop's own file chooser; attach any file to a message |
| Replies | plain labels: nothing could be selected or copied | select with the mouse, or copy a whole reply as markdown or as plain text |
| Chat position | always bottom-centre | left edge, centre or right edge, remembered per monitor |
| Look | grey border | neon gradient rim, custom icon and label |
| Sessions | mixed with your other Claude Code sessions in `$HOME` | kept in their own project dir |
| Agent | Claude Code only | Claude Code, CheapVibeCode, Qoder, Kimi Code, Antigravity or local Ollama (with tools & stdio MCP), plus any ACP agent, Codex, a Claude-compatible CLI or an OpenAI-compatible gateway you add yourself |
| Staying current | press Update when you remember to | optional notification when a newer version exists |

<p align="center">
  <img src="assets/screenshot-progress.png" alt="Agent running a tool" width="49%">
  <img src="assets/screenshot-answer.png" alt="Agent answer" width="49%">
</p>

## Requirements

- [DankMaterialShell](https://danklinux.com) ≥ 1.4 on **niri** (the chat itself also works on other
  compositors; the hotkey helper and "open on the focused monitor" need niri)
- At least one agent: a CLI you are signed in to — [Claude Code](https://docs.claude.com/en/docs/claude-code)
  (default; **your existing Claude Code login is what pays for this** — a Claude subscription if
  that is how you signed in), or CheapVibeCode, Qoder or Kimi Code — or a provider you add
  yourself, such as an ACP agent or a gateway with a key (see [Providers](#providers)). Logins
  belong to the CLI; keys for CheapVibeCode and for a custom OpenAI gateway are stored by the
  plugin itself in `~/.local/state/dms-agent/providers.json` (0600) and never in the synced plugin
  settings.
- `python3`, `bash`; `git` for installing and the optional update notice (DMS itself installs plugins
  with it)
- Voice input, speech output (TTS) & Wake Word: PipeWire (`pw-record`, `pw-play`), `ffmpeg` (for Edge TTS MP3 decoding), and ~0.5–2 GB of disk for the Whisper model plus ~140 MB for Silero v5, ~60 MB per local Piper voice and ~44 MB for the Vosk wake model;
  an NVIDIA GPU makes Whisper near-instant (Silero v5, Piper and Vosk all run strictly on CPU, 0 MB VRAM)
- The "attach a screenshot of the active window" button needs niri (it is the only compositor
  here that can capture a single window); the picture is read through DMS's own clipboard, so
  `wl-clipboard` is not needed

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Cha1000000/dms-ai-agent/main/install.sh | bash
```

or from a checkout:

```bash
git clone https://github.com/Cha1000000/dms-ai-agent
cd dms-ai-agent && ./install.sh
```

The installer puts the plugin into `~/.config/DankMaterialShell/plugins/dmsAgent` (an existing copy
of the original plugin is moved aside, not deleted), creates a Python venv for voice input with the
CUDA libraries when an NVIDIA GPU is present, downloads the Whisper model and
restarts DMS (a hotkey is set only if you pass `--hotkey`). It tells you exactly which package to install if something is missing, and is safe to
run again to update.

| Option | Meaning |
|---|---|
| `--hotkey KEY` | niri hotkey for the chat, e.g. `Mod+Space`; none by default |
| `--no-voice` | skip the voice input setup |
| `--voice-venv PATH` | reuse an existing venv that already has `faster-whisper` |
| `--no-tts` | skip speech output & wake-word setup (Silero/Piper/Edge TTS + Vosk venv & models) |
| `--speech-venv PATH` | reuse an existing venv that already has `torch`, `piper-tts`, `edge-tts` and `vosk` |
| `--no-model` | don't pre-download the Whisper/Silero/Piper/Vosk models (Whisper downloads on first use) |
| `--with-channels` | install the optional messenger channels venv (`telethon`, `maxapi-python`, `neonize`, `qrcode`, `pillow`) and register the `messengers` MCP server |

Then, in DMS:

1. **Settings → Plugins** → enable **DMS AI Agent**
2. **Settings → Bar** → add the **DMS AI Agent** widget to each bar where you want the pill

## Settings

**Settings → Plugins → DMS AI Agent**

| Setting | Default | |
|---|---|---|
| Agent (provider) | `Claude Code` | which agent CLI runs the chat: the five built-in ones, or any you add yourself in the registry — see [Providers](#providers) |
| Model | `haiku` | `haiku`, `sonnet`, `opus` or a full id like `claude-opus-5-5`; the chat's model chip opens the provider's own catalog — for Claude Code the same models as `/model` in the CLI (minus Fable), fetched from it. This settings field is a free-form id persisted per provider |
| Effort | auto | `low`, `medium`, `high`, `xhigh`, `max` (`--effort`); also switchable in the chat toolbar, levels depend on the model |
| Per-session model | on | opening a chat from the history switches to the model and effort it was last used with (read from its transcript). A chat run on *auto* comes back with the level the CLI actually used |
| System Prompt | built-in | your own instructions for the agent |
| Local shared memory (`MEMORY.md`) | on | appends `~/.local/state/dms-agent/MEMORY.md` (`0600`, up to 200 lines) to every provider's system prompt regardless of working directory; manage in chat with `/remember <fact>`, `/forget <query|#n>`, and `/memory`, or open the file from settings |
| Pill Label | `Jarvis` | text next to the icon in the bar |
| Chat Hotkey (niri) | none | any niri key combo, e.g. `Mod+Space`; overrides an existing bind on that key; empty removes it |
| Message Text Size | `13px` | font size in the chat bubbles, 11–22; also `Ctrl` + wheel or `Ctrl` + `+` / `-` in the chat, `Ctrl+0` resets |
| Chat Height | `75%` | how much of the monitor's height the chat window takes, 40–95 |
| Liquid Glass | off | translucent bubbles with a highlighted edge and the background blurred behind each one; Background Transparency sets how dense the tint is; needs Blur enabled in DMS (otherwise the bubbles stay solid). Lniri draws a glass lens per bubble with a `dms:agent` layer-rule |
| Theme | `DMS Colors` | `DMS Colors`: follows your DMS theme; `Neon`: DMS surfaces with a blue neon accent and gradient rim; `Umbrella`, `Dark neutral`, `Light`: fixed palettes |
| Window Scale | `100%` | zooms the whole chat window (text, buttons, corners, spacing), 80–125%; Message Text Size is applied on top |
| Custom colors | off | overrides the key colors of the chosen theme: accent, panel and bubbles, text, borders, and the two ends of the neon gradient |
| Advanced: edit every color | off | one color per role of the theme; wins over the key colors. Turn a switch off to go back to the theme |
| Working directory | empty | where the agent starts, like `claude` run in a terminal there (that folder's `CLAUDE.md` and project settings apply). Empty = a private folder, `~/.local/state/dms-agent`. Each folder has its own chats and history; changing it starts a new chat. The folder button in the chat also lists the last 8 folders you applied, one click switches to one |
| Permissions | No confirmation | *No confirmation* (default): runs immediately (`--dangerously-skip-permissions`); *Ask first*: Allow / Deny dialog before each command or file change. Kept per provider |
| Update notice | off | once per boot, check this repository and notify when a newer version exists; installs nothing |
| Whisper Model | `Auto` | `large-v3-turbo` on an NVIDIA GPU, `small` on CPU |
| Microphone | System default | dropdown of the capture devices PipeWire knows, under the names the audio settings show |
| Language | `auto` | speech recognition **and** interface language; a fixed code is also more accurate for short phrases |
| Warm up on open | off | load the speech model whenever the chat opens (~900 MB while it is open) so the first dictation is not clipped |
| Whisper venv | installer's | path to a venv with `faster-whisper` |
| Microphone button mode | `Dictate` | *Dictate*: mic button dictates into the input field and a separate waveform button launches two-way voice dialog; *Voice dialog*: the mic button itself runs auto-stop → send → TTS |
| Voice dialog hotkey (niri) | none | niri key combo (e.g. `Mod+Shift+V`) that opens the chat and immediately starts listening (`dms ipc call dmsAgent startVoiceDialog`) |
| Auto-stop on silence | on | stops microphone recording automatically after a configurable pause (800–3000 ms, default 1500 ms) using adaptive room noise calibration; speaker capture always stays manual |
| Follow-up listening window | on | after Jarvis finishes speaking in voice dialog, automatically listens for 5 seconds so you can reply without clicking |
| Speech engine (TTS) | `Silero v5` | *Silero v5* (100% offline on CPU, 48 kHz, 0 MB VRAM, native Russian stress), *Edge TTS* (online Microsoft neural voices with automatic fallback to Silero v5), *Piper* (lightweight offline CPU), or *Off* |
| When to speak replies | `Voice dialog only` | speak only during voice dialog (default), always, or manually via the speaker button on each assistant bubble |
| Voice & speed | `eugene`, `100%` | Silero v5 (`eugene`, `xenia`, `aidar`, `baya`, `kseniya`), Edge (`ru-RU-DmitryNeural`, …), or local Piper `.onnx` models; speech rate `75–150%` plus a **Test voice** button |
| Speech venv | installer's | path to the isolated venv with `torch`, `piper-tts`, `edge-tts` and `vosk` (`~/.local/share/dms-ai-agent/speech-venv`) |
| Listen for wake phrases | off | local CPU Vosk wake-word listener (`wake.py`, ~0% CPU in silence, 0 MB VRAM); automatically pauses during Jarvis speech and calls; right-click the bar pill to mute/unmute |
| Wake phrases | `привет джарвис, эй джарвис, слыш джарвис` | comma-separated activation phrases (2+ words recommended); supports both one-breath commands and greeting + pause |
| Activation chime | on | short ascending tone (`assets/chime.wav`) played when a wake phrase triggers, with a **Test sound** button in settings |
| Wake Word toggle hotkey (niri) | none | niri key combo (e.g. `Mod+Alt+M`) to mute/unmute wake listening (`dms ipc call dmsAgent toggleWake`) |
| Messengers (`Telegram`, `MAX`, `WhatsApp`) | off | optional `systemd --user` daemon (`dms-agent-channels.service`, `channels/daemon.py`) for remote chat with Jarvis (`agy`/`claude`/`ollama`) and unified stdio MCP (`channels/messengers_mcp.py`) for reading/searching personal chats; outbound messages to contacts always require explicit confirmation (`prepare_send_message` → `confirm_send_message` or approve button); MAX/WhatsApp never auto-reply in Favorites/Saved Messages (dedicated 1-person group only, default `"Джарвис"`) |

### Providers

The chat runs one agent CLI at a time; switch it in **Settings → Plugins → DMS AI Agent → Agent**.
The model list, effort levels and history all follow the provider you picked.

| Provider | Sign-in | Notes |
|---|---|---|
| **Claude Code** (default) | your Claude Code login (run `claude` once) | the full experience: Ask first dialogs, sessions and cost in the status line |
| **CheapVibeCode** | API key, entered once in the plugin settings | the stock Claude Code CLI pointed at their gateway; their own model catalog; Ask first is off — the handshake stalls on that gateway |
| **Qoder** | the `qodercli` login | always runs unattended (their CLI has no permission handshake in print mode); models from `--list-models` |
| **Kimi Code** | the `kimi` login (`~/.kimi-code`) | always runs unattended; models and effort levels from `~/.kimi-code/config.toml` (read-only — the CLI owns that file) |
| **Antigravity (`agy`)** | Google login via `agy` CLI | ACP bridge (`bridges/acp_bridge.py`) with isolated `--gemini-dir`; supports Ask first |
| **Ollama (Local)** | none (checks local `ollama` daemon) | native `/api/chat` agentic bridge (`bridges/ollama_bridge.py`) with built-in tools (`bash`, `read_file`, `write_file`, `list_dir`), stdio MCP servers from `~/.local/state/dms-agent/mcp.json` (`0600`), Ask first (`Allow / Deny`), `Effort` chip (`Auto`/`Low` = fast `think: false`, `High` = `think: true`), local session restore, and one-click **Free VRAM** (`dms ipc call dmsAgent freeVram`) |

The settings show whether the selected provider is signed in, with the command to run when it is
not; the chat refuses to start on the same condition and says the same thing. A provider that was
deleted or mistyped is reported as unknown — the chat never falls back to Claude silently.

Each provider has its own model list, its own effort levels and its own session history in the
chat. Deleting a chat deletes its transcript as well — except where the agent owns its own
session storage: Kimi Code (no delete command) and custom ACP/Codex providers. There the chat
disappears from the list and the agent's own session files stay (it can still be resumed from its
CLI). A failed delete keeps the row and says so instead of hiding a live session.

#### Adding a provider

The **Custom providers** section sits above the Agent selector: a form, plus **Edit JSON** for one
entry at a time (that entry only — the keys are never shown). An entry is made of four fields:

| Field | Meaning |
|---|---|
| `id` | lowercase letters, digits and dashes; it cannot be renamed later |
| `title` | what the provider list shows |
| `adapter` | `acp`, `codex` or `openai` |
| `command` | for `acp` and `codex`: the program and its arguments, e.g. `gemini --experimental-acp` |
| `baseUrl` | for `openai`: the endpoint, e.g. `https://gateway.example.com/v1` |

Anything else in JSON is rejected (the store enforces the same rule); the key is not a JSON field.
It is typed into the key field of the form — shown for OpenAI gateways, the only adapter that reads
one — and goes straight into the store (stdin, never argv, never the settings file).

- **ACP** — any agent speaking the Agent Client Protocol: Gemini CLI, OpenCode and others.
  The model catalog comes from the agent's own `session/new` reply, so an agent that is not signed
  in shows "the model list of this provider is unavailable" instead of borrowing Claude's list.
  When the agent asks for permission (some do, depending on their own settings), the chat shows
  the same Allow / Deny dialog; the plugin cannot force or suppress those requests.
- **Codex** — `codex exec --json`; the catalog and the sign-in status come from the CLI itself
  (`codex debug models`, `codex login status`).
- **OpenAI gateway** — a plain chat-completions endpoint. **Text chat only: no tools, no MCP, no
  files or screenshots.** The form takes an HTTPS address; plain HTTP is allowed only for
  `127.0.0.1`, `localhost` and `[::1]`.

Two confirmations guard the trusted-file rule. A new or changed `command` is shown in full and has
to be confirmed — it runs on every message. A changed `baseUrl` is confirmed too, because the key
saved for that provider would be sent to the new address. Custom providers have no Ask-first
*launch* mode: Codex and OpenAI gateways run unattended, and an ACP agent's own permission
requests are shown as the dialog above. Do not add an agent you would not run unattended.

The store is `$XDG_STATE_HOME/dms-agent/providers.json` (by default
`~/.local/state/dms-agent/providers.json`, mode 0600). It holds `providers` and `keys`; a corrupt
or unknown-version file is reported instead of being overwritten with an empty one, and writing is
atomic under a lock, so the settings UI and a key update cannot lose each other.

### Hotkey

No hotkey is set by default. When you enter one in the settings (or pass `--hotkey` to the
installer), the plugin writes it to `~/.config/niri/dms-ai-agent.kdl` and the installer adds an
include at the very end of `config.kdl`. To remove everything, clear the setting and delete that
line and file:

```kdl
include optional=true "dms-ai-agent.kdl"
```

Later binds override earlier ones with the same key, so the agent wins over a DMS default on that
key. A new value from the settings is checked with `niri validate` before it replaces the file —
a typo never breaks your running config. On other compositors, bind
`dms ipc call dmsAgent toggle` yourself.

### Voice input, voice dialog and speech output (TTS)

Click the mic, speak, and either pause for ~1.5 s (when **Auto-stop on silence** is enabled) or click
Stop: in **Dictate** mode the text is inserted at the cursor so you can edit it before sending.
`Esc` cancels recording (or interrupts speech playback without closing the chat). Turning off
auto-stop keeps the classic 2-minute chunked manual recording; speaker capture always uses the
manual chunked pipeline.

For hands-free two-way **voice dialog**, click the waveform button (or switch the mic button to
*Voice dialog* mode in settings, or bind a **Voice dialog hotkey** to
`dms ipc call dmsAgent startVoiceDialog`): Jarvis listens until silence, submits the prompt with a
concise spoken-style hint, streams completed sentences into `tts.py` as soon as they arrive (stripping
Markdown and skipping raw code blocks), and optionally opens a 5-second follow-up listening window
after finishing speech. Click the speaker button on the toolbar (or press `Esc`, or start speaking
again) to interrupt playback immediately; each assistant bubble also has a compact speaker chip to
read that reply aloud.

Speech-to-text runs locally via [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
(`voice.py`, logs at `$XDG_RUNTIME_DIR/dms-agent-voice.log`). Text-to-speech runs through a small
background daemon (`tts.py`, logs at `$XDG_RUNTIME_DIR/dms-agent-tts.log`) using local CPU
**Silero v5** (`v5_6_ru.pt`, 48 kHz, 0 MB VRAM, warm model cache with 10-minute idle exit) by
default, with optional `edge-tts` (auto-fallback to Silero v5) and lightweight `piper-tts`.

#### Hands-free Wake Word

Enable **Listen for wake phrases** in **Settings → Plugins → DMS AI Agent → Wake Word** to summon
Jarvis without touching the keyboard. `wake.py` runs `vosk-model-small-ru-0.22` strictly on CPU
(`0 MB` VRAM, an adaptive RMS gate skips Vosk during silence) with a 2-second PCM preroll buffer so
both *"Привет, Джарвис, который час?"* (one breath) and *"Привет, Джарвис"* + pause + command work.
While Jarvis is speaking (`dms-agent-tts.speaking`) or manual dictation/call recording is active
(`dms-agent-voice.busy`), the detector pauses and resets automatically to prevent echo triggers.
Right-click the bar pill (or press your Wake Word toggle hotkey) to mute/unmute listening in one click.

### Transcribing what you hear

The button left of the mic records the **output** instead of the microphone —
whatever is playing on your speakers or headphones — and drops the transcript into the
input box the same way. It is meant for the other side of a call: in headphones your
microphone cannot hear them at all, and over speakers it hears them badly.

It attaches to the monitor of the current output, so switching from speakers to
headphones needs no configuration. Two caveats: everything playing is captured, notifications
and music included, and several speakers come out as one undivided block of text.
Your own voice is not in there — it goes to the microphone, not to the output.

Both buttons drive the same single recording, so while one is running the other is dimmed.

### Attaching files

The paperclip at the left of the input box opens the desktop's own file chooser —
the same dialog a browser shows, so it looks and behaves the way the rest of the
system does. Pick one file or several; each appears as a card above the input box,
images as thumbnails and everything else as a name. Click a card to open the file,
the cross to drop it.

Clicking a card opens the file the way the desktop would: with whatever is registered
for its type, and with the system's "open with" chooser when nothing is. Dropping a
card never deletes the file itself — only screenshots this plugin took are its own
to remove.

The portal is used where it exists, with zenity and kdialog behind it.

### Showing the agent your screen

The camera button shoots the focused window and attaches it to the message you are
about to send — useful when someone is walking you through code on a call. Attach as
many as you like; each appears as a thumbnail above the input box. Click a thumbnail to
open it full size, or its cross to drop it.

The chat is a layer, not a window, so it never takes focus away and never ends up in
the shot. niri always copies a screenshot to the clipboard, which is where the file is
taken from — so shots also stay in your clipboard history, and nothing is written to
your pictures folder. Attachments live in the runtime directory and disappear on reboot.

Two things worth knowing: the image is sent to the model like any other request, and it
is scaled down to roughly 1568px on its long side — small type in a 4K window may not
survive that, so a smaller window reads better than a full screen.

### Copying a reply

Message text is selectable: drag across it and press `Ctrl+C`, `Esc` clears the selection and puts
the cursor back in the input box. Hovering a bubble also reveals two buttons in its corner — **md**
copies what the agent actually sent, headings, bold and fenced code intact, and **Text** copies the
same without any markup. Your own messages get a single button.

### Language

Setting **Language** to a code translates the interface into it as well, not just
speech recognition — on `auto` the interface follows your locale. English and Russian
ship with the plugin (chat **and** settings page); another language is a table in
`i18n.js` and nothing else.

### History, clearing and switching providers

The list is per provider, but it collects chats started in every working directory the plugin
knows about, not just the current one. A row from another folder carries a folder icon and its
full path in the tooltip; the tooltip also names the provider. Such a chat can be opened and
continued here, but renaming is offered only in the folder it was started in.

Each row has a cross that deletes that conversation, and *Clear all* in the corner removes every
chat of the **current folder**. Both ask first: a transcript is deleted from disk and there is no
copy anywhere, and the confirmation shows the folder it belongs to. A row from another folder is
removed from the list only — its original transcript stays where it is. Only agent conversations
are touched: an interactive Claude Code session started in the same directory is left alone, and
the id is verified rather than trusted.

Changing the provider, or opening a chat that belongs to another folder, starts a new native
session — tools, thinking and attachments do not travel. The text does: the user and assistant
messages so far are re-sent as plain context on the first message to the new session (prepended to
the prompt for the CLI providers, as a first-turn context file for the ACP/Codex/gateway bridges),
and the chat says so. If that first attempt fails or is cancelled, the context is kept for a retry.


### Session name

A chat renamed from the history list (or with `/rename` in a CLI that has it) shows its name
in the bottom-right corner of the window, like the agent CLI does.

### Stop button and status line

While the agent works, the send button turns into a **stop** button with a pulsing
ring around it; a click ends the answer. The line under the toolbar (status, cost
and tokens, session name) folds down with a click on the small bar at the bottom
centre of the card and stays folded until it is opened the same way. An error still shows there while it lasts.

### Where the chat opens

The three buttons next to *history* pin the chat to the **left edge**, the **centre** or the
**right edge** of the monitor. The open window moves as you press them, and the choice is kept for
each monitor separately — handy when one screen is wide and another is portrait.

Hold **Ctrl** and drag the chat with the left mouse button to put it anywhere along the bottom of
the screen. Near an edge or the centre it snaps to that preset. Drag past the edge of the monitor
and let go to move the chat to the neighbouring monitor (it dims while the drop would change
monitor). The chat window needs keyboard focus for Ctrl to register, which it normally has.

## Updating

Use **Update** in DMS (Settings → Plugins) or re-run `install.sh`. DMS updates plugins with
`git pull`, and this repository only ever moves forward, so updates are plain fast-forwards.

**Update notice** is off by default. When you turn it on in the plugin settings, once per
boot the plugin runs `git fetch` in its own directory and, if this repository has newer
commits, shows a notification. It changes nothing: no merge, no restart. Updating stays
with DMS (Settings → Plugins → Update).

If the chat still behaves like the old version afterwards, restart the shell —
`systemctl --user restart dms.service`. Reloading the plugin alone refreshes the bar widget while
the chat panel stays in memory with the QML it was built from.

## Good to know

- **Permissions.** By default Claude Code asks first: before it runs a command or changes a file
  the chat shows an **Allow / Deny** dialog (`Enter` allows, `Esc` denies) and the agent waits. In
  the settings you can switch **Permissions** to *No confirmation*; then Claude Code runs with
  `--dangerously-skip-permissions` and the agent executes commands **without asking**, with
  unrestricted shell access as your user. That makes "open X, move it to workspace 2" instant —
  keep it in mind. CheapVibeCode, Qoder, Kimi Code, Codex and OpenAI gateways always run
  unattended: the plugin has no working permission handshake for them. The choice is stored per
  provider — one visit to an unattended provider does not silently turn off Ask first for Claude
  Code. An ACP agent that requests permission itself still shows the Allow / Deny dialog.
  Prompts, window lists and attachments go to whichever provider you picked in either mode.
- **Billing follows the CLI you picked, not this plugin.** It shells out to the agent CLI, so
  whatever that is authenticated with answers: for Claude Code a subscription or an API key on
  your own account; for CheapVibeCode and an OpenAI gateway the key you store in the plugin. The
  cost shown under the input box is what the CLI reports for the request; on a subscription it is
  an indication of usage rather than a charge, and Qoder, Kimi Code, ACP agents and the gateway
  report none.
- **Keys live in one place.** The CheapVibeCode key and a custom gateway's key sit in
  `~/.local/state/dms-agent/providers.json` with mode 0600 — not in DMS plugin settings (ccsync
  syncs those between machines), not in the JSON editor, not in command lines or logs.
- **Combo and Tokenator presets are filtered out** of every model catalog, including the ones that
  arrive namespaced from a gateway (`9router/claude-cowork-combo`, `tokenator/...`). A preset
  renamed beyond recognition cannot be detected, so the rule is by the preset's own name.
- **Any CLI that speaks the Claude Code stream-json protocol can be added as a provider.** Pick
  the **Claude CLI** adapter in the registry form and give the command; it runs as-is (an
  `env VAR=...` prefix included), and its own model list is read over that protocol. The plugin
  adds no environment overrides of its own.
- **Sessions stay out of your home directory.** The default working folder is
  `~/.local/state/dms-agent`, separate from sessions you start in `~` — and each provider and
  folder keeps its own set besides.
- The chat panel is shown on one monitor at a time; the hotkey toggles it on the focused one.

## Credits

Original plugin by **[Francis](https://github.com/Francisdelca)** —
[Francisdelca/dms-agent](https://github.com/Francisdelca/dms-agent). This fork is maintained by
[Vladimir Mileshko](https://github.com/Cha1000000). Much of the fork was written together with
Claude Code.

[MIT](LICENSE)
