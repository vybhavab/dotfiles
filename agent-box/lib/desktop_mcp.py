"""Desktop MCP server: lets Claude Code and Codex see and drive a screen with
screenshots, the mouse, and the keyboard.

Adapted from pingdotgg/t3os 5983302 (MIT, see LICENSE.t3os) for a PC that also has a
Wayland desktop. Changes are marked "devbox:".

Each agent session gets its own screen (a t3os-space) on its first GUI action.
The session holds one connection to the t3os-space daemon, and the daemon
deletes the space 30 minutes after that connection closes, even if this process
is killed or runs in Codex's sandbox. You watch any space with
`t3os-space view N`. T3OS_DISPLAY=:N makes a session share that X screen instead.

The space is tagged with the session's key (Claude's CLAUDE_CODE_SESSION_ID, or
the thread id Codex sends with each tool call), so the session's shell commands
get its DISPLAY too (see agent-shell.sh).

Standard library only. Codex starts one of these per thread and keeps it until
its app server restarts, so the process must stay small.

setup.sh registers it for each agent:
  claude mcp add --scope user desktop -- /usr/bin/python3 <this file>
  ~/.codex/config.toml: [mcp_servers.desktop], with default_tools_approval_mode = "approve"
"""

import base64
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time

SHARED_DISPLAY = os.environ.get("T3OS_DISPLAY")
SPACES = "/tmp/t3os-spaces"
BUTTONS = {"left": "1", "middle": "2", "right": "3"}
SCROLL = {"up": "4", "down": "5", "left": "6", "right": "7"}
KEYS_WAIT = 0.2  # seconds an app needs to read its keys before and after a change of the keyboard
TYPING_MARK = "0x10005433"  # "T3" in X11's vendor-specific keysym range
# devbox: not google-chrome-stable, which adds the Wayland flags and extensions of ~/.config/chrome-flags.conf.
# No extensions: a password manager that installs itself in each new profile can connect to its unlocked app.
CHROME = ["/opt/google/chrome/google-chrome", "--force-dark-mode", "--ozone-platform=x11", "--password-store=basic",
          "--no-first-run", "--no-default-browser-check", "--start-maximized",
          "--disable-extensions"]

SCREENS = """You get a private X11 screen for this session, separate from the real desktop
of the user. The desktop tools show the private screen and control it. It starts at your first desktop tool call. Call screen_info before
you start a GUI app from the shell. Wait for its reply. Shells start headless
and should then use the private DISPLAY. Check it before starting the app.
To keep a GUI app open after its shell command ends, start it
with `setsid -f` or the launch tool. The screen and its apps stop 30
minutes after the session ends."""

SHARED = """Your desktop tools use the shared screen DISPLAY={d}. Other sessions and
people can use it too."""

space: dict = {}  # n, display, port once this session has a screen
lock = threading.Lock()  # tools can run in parallel; they share one space
input_lock = threading.Lock()  # a click during typing can send half the text to another field
notices: list[str] = []  # told to the agent once, in the next tool result
session = {"key": os.environ.get("CLAUDE_CODE_SESSION_ID", "")}  # Codex: set from each call
calling = threading.local()  # .id: the tool call that this thread runs. .typing: see type_text
cancelled: set = set()  # ids of tool calls that the person stopped, for example with Escape


class Image:
    """A PNG tool result."""

    def __init__(self, data: bytes) -> None:
        self.data = data


def daemon(msg: dict, retry: bool = True) -> dict:
    """Sends one request on this session's daemon connection. Opens it and
    creates the space on first use. Call with lock held."""
    if "conn" not in space:
        # Every account can write to /tmp. Whoever owns this folder owns the socket in
        # it, gets this session's commands, and chooses the screen that it uses.
        try:
            owner = os.lstat(SPACES)
        except OSError:
            owner = None  # no service yet: the connection below says so
        if owner and (not stat.S_ISDIR(owner.st_mode) or owner.st_uid != os.getuid()):
            raise RuntimeError(f"{SPACES} does not belong to this user, so this session gets no screen. The open "
                               f"screens of user ID {owner.st_uid} can be in it. Ask your user before you delete it.")
        conn = socket.socket(socket.AF_UNIX)
        try:
            conn.connect(f"{SPACES}/ctl.sock")
        except OSError as error:
            conn.close()
            raise RuntimeError(f"the screen service does not answer ({error}). After a start of the PC it "
                               "can need 40 seconds. Wait, then try again.") from None
        space["conn"], space["io"] = conn, conn.makefile()
    try:
        space["conn"].sendall((json.dumps(msg) + "\n").encode())
        line = space["io"].readline()
        if not line:
            raise ConnectionError("the t3os-space daemon closed the connection")
    except OSError:
        # The daemon restarted, which deleted this session's screen. Start over
        # with a new one, so the session keeps working.
        drop()
        if msg["op"] != "create" or not retry:
            raise RuntimeError("this session has no screen now. t3os-spaced restarted and "
                               "removed it. Call screen_info for a new screen.")
        return daemon(msg, retry=False)
    reply = json.loads(line)
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply


def drop() -> None:
    """Forgets this session's screen and closes its daemon connection."""
    if "conn" in space:
        space["io"].close()
        space["conn"].close()
    space.clear()


def owned() -> bool:
    """Whether the daemon still holds this session's connection, and so its
    screen. A restarted daemon closed it, and may have given the same screen
    number to another session, so the X socket alone proves nothing."""
    try:
        return space["conn"].recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) != b""
    except BlockingIOError:
        return True  # open, nothing to read
    except OSError:
        return False


def answers(path: str) -> bool:
    """Whether a server listens on this socket. A killed X server leaves the file."""
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(2)
        try:
            probe.connect(path)
        except OSError:
            return False
    return True


def folder() -> str:
    """The session's working directory, or / while it does not exist. Not the home folder:
    a command with a relative path must not change a file there."""
    try:
        return os.getcwd()
    except FileNotFoundError:
        # The agent removed its worktree, or left a branch and came back. Then there is a new
        # folder with the same path, but this process is still in the old one.
        path = os.readlink("/proc/self/cwd").removesuffix(" (deleted)")
        return path if os.path.isdir(path) else "/"


def display() -> str:
    """This session's display. Creates its space on first use."""
    if SHARED_DISPLAY:
        return SHARED_DISPLAY
    with lock:
        old = space.get("display")
        if old and (not owned() or not answers(f"/tmp/.X11-unix/X{100 + space['n']}")):
            # The daemon restarted, or the screen's X server died. Dropping the
            # connection deletes what is left of it; make a new one.
            drop()
            session["lost_screen"] = True
        if "display" not in space:
            with open(f"/proc/{os.getppid()}/comm") as f:
                agent = f.read().strip()
            space.update(daemon({"op": "create", "key": session["key"],
                                 "label": f"{agent.capitalize()} · {os.path.basename(folder()) or '/'}"}))
            if session.pop("lost_screen", False):
                notices.append(f"Your old screen is gone. You now have a new empty screen, "
                               f"DISPLAY={space['display']}. Start your apps again on "
                               f"DISPLAY={space['display']}. Chrome now saves downloads in "
                               f"~/Downloads/screen-{space['n']}/.")
        if hasattr(calling, "typing"):
            if calling.typing not in (None, space["conn"]):
                raise RuntimeError("The screen was replaced while typing. The rest of the text was not typed.")
            calling.typing = space["conn"]
        return space["display"]


def current() -> dict:
    """A copy of this session's screen state, creating the screen if needed."""
    display()
    with lock:
        return dict(space)


def told(text: str = "ok") -> str:
    """A tool's reply, plus any notice the agent has not seen yet."""
    with lock:
        extra = notices[:]
        notices.clear()
    return "\n".join([text, *extra])


def run(*args: str, timeout: float = 30) -> bytes:
    """Runs a command on this session's screen and returns its stdout."""
    out = subprocess.run(args, env={**os.environ, "DISPLAY": display()}, capture_output=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode(errors="replace").strip() or f"{args[0]} failed")
    # xdotool warns on both press and release but exits 0 and sends the other keys.
    if args[:2] == ("xdotool", "key") and b"No such key name" in out.stderr:
        warnings = dict.fromkeys(out.stderr.decode(errors="replace").splitlines())
        raise RuntimeError(told("\n".join(warnings) + "\nOther keys may have been pressed."))
    return out.stdout


def spawn(args: list[str]) -> str:
    """Starts a GUI program on this session's screen without waiting for it,
    in the session's working directory. In a space the daemon starts it inside
    the space's slice as a systemd unit; returns the unit name, or "" when the
    screen is shared."""
    if SHARED_DISPLAY:
        subprocess.Popen(args, env={**os.environ, "DISPLAY": SHARED_DISPLAY}, cwd=folder(), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ""
    display()
    with lock:
        unit = f"t3os-space-{space['n']}-{os.urandom(4).hex()}.service"
        daemon({"op": "run", "argv": args, "cwd": folder(), "unit": unit})
    return unit


def xprop(d: str, *args: str) -> str | None:
    out = subprocess.run(["xprop", *args], env={**os.environ, "DISPLAY": d}, capture_output=True,
                         text=True, timeout=10)
    return out.stdout if out.returncode == 0 else None


def app_windows(d: str, first_only: bool = False) -> list[str] | None:
    """Top-level app windows on display d as "id x y width height title" lines,
    without the tint2 top bar. None if the window manager is not up yet.
    Windows that close during the scan are skipped. first_only stops at the
    first app window."""
    env = {**os.environ, "DISPLAY": d}
    out = xprop(d, "-root", "_NET_CLIENT_LIST")
    if out is None:
        raise RuntimeError(f"cannot read windows on {d}")
    if "window id" not in out:
        return None  # no _NET_CLIENT_LIST yet: openbox is still starting
    rows = []
    for wid in re.findall(r"0x[0-9a-f]+", out.split("#", 1)[1]):
        kind = xprop(d, "-id", wid, "_NET_WM_WINDOW_TYPE")
        if kind is None or "_NET_WM_WINDOW_TYPE_DOCK" in kind:
            continue
        if first_only:
            return [wid]
        name = subprocess.run(["xdotool", "getwindowname", wid], env=env, capture_output=True, text=True,
                              errors="replace", timeout=5)
        # xdotool getwindowgeometry adds the title bar and border to the position twice.
        geo = subprocess.run(["xwininfo", "-id", wid], env=env, capture_output=True, text=True,
                             errors="replace", timeout=5)
        if name.returncode != 0 or geo.returncode != 0:
            continue
        place = re.findall(r"^  (?:Absolute upper-left [XY]|Width|Height): +(-?\d+)$", geo.stdout, re.M)
        if len(place) >= 4:
            title = " ".join(name.stdout.strip().splitlines())  # one row per window
            rows.append(f"{wid} {' '.join(place[-4:])} {title}")
    return rows


# ------------------------------------------------------------------ tools

TOOLS: dict = {}


def tool(fn):
    """Registers fn as an MCP tool. Its docstring is the description, and its
    typed parameters are the input schema."""
    types = {int: "integer", float: "number", str: "string"}
    # Every idle agent session keeps this server open, so it does not load inspect.
    # Tools take ordinary named arguments, with optional arguments last.
    params = fn.__code__.co_varnames[:fn.__code__.co_argcount]
    required = len(params) - len(fn.__defaults__ or ())
    TOOLS[fn.__name__] = (fn, {
        "name": fn.__name__,
        "description": "\n".join(line.strip() for line in (fn.__doc__ or "").splitlines()),
        "inputSchema": {"type": "object",
                        "properties": {name: {"type": types[fn.__annotations__[name]]} for name in params},
                        "required": list(params[:required])},
    })
    return fn


def check_screen(d: str, kind: str) -> None:
    try:
        probe = subprocess.run(["xdpyinfo", "-display", d], capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{kind.capitalize()} screen {d} did not answer X11 within 30 seconds.") from None
    if probe.returncode:
        raise RuntimeError(f"Cannot connect to {kind} screen {d}.")


def tailnet_host(port: int) -> str:
    deadline = time.monotonic() + 1  # the daemon can still be busy with a new screen
    while True:
        try:
            status = subprocess.check_output(["tailscale", "serve", "status", "--json"],
                                             stderr=subprocess.DEVNULL, timeout=deadline - time.monotonic())
            forward = ((json.loads(status) or {}).get("TCP") or {}).get(str(port))
            if forward == {"TCPForward": f"localhost:{port}"}:
                # Tailscale can give the PC a different name, for example after a reinstall.
                info = subprocess.check_output(["tailscale", "status", "--json", "--peers=false"],
                                               stderr=subprocess.DEVNULL, timeout=deadline - time.monotonic())
                node = json.loads(info)
                if node.get("BackendState") != "Running":
                    return ""  # tailscale down keeps the forward and the name
                return node.get("Self", {}).get("DNSName", "").partition(".")[0]
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            return ""
        if forward or time.monotonic() + 0.1 > deadline:
            return ""
        time.sleep(0.1)


@tool
def screen_info() -> str:
    """Get the screen for this session. Call this before you start a GUI app.
    It returns DISPLAY and how a person can watch the screen. The reply also
    tells you how shell commands reach this screen."""
    if SHARED_DISPLAY:
        check_screen(SHARED_DISPLAY, "shared")
        return f"Shared screen DISPLAY={SHARED_DISPLAY}."
    s = current()
    d, port = s["display"], s["port"]
    check_screen(d, "private")
    shell = f'Run `echo "$DISPLAY"` in the next shell. If it differs, prefix GUI commands with DISPLAY={d}.'
    if host := tailnet_host(port):
        watch = f"To watch: vnc://{host}:{port} on the tailnet (without one, SSH tunnel to port {port})"
    else:
        host = os.uname().nodename
        watch = ("Could not confirm Tailscale sharing. To watch, use an SSH tunnel "
                 f"(`ssh -o ExitOnForwardFailure=yes -L {port}:localhost:{port} {host}`, then `vnc://localhost:{port}`)")
    return told(f"Private screen: space {s['n']}, DISPLAY={d}. {shell} {watch}, or run `t3os-space view {s['n']}` "
                f"on the desktop of this PC. The screen stops 30 minutes after this session ends. "
                f"Chrome saves downloads in ~/Downloads/screen-{s['n']}/.")


@tool
def screenshot():
    """Take a screenshot of the full screen (1440x900). Other tools use the
    pixel coordinates of this image. The windows tool lists the open windows."""
    s = None if SHARED_DISPLAY else current()
    # The default level (7) takes more CPU time than the rest of the screenshot. Level 1 gives the same pixels.
    image = Image(run("import", "-window", "root", "-define", "png:compression-level=1", "png:-"))
    if s is None:
        return image
    d = s["display"]
    hint = ""
    try:
        if not app_windows(d, first_only=True):
            hint = (f"No app windows on this screen ({d}) yet. "
                    f"Check that the app started with DISPLAY={d}.")
    except Exception:  # the hint is optional; never fail the screenshot
        pass
    if current() != s:  # a new screen can have the same number, but not the same connection
        raise RuntimeError(told("The screen was replaced during the screenshot. Take a new screenshot."))
    note = told(hint).strip()
    return [image, note] if note else image


def check_stop(done: str) -> None:
    """Keys and clicks wait for the text before them. The person can stop the agent in that time."""
    if getattr(calling, "id", None) in cancelled:
        raise RuntimeError(f"Stopped. {done}")


def mouse(x: int, y: int, *args: str, wait_for: str = "") -> str:
    with input_lock:
        check_stop("The mouse did nothing.")
        run("xdotool", "mousemove", str(x), str(y), *args)
        if wait_for:
            # Openbox can hold a button event back while the app already gets keys.
            # Xlib exits if the screen goes away, so it runs in a process of its own.
            try:
                run(sys.executable, "-IS", os.path.join(os.path.dirname(__file__), "wait_button.py"),
                    wait_for, timeout=15)
            except subprocess.TimeoutExpired:
                raise RuntimeError("The mouse action did not arrive within 15 seconds. "
                                   "Check the focus before you type.") from None
    return told()


@tool
def click(x: int, y: int, button: str = "left", count: int = 1) -> str:
    """Move the mouse to (x, y) and click. button: left, middle, or right.
    count: 2 gives a double click."""
    number = BUTTONS[button]
    return mouse(x, y, "click", "--repeat", str(count), number, wait_for=number)


@tool
def move(x: int, y: int) -> str:
    """Move the mouse to (x, y) with no click. Use this for hover menus."""
    return mouse(x, y)


@tool
def drag(x1: int, y1: int, x2: int, y2: int) -> str:
    """Drag with the left button from (x1, y1) to (x2, y2)."""
    # xdotool takes a negative x for an option. A failure after mousedown leaves the button down.
    if x1 < 0 or x2 < 0:
        raise ValueError("drag needs non-negative x coordinates")
    # Openbox starts the drag on the first motion. Give it a second one to move the window.
    # A drop on a page in Chrome needs three motions over the target. abs() keeps them on screen.
    end = [arg for x in (abs(x2 - 2), abs(x2 - 1), x2) for arg in ("mousemove", str(x), str(y2), "sleep", "0.02")]
    return mouse(x1, y1, "mousedown", "1", "sleep", "0.02",
                 "mousemove", str((x1 + x2) // 2), str((y1 + y2) // 2), "sleep", "0.02",
                 *end, "mouseup", "1", wait_for="1")


def type_keys(text: str) -> None:
    # In parts, because xdotool types all that it got, also after the person stopped the agent.
    # Each Return key is a part of its own, so a stop in the middle of a line does not run it.
    while text:
        check_stop("Only a part of the text was typed.")
        # It types about 140 characters per second. Leave room for a busy box.
        end = 1 if text[0] == "\r" else len(text[:100].split("\r")[0])
        run("xdotool", "type", "--delay", "12", "--", text[:end], timeout=33)
        text = text[end:]


def set_keys(codes: list[str], names: list[str]) -> None:
    """Puts each key name on a keycode. An empty name frees the keycode."""
    run("xmodmap", *[a for code, name in zip(codes, names) for a in ("-e", f"keycode {code} = {name}")])


def type_with_spare_keys(text: str) -> None:
    # xdotool puts a character that has no key on a spare key, and takes it off
    # again right after the press. An app that reads the key later loses the
    # character. So put them on spare keys before typing, and leave them there
    # until the app is done. Type in parts if there are more than spare keys.

    # The screen can outlive a process killed while typing. X11 uses the first four
    # keysyms for its two groups. Mark the fifth so the next process can reuse our
    # keys without taking any of the user's. Free them all even after a shorter text.
    keymap = run("xmodmap", "-pke").decode()
    borrowed = re.findall(rf"^keycode +(\d+) = (?:\S+ ){{4}}{TYPING_MARK}$", keymap, re.M)
    spare = borrowed + re.findall(r"^keycode +(\d+) =\s*$", keymap, re.M)
    if not spare:
        raise RuntimeError("this screen has no spare keys for characters outside ASCII")
    used = len(borrowed)
    try:
        while text:
            extra = list(dict.fromkeys(c for c in text if c > "\x9f"))
            end = text.index(extra[len(spare)]) if len(extra) > len(spare) else len(text)
            used = max(used, min(len(extra), len(spare)))
            set_keys(spare, [f"U{ord(c):04X} NoSymbol NoSymbol NoSymbol {TYPING_MARK}" for c in extra[:len(spare)]])
            time.sleep(KEYS_WAIT)
            try:
                type_keys(text[:end])
            finally:
                time.sleep(KEYS_WAIT)  # also after a stop, because the app still reads the last keys
            text = text[end:]
    finally:
        set_keys(spare, [""] * used)  # Openbox is busy for a while after each key, also an unused one


@tool
def type_text(text: str) -> str:
    """Type text into the window that has focus. A line break presses Return,
    so it can send a form."""
    # xdotool types "\n" as Linefeed, which GTK ignores, and "\r" as Return.
    text = text.replace("\r\n", "\n").replace("\n", "\r")
    with input_lock:
        check_stop("No text was typed.")
        # The text goes to xdotool in parts. When the screen dies, display() makes a new one,
        # and the rest must not go there. So this has the connection of the first part.
        calling.typing = None
        try:
            # Only a private screen has one owner of its spare keys.
            if text.isascii() or SHARED_DISPLAY:
                type_keys(text)
            else:
                type_with_spare_keys(text)
        finally:
            del calling.typing
    return told()


def without_alt(keys: str) -> str:
    """Replaces the key names that xdotool sends with Alt by their keycodes. The
    keyboard map says that Alt+F5 gives F5 too. The xdotool in Ubuntu reads
    that as "F5 needs Alt"."""
    names = r"\b(?:F\d+|KP_(?:Add|Divide|Multiply|Subtract))\b"
    if not re.search(names, keys):
        return keys
    keymap = run("xmodmap", "-pke").decode()

    def keycode(name: re.Match) -> str:
        found = re.search(rf"^keycode +(\d+) = {name[0]}\b", keymap, re.M)
        return found[1] if found else name[0]

    return re.sub(names, keycode, keys)


@tool
def key(keys: str) -> str:
    """Press keys. Use xdotool syntax. Examples: "Return", "ctrl+l", "alt+Tab".
    For keys in order, use "ctrl+a BackSpace"."""
    with input_lock:
        check_stop("No key was pressed.")
        run("xdotool", "key", "--", *without_alt(keys).split())
    return told()


@tool
def scroll(x: int, y: int, direction: str = "down", amount: int = 3) -> str:
    """Scroll at (x, y). direction: up, down, left, or right. amount: number of wheel steps."""
    return mouse(x, y, "click", "--repeat", str(amount), SCROLL[direction])


@tool
def windows() -> str:
    """List the app windows on this screen. Each row gives: id, x, y, width, height, title."""
    rows = app_windows(display())
    if rows is None:
        return told("no windows yet. The screen is still starting.")
    return told("\n".join(rows) or "no windows")


@tool
def open_url(url: str) -> str:
    """Open a URL in a new Google Chrome window on this screen. Each screen
    has its own new Chrome profile."""
    s = {} if SHARED_DISPLAY else current()
    profile = [f"--user-data-dir={os.path.expanduser('~')}/.cache/t3os/spaces/{s['n']}/chrome"] if s else []
    spawn([*CHROME, *profile, "--new-window", url])
    downloads = f" Downloads go to ~/Downloads/screen-{s['n']}/." if s else ""
    return told("opened. Wait for it to load. Then take a screenshot." + downloads)


@tool
def launch(command: str) -> str:
    """Start a GUI program on this screen. Examples: "xterm", an AppImage path,
    "pnpm dev:desktop". It runs in a login shell in your working directory.
    This tool does not wait for it. On a private screen, output goes to the
    journal. The reply then names the unit."""
    unit = spawn(["bash", "-lc", command])
    return told(f"started. Read output with: journalctl --user -u {unit}" if unit else "started")


@tool
def wait(seconds: float = 1.0) -> str:
    """Wait up to 30 seconds. Use this while a page or app loads."""
    time.sleep(min(seconds, 30))
    return told()


# ------------------------------------------------------------------ MCP over stdio

out_lock = threading.Lock()


def send(msg: dict) -> None:
    with out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def content(result) -> list[dict]:
    """A tool's return value as MCP content blocks."""
    items = result if isinstance(result, list) else [result]
    return [{"type": "image", "data": base64.b64encode(i.data).decode(), "mimeType": "image/png"}
            if isinstance(i, Image) else {"type": "text", "text": str(i)} for i in items]


def call(rid, params: dict) -> None:
    """Runs one tool call and sends its result. Tool errors go back to the
    agent as an error result, not a protocol error."""
    calling.id = rid
    key = (params.get("_meta") or {}).get("threadId")
    if key and not session["key"]:
        session["key"] = re.sub(r"[^A-Za-z0-9-]", "", str(key))[:64]
    try:
        fn = TOOLS[params["name"]][0]
        result = {"content": content(fn(**(params.get("arguments") or {})))}
    except Exception as e:
        result = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    send({"jsonrpc": "2.0", "id": rid, "result": result})


def serve() -> None:
    """Reads JSON-RPC requests from stdin, one per line. Tool calls run in
    their own threads, so a long wait does not block a screenshot."""
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if method == "notifications/cancelled":
            cancelled.add(params.get("requestId"))
        if rid is None or method is None:
            continue  # a notification, or a reply to us
        if method == "tools/call":
            threading.Thread(target=call, args=(rid, params), daemon=True).start()
            continue
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "desktop", "version": "1"},
                      "instructions": SHARED.format(d=SHARED_DISPLAY) if SHARED_DISPLAY else SCREENS}
        elif method == "tools/list":
            result = {"tools": [schema for _, schema in TOOLS.values()]}
        elif method == "ping":
            result = {}
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": rid, "result": result})


if __name__ == "__main__":
    serve()
