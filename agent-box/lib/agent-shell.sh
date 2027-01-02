# shellcheck shell=bash
# Points the shell commands of an agent session at its private screen, once it has one.
# Without one, this changes nothing. Claude and Codex load it through BASH_ENV. Bash skips
# that when stdin is a socket, so Claude's SessionStart hook sources it too. It runs before
# each script, so use only builtins.
# Adapted from pingdotgg/t3os (MIT, see LICENSE.t3os).
#
# A nested agent inherits both session IDs. T3OS_AGENT comes from the inner agent's settings.
case ${T3OS_AGENT:-} in
  claude) _t3os_key=${CLAUDE_CODE_SESSION_ID:-} ;;
  codex) _t3os_key=${CODEX_THREAD_ID:-} ;;
  *) _t3os_key=${CLAUDE_CODE_SESSION_ID:-${CODEX_THREAD_ID:-}} ;;
esac
if [[ $_t3os_key =~ ^[a-zA-Z0-9-]{1,64}$ ]]; then
  if [[ -n ${T3OS_SCREEN:-} && ${DISPLAY:-} == "${T3OS_SCREEN#* }" && ${T3OS_SCREEN% *} != "$_t3os_key" ]]; then
    unset DISPLAY # the screen of the outer agent
  fi
  # :0 to :9 is the real desktop, which an agent in a terminal inherits. Keep other displays,
  # such as those of SSH forwarding and xvfb-run. T3OS_SCREEN is set after the first time, so
  # `env -u DISPLAY` and `DISPLAY=:0` still work in a child shell.
  # Every account can write to /tmp. Trust a screen only in this user's own folder.
  if [[ ${DISPLAY:-} =~ ^(:[0-9](\.0)?)?$ && -O /tmp/t3os-spaces && ! -L /tmp/t3os-spaces &&
    -r /tmp/t3os-spaces/by-key/$_t3os_key ]] &&
    read -r _t3os_display <"/tmp/t3os-spaces/by-key/$_t3os_key" &&
    [[ ${T3OS_SCREEN:-} != "$_t3os_key $_t3os_display" ]] &&
    [[ $_t3os_display =~ ^:1[0-9][0-9]$ && -S /tmp/.X11-unix/X${_t3os_display#:} ]]; then
    export DISPLAY="$_t3os_display" T3OS_SCREEN="$_t3os_key $_t3os_display"
    # Otherwise apps prefer Wayland and open on the real desktop.
    unset WAYLAND_DISPLAY GDK_SCALE
    export GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb ELECTRON_OZONE_PLATFORM_HINT=x11 \
      OZONE_PLATFORM=x11 MOZ_ENABLE_WAYLAND=0 XDG_SESSION_TYPE=x11
  fi
  # Apart from the block above, because Claude's shell snapshot resets PATH in between.
  if [[ ${DISPLAY:-} =~ ^:1[0-9][0-9]$ && ${T3OS_SCREEN:-} == "$_t3os_key $DISPLAY" &&
    :$PATH: != *":$HOME/.local/lib/agent-box/bin:"* ]]; then
    PATH=$HOME/.local/lib/agent-box/bin:$PATH
  fi
fi
unset _t3os_key _t3os_display
