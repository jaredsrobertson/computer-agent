#!/usr/bin/env bash
# =============================================================================
# install.sh — set up computer-agent for this user. Safe to run again.
#
#   ./install.sh [--enable-voice] [--enable-webui] [--no-voice] [--no-webui]
#
#   venv         ~/.local/share/computer-agent/venv (Python 3.12 via uv), this
#                repo installed editable with the web and voice extras
#   launcher     ~/.local/bin/agent
#   llama-swap   ~/.config/llama-swap/config.yaml -> this repo's file (an
#                existing file is kept as config.yaml.bak-<time>)
#   units        llama-swap (enabled), agent-voice and open-webui (linked;
#                enabled only with --enable-voice / --enable-webui)
#   Open WebUI   its own venv in ~/.local/share/open-webui (large: pulls torch)
#   migration    notes and voice models from the old agent, if present
#
# Packages are not installed: missing ones are listed (packages.txt).
# The old agent is never deleted here: a removal list is printed at the end.
# =============================================================================
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
VENV="$DATA/computer-agent/venv"
VOICE_DIR="$DATA/computer-agent/voice"
WEBUI_DIR="$DATA/open-webui"
BIN="$HOME/.local/bin"
OLD_DATA="$DATA/agent"
STAMP="$(date +%Y%m%d-%H%M%S)"

VOICE=true WEBUI=true ENABLE_VOICE=false ENABLE_WEBUI=false
for arg in "$@"; do
    case "$arg" in
        --enable-voice) ENABLE_VOICE=true ;;
        --enable-webui) ENABLE_WEBUI=true ;;
        --no-voice)     VOICE=false ;;
        --no-webui)     WEBUI=false ;;
        -h|--help)      sed -n '3,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "install.sh: unknown option $arg" >&2; exit 2 ;;
    esac
done

section() { printf '\n=== %s ===\n' "$1"; }
say()     { printf '  %s\n' "$*"; }
warn()    { printf '  ! %s\n' "$*"; WARNINGS=$((WARNINGS + 1)); }
WARNINGS=0

# --- packages -------------------------------------------------------------------
section "Packages"
missing=()
while read -r pkg _; do
    [[ -z "$pkg" || "$pkg" == \#* ]] && continue
    pacman -Q "$pkg" &>/dev/null || missing+=("$pkg")
done < "$REPO/packages.txt"
if ((${#missing[@]})); then
    warn "not installed: ${missing[*]}  (paru -S --needed ${missing[*]})"
else
    say "all present"
fi
command -v llama-server &>/dev/null || warn "llama-server not found: install a llama.cpp package for this GPU"
command -v uv &>/dev/null || { warn "uv is required"; exit 1; }

# --- venv -------------------------------------------------------------------------
section "Python environment"
extras="web"
$VOICE && extras="web,voice"
if [[ ! -x "$VENV/bin/python" ]]; then
    uv venv -q --python 3.12 "$VENV" || { warn "could not create $VENV"; exit 1; }
fi
if uv pip install -q --python "$VENV/bin/python" -e "${REPO}[${extras}]"; then
    say "installed with [$extras] in $VENV"
else
    warn "pip install failed"; exit 1
fi
if $VOICE; then
    # Its declared Linux dependency (tflite-runtime) has no Python 3.12 builds;
    # it runs on onnxruntime, which the voice extra installs.
    if uv pip install -q --python "$VENV/bin/python" --no-deps openwakeword; then say "openWakeWord (no-deps)"
    else warn "openWakeWord install failed"; fi
fi

# --- launcher -----------------------------------------------------------------------
section "Launcher"
mkdir -p "$BIN"
launcher="$BIN/agent"
[[ -L "$launcher" ]] && rm -f "$launcher"          # an earlier test symlink
printf '#!/bin/sh\n# computer-agent launcher (written by %s/install.sh)\nexec "%s/bin/agent" "$@"\n' \
    "$REPO" "$VENV" > "$launcher"
chmod 755 "$launcher"
say "$launcher -> $VENV/bin/agent"

# --- llama-swap ------------------------------------------------------------------------
section "llama-swap"
cfg="$CONF/llama-swap/config.yaml"
mkdir -p "$(dirname "$cfg")"
if [[ -L "$cfg" && "$(readlink -f "$cfg")" == "$REPO/llama-swap/config.yaml" ]]; then
    say "config linked"
else
    [[ -e "$cfg" ]] && mv "$cfg" "$cfg.bak-$STAMP" && say "kept the old config as $cfg.bak-$STAMP"
    ln -s "$REPO/llama-swap/config.yaml" "$cfg" && say "config linked"
fi

# --- units ---------------------------------------------------------------------------------
section "Services"
for unit in llama-swap agent-voice open-webui; do
    systemctl --user link "$REPO/units/$unit.service" &>/dev/null || {
        # `link` refuses when a plain file of that name exists: keep it aside, link ours
        own="$CONF/systemd/user/$unit.service"
        [[ -f "$own" && ! -L "$own" ]] && mv "$own" "$own.bak-$STAMP" && say "kept the old $unit.service as $own.bak-$STAMP"
        systemctl --user link "$REPO/units/$unit.service" &>/dev/null || warn "could not link $unit.service"
    }
done
systemctl --user daemon-reload
enable() {
    if systemctl --user enable --now "$1.service" &>/dev/null; then say "$1: enabled and running"
    else warn "$1: could not enable"; fi
}
enable llama-swap
if $VOICE && $ENABLE_VOICE; then enable agent-voice
elif systemctl --user is-enabled --quiet agent-voice.service 2>/dev/null; then say "agent-voice: enabled"
else say "agent-voice: linked, not enabled (--enable-voice)"; fi

# --- Open WebUI -------------------------------------------------------------------------------
section "Open WebUI"
if ! $WEBUI; then
    say "skipped (--no-webui)"
else
    if [[ ! -x "$WEBUI_DIR/venv/bin/open-webui" ]]; then
        say "installing into $WEBUI_DIR/venv (large; several minutes)"
        mkdir -p "$WEBUI_DIR/data"
        if { [[ -x "$WEBUI_DIR/venv/bin/python" ]] || uv venv -q --python 3.12 "$WEBUI_DIR/venv"; } \
            && uv pip install -q --python "$WEBUI_DIR/venv/bin/python" open-webui; then say "installed"
        else warn "Open WebUI install failed"; fi
    else
        say "present"
    fi
    if $ENABLE_WEBUI; then enable open-webui
    elif systemctl --user is-enabled --quiet open-webui.service 2>/dev/null; then
        systemctl --user try-restart open-webui.service    # picks up the llama-swap settings
        say "open-webui: enabled (http://127.0.0.1:8080)"
    else say "open-webui: linked, not enabled (--enable-webui; or start it: systemctl --user start open-webui)"; fi
fi

# --- migration from the old agent ----------------------------------------------------------------
section "Old agent"
old_notes="$STATE/agent/memory.md" new_notes="$STATE/computer-agent/memory.md"
if [[ -s "$old_notes" && ! -e "$new_notes" ]]; then
    mkdir -p "$(dirname "$new_notes")" && cp "$old_notes" "$new_notes" && say "notes copied to $new_notes"
fi
if [[ -d "$OLD_DATA" ]]; then
    for d in wakewords kokoro whisper; do
        [[ -d "$OLD_DATA/$d" && ! -e "$VOICE_DIR/$d" ]] && mkdir -p "$VOICE_DIR" \
            && cp -R "$OLD_DATA/$d" "$VOICE_DIR/" && say "voice models: $d copied"
    done
fi
old=()
for p in "$OLD_DATA" "$CONF/agent" "$STATE/agent" "$HOME/.local/bin/uv" "$HOME/.local/bin/uvx"; do
    [[ -e "$p" ]] && old+=("$p")
done
pkgs=()
for p in ollama ollama-cuda ollama-rocm; do pacman -Q "$p" &>/dev/null && pkgs+=("$p"); done
if ((${#old[@]} + ${#pkgs[@]})); then
    say "left from the old agent (not touched). When this install works, remove with:"
    ((${#old[@]})) && printf '      rm -rf %s\n' "${old[*]}"
    ((${#pkgs[@]})) && printf '      sudo pacman -Rns %s\n' "${pkgs[*]}"
else
    say "nothing left"
fi

# --- check ---------------------------------------------------------------------------------------
section "Check"
if $VOICE; then
    if "$VENV/bin/agent" --fetch-voice >/dev/null 2>&1; then say "voice models ready"
    else warn "voice models missing: run agent --fetch-voice (a custom wake word is your own file)"; fi
fi
"$VENV/bin/agent" --check | sed 's/^/  /'
((PIPESTATUS[0])) && warn "agent --check reported a problem"
((WARNINGS)) && { printf '\n%d warning(s)\n' "$WARNINGS"; exit 1; }
printf '\ndone\n'
