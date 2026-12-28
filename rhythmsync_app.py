"""Starts RhythmSync as an app: the server runs without a console and the page opens in its own window (Edge or
Chrome, otherwise the usual browser). Closing the window stops everything: running work is ended and its song is put
back as it was before the unfinished step (gui2_safe.py). Standard library only."""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import yarg_config as cfg   # noqa: E402
import gui2_safe as safe   # noqa: E402
from app_name import APP_NAME   # noqa: E402
from gui2_setup import refresh_path   # noqa: E402

PORTS = range(8786, 8806)            # not 8766: a copy started with start_gui.bat may run there
CLOSED_TICKS, IDLE_TICKS = 4, 120    # looks, one a second (counted, so a PC that slept is not "idle")
NO_WINDOW = 0x08000000


def ask(port, timeout=2):
    """What answers on this port: {"home", "busy", "requests"} for RhythmSync, else None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/app", timeout=timeout) as r:
            d = json.loads(r.read())
        if not isinstance(d, dict) or "home" not in d:
            return None
        d["home"] = cfg.show_home(d["home"])         # it comes with the user's folder hidden
        return d
    except (OSError, ValueError):
        return None


def free(port):
    import socket
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def kill_with_me():
    """Everything this process starts ends with it, also when it is ended in Task Manager (a Windows job object)."""
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    job = k.CreateJobObjectW(None, None)
    info = (ctypes.c_byte * 144)()                                       # JOBOBJECT_EXTENDED_LIMIT_INFORMATION (x64)
    ctypes.c_uint32.from_buffer(info, 16).value = 0x2000 | 0x800         # KILL_ON_JOB_CLOSE | BREAKAWAY_OK
    k.SetInformationJobObject(job, 9, info, 144)
    k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]

    def add(proc):
        return k.AssignProcessToJobObject(job, int(proc._handle))
    add.close = lambda: k.TerminateJobObject(job, 1)
    return add


def browser():
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
            p = Path(os.environ.get(base) or "C:\\none") / rel
            if p.is_file():
                return p
    return None


def open_window(url):
    exe = browser()
    if exe is None:
        webbrowser.open(url)
        return None
    # its own profile, so it is a window of its own and never touches the user's browser
    return subprocess.Popen([str(exe), f"--app={url}", f"--user-data-dir={cfg.data_dir() / 'window'}", "--no-first-run",
                             "--no-default-browser-check", "--disable-background-mode", "--disable-extensions",
                             "--disable-sync", "--window-size=1500,950"])


def window_open():
    """Is the app's own window there? Edge and Chrome keep this file in their profile for as long as they run."""
    return (cfg.data_dir() / "window" / "lockfile").exists()


def stop(srv, port):
    """Asks the server to stop everything and clear up, ends what is left, and puts back a song that was cut off."""
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", b"{}"), timeout=5).close()
        srv.wait(150)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass


def option(name):
    """The number after an option such as --port, or 0."""
    a = sys.argv[1:]
    v = a[a.index(name) + 1] if name in a[:-1] else ""
    return int(v) if v.isdigit() else 0


def fail(text):
    ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)
    sys.exit(1)


def main():
    updated = "--updated" in sys.argv        # started by the installer after an update: its window is still open
    show = "--no-window" not in sys.argv and not updated
    for port in PORTS:
        d = ask(port) if not free(port) else None
        for _ in range(60):                      # it is just closing: wait, then start anew
            if not (d and d.get("closing") and Path(d["home"]) == HERE):
                break
            time.sleep(0.5)
            d = ask(port) if not free(port) else None
        if d and Path(d["home"]) == HERE:            # already running: only a window
            if show:
                open_window(f"http://127.0.0.1:{port}/")
            return
    port = option("--port") if updated and option("--port") in PORTS else None
    for _ in range(20):                          # the window that is still open looks for it on the same port
        if port is None or free(port):
            break
        time.sleep(0.5)
    if port is None or not free(port):
        port = next((p for p in PORTS if free(p)), None)
    if port is None:
        fail("RhythmSync could not find a free port. Restart Windows and try again.")
    data = cfg.data_dir()
    data.mkdir(parents=True, exist_ok=True)
    log = data / "rhythmsync.log"
    refresh_path()
    exe = Path(sys.executable)
    py = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
    os.environ["PATH"] = os.pathsep.join([str(py.parent), str(py.parent / "Scripts"), os.environ.get("PATH", "")])
    env = dict(os.environ, PYTHONNOUSERSITE="1", PYTHONIOENCODING="utf-8", RHYTHMSYNC_APP="1")
    with open(log, "w", encoding="utf-8") as f:
        srv = subprocess.Popen([str(py), "-u", str(HERE / "yarg_gui2.py"), "--no-browser", "--port", str(port)],
                               stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, cwd=str(HERE), env=env,
                               creationflags=NO_WINDOW)
    end_all = kill_with_me()
    end_all(srv)
    for _ in range(120):
        if srv.poll() is not None or ask(port):
            break
        time.sleep(0.5)
    if srv.poll() is not None or not ask(port):
        fail(f"RhythmSync could not start. The reason is in:\n{log}")
    win = open_window(f"http://127.0.0.1:{port}/") if show else None
    if updated:
        for _ in range(15):
            time.sleep(1)
            if (ask(port) or {}).get("requests"):
                break
        else:                                    # that window was closed meanwhile
            win = open_window(f"http://127.0.0.1:{port}/")
    idle, closed, seen = 0, 0, None
    while srv.poll() is None:
        time.sleep(1)
        d = ask(port, 10)
        if d is None:
            continue
        same, seen = d["requests"] == seen, d["requests"]
        own = window_open() or (win is not None and win.poll() is None)
        # closed: no page is left, and it said so or its window is gone. A page that only sleeps does neither, and one
        # that is loaded again is back at once.
        gone = d["seen"] and not d["pages"] and same and (d["bye"] or (not own and browser() is not None))
        closed = closed + 1 if gone else 0
        idle = idle + 1 if same and not own and not d["pages"] and not d["busy"] else 0
        if closed >= CLOSED_TICKS or idle >= IDLE_TICKS:
            stop(srv, port)
            break
    end_all.close()                              # ffmpeg, downloads and helpers that are still there end here
    try:
        srv.wait(10)
    except subprocess.TimeoutExpired:
        pass
    safe.recover()
    if cfg.get("working"):
        safe.sweep(cfg.get("working"))


if __name__ == "__main__":
    main()
