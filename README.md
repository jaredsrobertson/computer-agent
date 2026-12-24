# computer-agent

A local desktop agent. A model served by llama.cpp (through llama-swap) works
through a small set of tools. It acts on the desktop and reads files; it
changes no file and runs no command of the model's choosing. Text and voice
get the same tools.

Tools: files, read only (read text and PDFs in pages, list, find by name,
search inside files and PDFs), desktop (power mode, lock), apps, web pages, panels, theme, music, reminders, web search, the
screen (the model itself reads images), python sandbox, MCP servers.

## Install

    git clone https://github.com/jaredsrobertson/computer-agent ~/src/computer-agent
    ~/src/computer-agent/install.sh [--enable-voice]

(With the dotfiles: `dots agent [same options]` clones or updates and runs it.)
It creates `~/.local/share/computer-agent/venv`, writes the `agent` launcher to
`~/.local/bin`, links `llama-swap/<laptop|desktop>.yaml` (by whether the
machine has a battery) and the units in `units/`, and enables llama-swap
(chat page at http://127.0.0.1:9292/ui). Voice starts at login only with
`--enable-voice` (the desktop
session starts it; `--disable-voice` undoes it). Missing packages are listed
(`packages.txt`), not installed.

    agent --check
    agent                                  # REPL
    agent "where is the lock timeout set?"
    agent --chat                           # plain chat, no tools

## Config

Three TOML layers, later wins (tables merge; lists are replaced, except
`[files].deny`, which adds up):

1. `computer_agent/defaults.toml`: every key, with comments
2. `~/.config/computer-agent/config.toml`: the desktop (readable folders,
   apps, panels); lives with the dotfiles
3. `~/.config/computer-agent/local.toml`: this machine (model name, MCP
   servers, voice devices). `agent --check` names keys this version does not use.

## Guardrails

- **Read only.** No tool writes a file or runs a command the model chooses.
  Desktop actions call fixed commands from the config with checked values.
- **Paths** are resolved, symlinks included, then must be under
  `[files].roots` and match none of `[files].deny` (`.ssh`, `.env`, `*secret*`
  … by default).
- **MCP servers** start on their first call (tool lists are cached; `agent
  --mcp` refreshes).
- Every tool call is logged to `~/.local/state/computer-agent/actions.jsonl`:
  tool, arguments, error if any, never the result (private directory,
  rotated at 5 MB).

## Voice

    agent --fetch-voice                      # models named in [voice]; a custom wake word is your own file
    agent --voice-debug                      # mic level, wake-word score
    agent --voice                            # or: systemctl --user start agent-voice

openWakeWord is installed with `--no-deps`: its declared Linux dependency
(tflite-runtime) has no Python 3.12 builds; it runs on onnxruntime instead.

Wake word or `agent --ptt` (a keybind) starts a request; the reply is spoken.
Then the conversation ends and its history is cleared, unless the reply was a
question: its answer needs no wake word.

The wake word is ignored while the computer plays sound or another program
uses the microphone; push-to-talk still works. Too many false triggers: raise
`wake_frames` before `threshold`. Every trigger's score is in the action log.

## Exact phrases

"play X", "open <app or panel>", "<name> theme", "next theme", "close panels",
"lock the screen" and "what time is it" act without the model
(`computer_agent/direct.py`; `[agent].direct = false` turns it off).

## Tests

    python -m unittest discover -s tests      # no model needed
    agent --eval                              # real model: right tool per request? runs nothing
