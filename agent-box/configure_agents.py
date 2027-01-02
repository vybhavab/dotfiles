"""Adds the agent-box settings to ~/.claude/settings.json and ~/.codex/config.toml.

Changes nothing else in them, and nothing at all when they are there already.
usage: configure_agents.py <lib folder>
"""

import json
import os
import sys
import tomllib
from pathlib import Path


def save(path: Path, text: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path = path.resolve()  # keep a symlink
    new = path.with_name(path.name + ".new")
    new.write_text(text)
    if path.exists():
        os.chmod(new, path.stat().st_mode & 0o777)
    new.replace(path)
    print(f"updated {path}")


def claude(path: Path, shell: str) -> None:
    old = json.loads(path.read_text()) if path.exists() else {}
    new = json.loads(json.dumps(old))
    new.setdefault("env", {}).update(BASH_ENV=shell, T3OS_AGENT="claude")
    hook = ('case "$CLAUDE_ENV_FILE" in */session-env/*/sessionstart-hook-*.sh) '
            f"echo '. {shell}' >> \"$CLAUDE_ENV_FILE\" ;; esac")
    starts = new.setdefault("hooks", {}).setdefault("SessionStart", [])
    if not any(h.get("command") == hook for group in starts for h in group.get("hooks", [])):
        starts.append({"hooks": [{"type": "command", "command": hook}]})
    if new != old:
        save(path, json.dumps(new, indent=2) + "\n")


def codex(path: Path, shell: str, mcp: str) -> None:
    text = path.read_text() if path.exists() else ""
    old = tomllib.loads(text)
    blocks = {
        ("mcp_servers", "desktop"):
            # Codex asks before each MCP call, and `codex exec` cannot answer. These tools
            # only reach the session's own screen.
            f'command = "/usr/bin/python3"\nargs = ["{mcp}"]\ndefault_tools_approval_mode = "approve"\n',
        ("shell_environment_policy", "set"): f'BASH_ENV = "{shell}"\nT3OS_AGENT = "codex"\n',
        # A snapshot can restore the first DISPLAY after BASH_ENV runs.
        ("features",): "shell_snapshot = false\n",
    }
    for keys, body in blocks.items():
        table = old
        for key in keys:
            table = table.get(key, {})
        if all(table.get(k) == v for k, v in tomllib.loads(body).items()):
            continue
        if table:
            print(f"! {path} has its own [{'.'.join(keys)}]. Add this to it:\n{body}", file=sys.stderr)
            continue
        text = f"{text.rstrip()}\n\n[{'.'.join(keys)}]\n{body}".lstrip()
    new = tomllib.loads(text)  # never save a file that Codex cannot read
    if new != old:
        save(path, text)


if __name__ == "__main__":
    lib = sys.argv[1]
    claude(Path.home() / ".claude/settings.json", f"{lib}/agent-shell.sh")
    codex(Path.home() / ".codex/config.toml", f"{lib}/agent-shell.sh", f"{lib}/desktop_mcp.py")
