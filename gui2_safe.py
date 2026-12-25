"""Puts a song's folder back when a step that changes it is cut off: by Stop, by closing the window, by Task Manager or a
power cut. Before such a step the folder is noted down (names, sizes and dates; small text files with their contents) in
the settings folder. The tools never write into a video that is in use, they rename it, so the old one can be found again
by its size and date and gets its name back. Standard library only: rhythmsync_app.py uses it too."""
import base64
import ctypes
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import yarg_config as cfg

DIR = "unfinished"
SMALL = (".ini", ".json", ".txt", ".bak", ".before-restore", ".before-tune")
# what the steps write into a song's folder; any other new file is somebody else's and stays
OURS = re.compile(r"^(video\..+|pad_(frame|black|start|end)_\d+\.png|concat_\d+\.txt|\.yarg_sync\.json|"
                  r"song\.ini\.(bak|before-restore|before-tune)|\.yarg_anchored\.json|audio_stripped\.txt|video_source\.txt)$", re.I)
HALF = re.compile(r"^video\.(repaired|retimed|trimmed|regular_try|download|stripped|converting)\b.*$|^song\.ini\.tuning$", re.I)
_open, _lock = {}, threading.Lock()


def _started(pid):
    """When this process started, or None when it is not running."""
    if os.name != "nt":
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except OSError:
            return None
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return None
    t, code = [ctypes.c_uint64() for _ in range(4)], ctypes.c_uint32()
    ok = k.GetProcessTimes(ctypes.c_void_p(h), *[ctypes.byref(x) for x in t])
    k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return str(t[0].value) if ok and code.value == 259 else None


def _look(folder):
    out = {}
    for p in Path(folder).iterdir():
        if p.is_file():
            s = p.stat()
            out[p.name] = [s.st_size, s.st_mtime_ns]
    return out


def _note(folder):
    return cfg.data_dir() / DIR / (hashlib.sha1(str(Path(folder).resolve()).lower().encode()).hexdigest()[:20] + ".json")


def begin(folder):
    """Call before a step that changes the song. None when an outer step already watches this folder."""
    folder = Path(folder)
    key = str(folder.resolve()).lower()
    with _lock:
        if key in _open:
            return None
        _open[key] = True
    try:
        note = _note(folder)
        if note.is_file() and not _restore(note):
            raise RuntimeError("an earlier step was cut off and the song can't be put back yet, because another program "
                               "has its files open: close that program and try again")
        files = _look(folder)
        text = {n: base64.b64encode((folder / n).read_bytes()).decode() for n, (size, _t) in files.items()
                if n.lower().endswith(SMALL) and size < 2_000_000}
        note.parent.mkdir(parents=True, exist_ok=True)
        tmp = note.with_suffix(".tmp")
        tmp.write_text(json.dumps({"folder": str(folder), "pid": os.getpid(), "started": _started(os.getpid()),
                                   "files": files, "text": text}), encoding="utf-8")
        os.replace(tmp, note)
    except BaseException:
        with _lock:
            _open.pop(key, None)
        raise
    return folder


def end(folder):
    """The step is complete: what it did stays."""
    if folder is not None:
        _note(folder).unlink(missing_ok=True)
        with _lock:
            _open.pop(str(folder.resolve()).lower(), None)


def rollback(folder):
    """The step was cut off: the song becomes what it was. False when a file is still in use (tried again later)."""
    if folder is None:
        return True
    try:
        for k in range(12):
            if _restore(_note(folder)):
                return True
            time.sleep(0.5)                       # a program that was just ended lets go of its files a moment later
        return False
    finally:
        with _lock:
            _open.pop(str(folder.resolve()).lower(), None)


def settle(folder, cut_off):
    """After a job: nothing may stay noted down."""
    folder = Path(folder)
    with _lock:
        mine = str(folder.resolve()).lower() in _open
    if mine:
        rollback(folder) if cut_off else end(folder)


def _restore(note, remove=None):
    if not note.is_file():
        return True
    try:
        d = json.loads(note.read_text(encoding="utf-8"))
        folder, was, text = Path(d["folder"]), d["files"], d["text"]
    except (OSError, ValueError, KeyError):
        note.unlink(missing_ok=True)
        return True
    remove = remove or (lambda p: p.unlink())
    try:
        if folder.is_dir():
            now = _look(folder)
            known = [tuple(x) for x in was.values()]
            back = {}                                                  # where the old files are now -> their own names
            for n, sig in was.items():
                if n in text or now.get(n) == sig:
                    continue
                src = next((c for c, s in now.items() if s == sig and was.get(c) != s and c not in back), None)
                if src:
                    back[src] = n
            for n, sig in now.items():                                 # what the cut-off step left
                if n in text or n in back or tuple(sig) in known or was.get(n) == sig:
                    continue
                if n in back.values() or (n not in was and OURS.match(n)) or HALF.match(n):
                    remove(folder / n)
            for src, n in back.items():
                if (folder / n).exists():                              # another old file is there: it moves too
                    os.replace(folder / n, folder / (n + ".putback"))
                    if n in back:
                        back = {(k + ".putback" if k == n else k): v for k, v in back.items()}
            for src, n in back.items():
                os.replace(folder / src, folder / n)
            for n, b in text.items():
                data = base64.b64decode(b)
                if not (folder / n).is_file() or (folder / n).read_bytes() != data:
                    (folder / n).write_bytes(data)
                    os.utime(folder / n, ns=(was[n][1], was[n][1]))
        note.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def recover(remove=None):
    """At the start, and after everything was ended: puts back the songs whose step was cut off. A note of a program that
    is still running is left alone. Returns the folders."""
    out = []
    for note in sorted((cfg.data_dir() / DIR).glob("*.json")):
        try:
            d = json.loads(note.read_text(encoding="utf-8"))
            if d.get("started") and _started(d["pid"]) == d["started"]:
                continue
        except (OSError, ValueError, KeyError):
            d = {}
        if _restore(note, remove) and d.get("folder"):
            out.append(d["folder"])
    return out


def sweep(working):
    """Half-written previews, and previews that were set aside while another one was made, in every song's folder.
    A file another program still writes can't be removed, and is left alone."""
    for sp in Path(working).glob("*/sync_preview"):
        for p in list(sp.glob("preview*.tmp*.mp4")):
            try:
                p.unlink()
            except OSError:
                pass
        for end_ in (".bgkeep", ".keep"):
            for p in list(sp.glob("*" + end_)):
                try:
                    os.replace(p, p.with_name(p.name[:-len(end_)]))
                except OSError:
                    pass
