#!/usr/bin/env bash
# Sets up this PC for coding agents. Run as your user, after `sudo ./root.sh`. Safe to run
# again. It restarts the agent screens only when none is open, and never T3 Code.
set -euo pipefail
here=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
lib=$HOME/.local/lib/agent-box
units=$HOME/.config/systemd/user
conf=$HOME/.config/t3os

link() { mkdir -p "$(dirname "$2")"; ln -sfn "$1" "$2"; }

link "$here/lib" "$lib"
link "$lib/t3os-space" "$HOME/.local/bin/t3os-space"
link "$here/units/t3os-spaced.service" "$units/t3os-spaced.service"
link "$here/units/t3os-space-limit.conf" "$units/t3os-space-.slice.d/90-limit.conf"
link "$here/units/update-agents.service" "$units/update-agents.service"
link "$here/units/update-agents.timer" "$units/update-agents.timer"
link "$here/units/agent-tmp.conf" "$HOME/.config/user-tmpfiles.d/agent-tmp.conf"
[[ ! -e $units/t3code.service ]] || link "$here/units/t3code-agent-box.conf" "$units/t3code.service.d/agent-box.conf"

# The manifest. Omarchy links this file into each agent. Keep rules that somebody else wrote.
agents=$HOME/.agents/AGENTS.md
if [[ -f $agents && ! -L $agents ]] && grep -qvE '^(<!--.*-->)?[[:space:]]*$' "$agents"; then
  echo "! $agents has your own rules, so it stays. Merge $here/AGENTS.md by hand." >&2
else
  link "$here/AGENTS.md" "$agents"
fi

# The window manager of the agent screens: one desktop, and no keys that open missing apps.
mkdir -p "$conf" "$HOME/.cache/tmp" && chmod 700 "$conf" "$HOME/.cache/tmp"
sed -e 's|<number>4</number>|<number>1</number>|' -e 's|<animateIconify>yes|<animateIconify>no|' \
  -e '/<keybind key="A-Print">/,/<\/keybind>/d' -e '/<keybind key="Print">/,/<\/keybind>/d' \
  -e '/<keybind key="W-e">/,/<\/keybind>/d' \
  -e 's|<keyboard>|<keyboard><rebindOnMappingNotify>no</rebindOnMappingNotify>|' \
  /etc/xdg/openbox/rc.xml >"$conf/openbox-rc.xml"
if [[ ! -s $conf/vncpasswd ]]; then
  (umask 077
    /usr/bin/python3 -c 'import secrets
print("".join(secrets.choice("abcdefghijkmnopqrstuvwxyz23456789") for _ in range(8)), end="")' >"$conf/vnc-password"
    vncpasswd -f <"$conf/vnc-password" >"$conf/vncpasswd")
fi

# Claude Code and Codex: the desktop tools, and the hook that points shells at the screen.
/usr/bin/python3 "$here/configure_agents.py" "$lib"
claude mcp get desktop >/dev/null 2>&1 ||
  claude mcp add --scope user desktop -- /usr/bin/python3 "$lib/desktop_mcp.py"

systemctl --user daemon-reload
systemctl --user enable --now systemd-tmpfiles-clean.timer update-agents.timer
systemctl --user enable t3os-spaced.service
if [[ -n $("$lib/t3os-space" list 2>/dev/null) ]]; then
  echo "! agent screens are open. Run 'systemctl --user restart t3os-spaced' when they are not in use." >&2
else
  systemctl --user restart t3os-spaced.service
fi
