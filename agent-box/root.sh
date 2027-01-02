#!/usr/bin/env bash
# The part of agent-box that needs root. Safe to run again. setup.sh does the rest.
set -euo pipefail
((EUID == 0)) || { echo "run with sudo" >&2; exit 1; }

packages=(
  # Agent screens
  tigervnc openbox xdotool xterm xorg-xdpyinfo xorg-xwininfo xorg-xprop xorg-xmodmap xorg-server-xvfb xorg-xauth
  # Tools that agents reach for
  bc bind git-delta go-yq hyperfine just lsof openbsd-netcat python-pillow shfmt strace tig tokei tree
)
pacman -S --needed --noconfirm -- "${packages[@]}"

# The daily cleanup of /tmp must not remove the control socket of the agent screens.
echo 'x /tmp/t3os-spaces' >/etc/tmpfiles.d/t3os-spaces.conf

# After a kernel panic, restart in 10 s instead of hanging until somebody presses the button.
# Not panic_on_oops, as in t3os: this is also a desktop, and most oopses leave it usable.
echo 'kernel.panic = 10' >/etc/sysctl.d/90-agent-box.conf
sysctl -q -p /etc/sysctl.d/90-agent-box.conf
