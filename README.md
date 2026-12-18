# computer-agent

A local desktop agent. A model served by llama.cpp (through llama-swap) works
through a small set of tools; what those tools may touch is decided in code,
not by the model.

Status: core, model client, agent loop, file tools and `run_command`. Desktop
control, web, documents, memory, MCP, voice and the installer follow.

## Run

    uv venv && uv pip install -e .
    .venv/bin/agent --check
    .venv/bin/agent                       # REPL
    .venv/bin/agent "is quickshell running?"
    .venv/bin/agent --chat                # plain chat, no tools

Needs a running OpenAI-compatible server (default `http://127.0.0.1:9292`).

## Config

Three TOML layers, later wins (tables merge, lists are replaced):

1. `computer_agent/defaults.toml`: every key, with comments
2. `~/.config/computer-agent/config.toml`: the desktop (file roots, command
   whitelist); lives with the dotfiles
3. `~/.config/computer-agent/local.toml`: this machine (model names)

## Guardrails

- **Paths** are resolved, symlinks included, then checked against
  `[files].roots` (read and write), `read_roots` (read), `deny` and
  `deny_write`. The agent's own config directory and code are never writable.
- **Commands** run without a shell and only when their first words are
  whitelisted: `safe` runs, `confirm` asks, anything else is refused.
- **Writes** show a diff, ask, and back up the old file first.
- **Outside content**: after the conversation has read text the user did not
  write (a download, later a web page), every tool that can send data off the
  machine asks first and shows exactly what it would send. `/clear` resets it.
- Every tool call is logged to `~/.local/state/computer-agent/actions.jsonl`.

## Tests

    python -m unittest discover -s tests
