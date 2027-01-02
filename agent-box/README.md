# agent-box

What [t3os](https://github.com/pingdotgg/t3os) does for coding agents, on an Omarchy desktop
instead of a dedicated Ubuntu box. Based on t3os `5983302`, 2027-01-01. Files adapted from it
say so and are under [its license](LICENSE.t3os).

```bash
FILTER="agent_box" ./install.sh   # or: sudo ./root.sh && ./setup.sh
t3 service protect                # once, keeps T3 Code alive when memory runs out
```

| Part | What it does |
|---|---|
| `AGENTS.md` | What agents should know about this PC. Linked as `~/.agents/AGENTS.md` |
| `lib/t3os-space`, `lib/desktop_mcp.py` | A private X screen per agent session, with tools to look, click and type |
| `lib/agent-shell.sh`, `lib/bin/` | Shell commands and Chrome of that session use its screen, not the real desktop |
| `units/t3code-agent-box.conf` | Agents start headless, and keep temporary files on the disk. `systemd-oomd` spares T3 Code |
| `units/update-agents.*` | Updates Claude Code and Codex each day |
| `root.sh` | Packages, and a restart 10 s after a kernel panic |

Watch a screen: `t3os-space list`, then `t3os-space view N`. To take over, press Ctrl+Alt+M, then Options,
Input, and turn off "View only". From another computer, tunnel port 5910+N. The password is in
`~/.config/t3os/vnc-password`. Screens close 30 minutes after their session.

## Changed from t3os

- Apps on agent screens do not get the Wayland variables of the real session. With them, they
  open on the real desktop.
- Chrome on agent screens has no extensions. A password manager that installs itself in
  each new profile can connect to its unlocked app.
- No shared main screen, bar or wallpaper, and no tailnet forward (see `units/t3os-spaced.service`).

## Left out

- **Already there in Omarchy or this setup:** file watcher and open file limits, CPU performance
  profile, `ufw` with the Docker rules (stricter than the t3os firewall), key-only SSH, reflinks
  (btrfs), user namespaces.
- **Passwordless `sudo`:** a separate choice, with `omarchy sudo passwordless`. t3os wants it only
  on a PC with no personal logins.
- **Hardware watchdog:** on some boards it restarts the PC at once, and the disk needs an unlock.
- **Not needed here:** IPv4 first (IPv6 works), sleep off (nothing suspends this PC when idle),
  Wi-Fi fixes (Ethernet).
