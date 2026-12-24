"""RhythmSync GUI 2.20.0 (2.21.0: a script that changed on disk is loaded again): the separation venv kept running
between jobs.

Runs in the separation venv (made by setup_separation.bat). The GUI's helpers (Separate the vocals, Propose from vocals /
drums, background lyrics) send it one job per connection instead of starting a new Python each time, so torch, the
graphics card set-up and the Demucs model are loaded once (about 7 s saved per job). Output is streamed back line by
line; the last line is "\\x00RC <exit code>".

  127.0.0.1:8791, one job at a time. {"cmd": "run", "script": "vocal_propose" | "anchor_extras", "argv": [...]}
  {"cmd": "ping"} -> "\\x00RC 0"; {"cmd": "quit"} ends it. It also quits after IDLE_S without work (frees the graphics
  memory). Nothing here is reachable from outside this PC (localhost only).
"""
import functools
import json
import os
import socket
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PORT = 8791
IDLE_S = 600

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("MIOPEN_LOG_LEVEL", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("HF_HUB_VERBOSITY", "error")


class Out:
    """A file-like object that sends text to the connection (errors ignored: the job carries on even if the
    helper that asked for it went away)."""

    def __init__(self, conn):
        self.conn = conn
        self.buf = ""

    def write(self, s):
        self.buf += s
        while "\n" in self.buf or "\r" in self.buf:
            i = min(k for k in (self.buf.find("\n"), self.buf.find("\r")) if k >= 0)
            line, self.buf = self.buf[:i], self.buf[i + 1:]
            self._send(line + "\n")
        return len(s)

    def _send(self, s):
        try:
            self.conn.sendall(s.encode("utf-8", "replace"))
        except OSError:
            pass

    def flush(self):
        pass

    def close_out(self, rc):
        if self.buf:
            self._send(self.buf + "\n")
            self.buf = ""
        self._send(f"\x00RC {rc}\n")

    def isatty(self):
        return False


_MODS = {}


def _module(name):
    if name not in ("vocal_propose", "anchor_extras"):
        raise ValueError("unknown script")
    try:
        mt = (HERE / f"{name}.py").stat().st_mtime
    except OSError:
        mt = None
    if name in _MODS and _MODS[name][1] != mt:       # 2.21.0: updated since it was loaded: load the new one
        import importlib
        _MODS[name] = (importlib.reload(_MODS[name][0]), mt)
    if name not in _MODS:
        _MODS[name] = (__import__(name), mt)
        if name == "vocal_propose":
            try:                       # keep the Demucs model in memory between separations
                import demucs.api
                import demucs.pretrained
                demucs.api.get_model = functools.lru_cache(maxsize=2)(demucs.pretrained.get_model)
            except Exception:
                pass
    return _MODS[name][0]


def run_job(cmd, out):
    name = cmd.get("script")
    argv = [str(a) for a in cmd.get("argv") or []]
    m = _module(name)
    old = sys.argv, sys.stdout, sys.stderr
    sys.argv = [str(HERE / f"{name}.py")] + argv
    sys.stdout = sys.stderr = out
    rc = 0
    try:
        if name == "vocal_propose":
            rc = m.main() or 0
        else:
            rc = m.cli(argv) or 0
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:
        traceback.print_exc()
        rc = 1
    finally:
        sys.argv, sys.stdout, sys.stderr = old
        if name == "anchor_extras":
            try:                       # Whisper is not kept here (the editor's lyrics worker keeps its own)
                m._MODEL = None
            except Exception:
                pass
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
    return rc


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        srv.bind(("127.0.0.1", PORT))
    except OSError:
        return 0                       # one is running already
    srv.listen(4)
    srv.settimeout(5)
    try:
        import torch                   # the slow part, done once
        if torch.cuda.is_available():
            torch.zeros(1).cuda()
    except Exception:
        pass
    print(f"gpu worker ready on {PORT}", flush=True)
    last = time.time()
    while True:
        try:
            conn, _a = srv.accept()
        except socket.timeout:
            if time.time() - last > IDLE_S:
                return 0
            continue
        except OSError:
            return 0
        with conn:
            conn.settimeout(None)
            try:
                f = conn.makefile("r", encoding="utf-8")
                cmd = json.loads(f.readline() or "{}")
            except (OSError, ValueError):
                continue
            out = Out(conn)
            if cmd.get("cmd") == "quit":
                out.close_out(0)
                return 0
            if cmd.get("cmd") == "run":
                t0 = time.time()
                rc = run_job(cmd, out)
                print(f"{cmd.get('script')} {' '.join(map(str, cmd.get('argv') or []))[:120]} -> {rc} "
                      f"in {time.time() - t0:.1f} s", flush=True)
                out.close_out(rc)
            else:
                out.close_out(0)
        last = time.time()


if __name__ == "__main__":
    sys.exit(main())
