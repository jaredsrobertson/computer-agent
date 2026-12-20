"""Command line.

    agent                       text REPL (works over SSH)
    agent "restart quickshell"  one request, then exit
    agent --chat ["…"]          plain chat, no tools
    agent --model NAME          any of the above with another model
    agent --models              models the server offers
    agent --check               health check
    agent --eval [FILE]         replay check: right tool for each request? (evals/cases.toml)
    agent --mcp                 MCP servers and their tools (refreshes the cached tool lists)
    agent --index               build the search_notes index
    agent --voice               voice loop (wake word / push-to-talk); agent --ptt triggers it
    agent --voice-debug         mic level, wake-word score, speech probability
    agent --devices             audio inputs
    agent --fetch-voice         download the voice models named in [voice]

REPL: /model NAME, /models, /chat, /tools, /clear, /help.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import config, desktop_env, embeddings, evals, mcp, prompt, tools  # noqa: F401  (tools: registers them)
from .agent import Agent
from .guard import Guard
from .llm import LLM, LLMError
from .log import ActionLog
from .registry import Session

NO_MODEL = ("no model set: put one of the server's names in [llm].model in "
            f"{config.CONFIG_DIR}/local.toml, or pass --model (agent --models lists them)")
REPL_HELP = """/model NAME  switch model        /models  list the server's models
/tools       agent mode (tools)  /chat    plain chat (no tools)
/clear       forget the conversation       Ctrl-D   quit"""


# --- front end: approvals and progress -----------------------------------------
def tty_confirm(summary: str, keyboard: bool = False) -> bool:
    if not sys.stdin.isatty():
        print(f"[refused, no terminal to confirm at] {summary.splitlines()[0]}", file=sys.stderr)
        return False
    print(f"\n\033[33m── confirm ──\033[0m\n{summary}")
    try:
        return input("Allow? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def show_tool(name: str, args: dict, result: str | None = None) -> None:
    if result is not None:      # refusals and errors: show the reason, not only the call
        print(f"\033[31m  ↳ {result.splitlines()[0][:300]}\033[0m", file=sys.stderr)
        return
    brief = args.get("command") or " ".join(
        f"{k}={str(v)[:60]}" for k, v in args.items() if k not in ("content", "old", "new", "edits", "code"))
    print(f"\033[2m· {name} {brief}\033[0m", file=sys.stderr)


def run_once(agent: Agent, text: str) -> int:
    """One request in a terminal: the reply streams as it is written."""
    cfg = agent.session.cfg if agent.session else None
    if cfg:
        desktop_env.state(cfg, "thinking")
    try:
        agent.ask(text, on_tool=show_tool, on_text=lambda piece: print(piece, end="", flush=True))
        print()
    finally:
        if cfg:
            desktop_env.state(cfg, "idle")
    return 0


# --- subcommands ---------------------------------------------------------------
def list_models(llm: LLM) -> int:
    names, running = llm.models(), set(llm.running())
    if not names:
        print("the server offers no models (llama-swap config)")
    for name in names:
        print(f"{'*' if name == llm.model else ' '} {name:40} {'loaded' if name in running else ''}".rstrip())
    return 0


def check(cfg: dict, llm: LLM) -> int:
    ok = True

    def result(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"  {'ok  ' if good else 'FAIL'} {name}{': ' + detail if detail else ''}")

    print(f"  ·    machine: {prompt.machine()}")
    print(f"  ·    config: {', '.join(cfg['_layers'])}")
    for path, keys in config.unknown_keys().items():
        print(f"  warn {path}: not used by this version (typo, or a part not built yet): {', '.join(keys)}")
    result("file roots set", bool(cfg["files"]["roots"]), "" if cfg["files"]["roots"] else
           f"[files].roots is empty: no {config.CONFIG_DIR}/config.toml?")
    try:
        names = llm.models()
        result("model server reachable", True, f"{llm.url}, {len(names)} model(s)")
        if not llm.model:
            result("model set", False, NO_MODEL)
        elif llm.model not in names:
            result("model offered", False, f"{llm.model} is not one of: {', '.join(names)}")
        else:
            probe = {"type": "function", "function": {
                "name": "uptime", "description": "How long this machine has been running.",
                "parameters": {"type": "object", "properties": {}, "required": []}}}
            reply = llm.chat([{"role": "user", "content": "Check the uptime using a tool."}], [probe])
            result("tool call", bool(reply.calls), f"{llm.model}: " + (
                f"{reply.calls[0].name}({reply.calls[0].raw})" if reply.calls else reply.content[:80]))
            if not llm.think and reply.thought:
                print(f"  warn thinking is still on ({reply.thought} chars): the server ignored the request "
                      "setting; turn it off in the model's llama-server command")
        model = cfg["embeddings"]["model"]
        if model:
            result("embedding model offered", model in names, model)
            if model in names:
                dims = len(llm.embed(["probe"], model)[0])
                result("embedding", dims > 0, f"{dims} dimensions")
    except LLMError as e:
        result("model server", False, str(e))
    return 0 if ok else 1


def list_mcp(cfg: dict) -> int:
    hub = mcp.Hub(cfg)
    if not hub.specs:
        print("no MCP servers enabled ([mcp.servers.<name>] with enabled = true)")
        return 0
    failed = 0
    for name, spec in hub.specs.items():
        flags = ", ".join(f for f, on in (("outbound", spec.get("outbound", True)),
                                          ("confirm", spec.get("confirm", True))) if on) or "trusted"
        try:
            listed = hub.tool_list(name, refresh=True)
        except Exception as e:
            print(f"  FAIL {name}: {e}")
            failed += 1
            continue
        allow = set(spec.get("tools", []))
        print(f"  ok   {name} ({flags}): {len(listed)} tools" + (f", {len(allow)} offered" if allow else ""))
        for t in listed:
            print(f"         {'+' if not allow or t['name'] in allow else '-'} {t['name']}")
        unknown = allow - {t["name"] for t in listed}
        if unknown:
            print(f"  warn {name}: `tools` names tools it does not have: {', '.join(sorted(unknown))}")
    hub.close()
    return 1 if failed else 0


def build_index(cfg: dict, llm: LLM) -> int:
    if not cfg["embeddings"]["model"] or not cfg["knowledge"]["folders"]:
        print("set [embeddings].model and [knowledge].folders in local.toml first")
        return 2
    index = embeddings.Index(cfg, llm)
    found = embeddings.files(cfg, Guard(cfg, tty_confirm).deny)
    todo = index.stale(found)
    print(f"{len(found)} files, {len(todo)} new or changed")
    added = index.update(todo, note=lambda m: print(f"\033[2m  {m}\033[0m", file=sys.stderr))
    print(f"indexed {added} passages from {len(todo)} files")
    return 0


def run_voice(cfg: dict, session: Session, approve: dict, log: ActionLog, device) -> int:
    from .voice import loop
    try:
        voice = loop.build(cfg, device)
    except (ImportError, RuntimeError) as e:
        print(f"agent: voice: {e}", file=sys.stderr)
        return 1
    session.voice = True
    approve["fn"] = voice.confirm
    loop.start(voice)
    log.write(tool="session", args={"mode": "voice", "model": session.llm.model})
    try:
        loop.run(cfg, voice, Agent(session.llm, session), log, on_tool=show_tool)
    except KeyboardInterrupt:
        print()
    desktop_env.state(cfg, "idle")
    # The audio and model libraries keep native threads that crash when the
    # interpreter tears them down: leave without that teardown.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def repl(cfg: dict, llm: LLM, make_agent, chat: bool) -> int:
    agent = make_agent(chat)
    while True:
        print(f"{'chat' if agent.session is None else 'agent'} · {llm.model} · /help", file=sys.stderr)
        while True:
            try:
                text = input("\033[36m›\033[0m ").strip()
            except EOFError:
                print()
                return 0
            if not text:
                continue
            command, _, arg = text.partition(" ")
            if command == "/help":
                print(REPL_HELP)
            elif command == "/models":
                try:
                    list_models(llm)
                except LLMError as e:
                    print(f"error: {e}", file=sys.stderr)
            elif command == "/model" and arg:
                llm.model = arg.strip()
                break
            elif command in ("/chat", "/tools"):
                agent = make_agent(command == "/chat")
                break
            elif command == "/clear":
                agent.reset()
                print("cleared", file=sys.stderr)
            else:
                try:
                    run_once(agent, text)
                except LLMError as e:
                    print(f"\nerror: {e}", file=sys.stderr)
                except KeyboardInterrupt:
                    print("\n[stopped]", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(prog="agent", description="local desktop agent")
    ap.add_argument("prompt", nargs="*", help="one request; omit for a REPL")
    ap.add_argument("--chat", action="store_true", help="plain chat, no tools")
    ap.add_argument("--model", help="override [llm].model")
    ap.add_argument("--models", action="store_true", help="list the server's models")
    ap.add_argument("--check", action="store_true", help="health check")
    ap.add_argument("--mcp", action="store_true", help="list MCP servers and tools, refresh their cache")
    ap.add_argument("--index", action="store_true", help="build the search_notes index")
    ap.add_argument("--voice", action="store_true", help="voice loop")
    ap.add_argument("--ptt", action="store_true", help="push-to-talk: trigger the running voice loop")
    ap.add_argument("--voice-debug", action="store_true", help="mic level and wake-word score")
    ap.add_argument("--devices", action="store_true", help="list audio inputs")
    ap.add_argument("--fetch-voice", action="store_true", help="download the voice models")
    ap.add_argument("--device", help="audio input for --voice / --voice-debug (number or name)")
    ap.add_argument("--eval", nargs="?", const=str(config.CODE_DIR / "evals/cases.toml"), metavar="FILE",
                    help="replay check against the real model; nothing is executed")
    a = ap.parse_args()

    if a.ptt:                                   # the keybind: no config, no model, just a signal
        from .voice import loop
        return loop.push_to_talk()
    cfg = config.load()
    if a.devices:
        from .voice.audio import inputs
        print(inputs())
        return 0
    if a.fetch_voice:
        from .voice import models
        return models.fetch(cfg["voice"])
    if a.voice_debug:
        from .voice import loop
        try:
            return loop.debug(cfg, a.device)
        except KeyboardInterrupt:
            print()
            return 0
    if a.model:
        cfg["llm"]["model"] = a.model
    llm = LLM(cfg)
    try:
        if a.models:
            return list_models(llm)
        if a.check:
            return check(cfg, llm)
        if a.mcp:
            return list_mcp(cfg)
        if a.index:
            return build_index(cfg, llm)
        if not llm.model:
            print(f"agent: {NO_MODEL}", file=sys.stderr)
            return 2

        log = ActionLog(cfg)
        approve = {"fn": tty_confirm}            # voice mode swaps in spoken approval
        session = Session(cfg, Guard(cfg, lambda s, keyboard=False: approve["fn"](s, keyboard=keyboard)), log, llm)
        hub = mcp.Hub(cfg)
        if hub.specs:
            session.providers.append(hub)
            hub.tools()
            for name, err in hub.errors.items():
                print(f"\033[2m[mcp] {name}: {err}\033[0m", file=sys.stderr)
        if a.eval:
            return evals.run(Path(a.eval), llm, session)
        if a.voice:
            return run_voice(cfg, session, approve, log, a.device)
        log.write(tool="session", args={"mode": "chat" if a.chat else "text", "model": llm.model})

        def make_agent(chat: bool) -> Agent:
            return Agent(llm, None if chat else session)

        if a.prompt:
            return run_once(make_agent(a.chat), " ".join(a.prompt))
        return repl(cfg, llm, make_agent, a.chat)
    except LLMError as e:
        print(f"agent: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print()
        return 130
