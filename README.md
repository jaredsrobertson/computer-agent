# computer-agent

A local desktop agent. A model served by llama.cpp (through llama-swap) works
through a small set of tools; what those tools may touch is decided in code,
not by the model.

Status: files (paged read, search, edit), commands (local, remote, shell),
desktop control, music, reminders, web search, documents and screen (vision
model, OCR fallback), python sandbox, saved notes, coding jobs (Claude Code),
MCP servers, search of the user's notes by meaning, voice.

## Install

    git clone https://github.com/jaredsrobertson/computer-agent ~/src/computer-agent
    ~/src/computer-agent/install.sh [--enable-voice] [--enable-webui]

(With the dotfiles: `dots agent [same options]` clones or updates and runs it.)
It creates `~/.local/share/computer-agent/venv`, writes the `agent` launcher to
`~/.local/bin`, links `llama-swap/config.yaml` and the units in `units/`,
enables llama-swap, and installs Open WebUI (models from llama-swap) in its own
venv. Voice and Open WebUI are started at login only with the `--enable-*`
options. Missing packages are listed (`packages.txt`), not installed.

    agent --check
    agent                                  # REPL
    agent "is quickshell running?"
    agent --chat                           # plain chat, no tools

## Config

Three TOML layers, later wins (tables merge; lists are replaced, except the
deny lists under `[files]`, which add up):

1. `computer_agent/defaults.toml`: every key, with comments
2. `~/.config/computer-agent/config.toml`: the desktop (file roots, command
   whitelist, apps, panels); lives with the dotfiles
3. `~/.config/computer-agent/local.toml`: this machine (model names)

## Guardrails

- **Paths** are resolved, symlinks included, then checked against
  `[files].roots` (read and write), `read_roots` (read), `deny` and
  `deny_write`. The agent's own config directory and code are never writable.
- **Commands** run without a shell and only when the whole command fits a
  whitelist entry: its fixed first words and, word by word, what the entry
  lets follow (`systemctl --user status NAME`, `dotfiles diff [--stat] PATH...`).
  An argument the entry does not provide for is refused. `safe` entries run,
  `confirm` entries ask.
- **Writes** show a diff, ask, and back up the old file first.
- **Outside content**: after the conversation has read text the user did not
  write (a download, later a web page), every tool that can send data off the
  machine asks first and shows exactly what it would send. `/clear` resets it.
- **MCP servers** start on their first call (tool lists are cached; `agent
  --mcp` refreshes). Their results are outside content; a server is treated as
  able to send data out unless its config says `outbound = false`, and asks
  before every call unless `confirm = false`.
- Every tool call is logged to `~/.local/state/computer-agent/actions.jsonl`.

## Voice

    agent --fetch-voice                      # models named in [voice]; a custom wake word is your own file
    agent --voice-debug                      # mic level, wake-word score
    agent --voice                            # or: systemctl --user start agent-voice

openWakeWord is installed with `--no-deps`: its declared Linux dependency
(tflite-runtime) has no Python 3.12 builds; it runs on onnxruntime instead.

Wake word or `agent --ptt` (a keybind) starts a request; the reply is spoken.
Approvals are a random two-digit code the agent says and you say back. File
changes, `shell` and coding jobs need the keyboard and are refused by voice.
When the short follow-up window after a reply passes in silence, the
conversation ends: its history and outside-content mark are cleared.

## Tests

    python -m unittest discover -s tests      # no model needed
    agent --eval                              # real model: right tool per request? runs nothing
