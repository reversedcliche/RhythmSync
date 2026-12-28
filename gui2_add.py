"""RhythmSync GUI: adding songs. The Browse windows, copying songs into the Working folder (chosen with Browse or
dropped on the page), and noticing songs that were put there in Explorer. Standard library only."""
import ctypes
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import con_support as cs
import gui2_moves as mv

STAGE = ".rhythmsync-adding-"        # songs being copied wait here, so the list never shows half a song
MANY = 25                            # more songs than this in one go: ask first
_DLG = threading.Lock()


# ---------------------------------------------------------------- the Windows "choose a folder / file" window
class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        super().__init__()
        ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(self))


def pick(kind, title, start=""):
    """Opens the Windows window for choosing: kind = folder | folders | file | files. Returns the chosen paths,
    [] when it was closed without a choice."""
    if os.name != "nt":
        raise ValueError("Browse only works in Windows: type the path instead")
    if not _DLG.acquire(blocking=False):
        raise ValueError("A Browse window is already open: look behind this window")
    try:
        out = {}

        def run():
            try:
                out["paths"] = _dialog(kind, title, start)
            except OSError as e:
                out["error"] = f"The Browse window could not open ({e}): type the path instead"
        t = threading.Thread(target=run, daemon=True)        # a thread of its own: COM needs a clean one
        t.start()
        t.join()
        if "error" in out:
            raise ValueError(out["error"])
        return out["paths"]
    finally:
        _DLG.release()


def _dialog(kind, title, start):
    ole, shell, user = ctypes.oledll.ole32, ctypes.oledll.shell32, ctypes.windll.user32
    P = ctypes.c_void_p
    ole.CoInitializeEx.argtypes = [P, ctypes.c_uint32]
    ole.CoInitializeEx(None, 2)                              # apartment threaded

    def call(obj, index, types=(), *args):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(P))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, P, *types)(table[index])(obj, *args)

    def need(hr):
        if hr < 0:
            raise OSError(f"0x{hr & 0xffffffff:08x}")

    def path_of(item):
        s = P()
        need(call(item, 5, (ctypes.c_uint32, P), 0x80058000, ctypes.byref(s)))      # GetDisplayName(file system path)
        try:
            return ctypes.wstring_at(s)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(s)
            call(item, 2)

    dlg = P()
    try:
        ole.CoCreateInstance(ctypes.byref(_GUID("{DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7}")), None, 1,
                             ctypes.byref(_GUID("{D57C7288-D4AD-4768-BE02-9D969532D960}")), ctypes.byref(dlg))
        opts = ctypes.c_uint32()
        need(call(dlg, 10, (P,), ctypes.byref(opts)))                               # GetOptions
        o = opts.value | 0x40 | 0x800 | 0x2000000                 # real paths, must exist, not in "recent files"
        o |= 0x20 if kind.startswith("folder") else 0x1000
        o |= 0x200 if kind.endswith("s") else 0
        need(call(dlg, 9, (ctypes.c_uint32,), o))                                   # SetOptions
        need(call(dlg, 17, (ctypes.c_wchar_p,), title))                             # SetTitle
        while start and not Path(start).is_dir() and Path(start).parent != Path(start):
            start = str(Path(start).parent)
        if start and Path(start).is_dir():
            item = P()
            try:
                shell.SHCreateItemFromParsingName(ctypes.c_wchar_p(start), None,
                                                  ctypes.byref(_GUID("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")),
                                                  ctypes.byref(item))
                call(dlg, 12, (P,), item)                                           # SetFolder
                call(item, 2)
            except OSError:
                pass
        user.GetForegroundWindow.restype = P
        hr = call(dlg, 3, (P,), user.GetForegroundWindow())                         # Show, over the page's window
        if hr & 0xffffffff == 0x800704C7:                                           # closed with Cancel
            return []
        need(hr)
        items, n = P(), ctypes.c_uint32()
        need(call(dlg, 27, (P,), ctypes.byref(items)))                              # GetResults
        need(call(items, 7, (P,), ctypes.byref(n)))                                 # GetCount
        out = []
        for i in range(n.value):
            it = P()
            need(call(items, 8, (ctypes.c_uint32, P), i, ctypes.byref(it)))         # GetItemAt
            out.append(path_of(it))
        call(items, 2)
        return out
    finally:
        if dlg:
            call(dlg, 2)
        ctypes.windll.ole32.CoUninitialize()


# ---------------------------------------------------------------- finding songs in what was chosen
def is_con(p):
    try:
        return p.is_file() and cs.is_con(p)
    except OSError:
        return False


def find_songs(paths, skip=None):
    """The song folders and Rock Band CONs in the given files and folders, also inside a folder of songs."""
    out, seen = [], set()

    def add(p):
        k = os.path.normcase(str(p))
        if k not in seen:
            seen.add(k)
            out.append(p)
    for top in map(Path, paths):
        if top.is_file():
            if is_con(top):
                add(top)
            elif top.name.lower() == "song.ini":            # the file inside the folder was chosen
                add(top.parent)
            continue
        for d, subs, files in os.walk(top):
            here = Path(d)
            if skip and here == skip:
                subs[:] = []
                continue
            if mv.is_song(here):
                add(here)
                subs[:] = []
                continue
            subs[:] = [s for s in subs if not s.startswith(STAGE)]
            for f in files:
                if is_con(here / f):
                    add(here / f)
    return out


def size_of(p):
    return p.stat().st_size if p.is_file() else mv.folder_size(p)


def safe_rel(text):
    """A dropped file's path inside its song folder, checked: it can never point outside."""
    parts = str(text or "").replace("\\", "/").split("/")
    if not parts or len(parts) > 12 or any(p in ("", ".", "..") or re.search(r'[<>:"|?*\x00-\x1f]', p) or p != p.rstrip(" .")
                                           for p in parts):
        raise ValueError(f"this file name can't be used: {text}")
    return parts


class Adder:
    """Copies songs into the Working folder, one request at a time, and tells the page how far it is."""

    def __init__(self, working, on_added=None):
        self.working = Path(working)
        self.lock = threading.Lock()
        self.on_added = on_added
        self.now = None                 # {"id", "n", "of", "name", "bytes", "total"} while copying
        self.last = None                # {"id", "added", "there", "error"}
        self.stages = {}
        self.stop = False
        for p in self.working.glob(STAGE + "*"):            # left by a copy that was cut off
            shutil.rmtree(p, ignore_errors=True)

    def status(self):
        return {"now": self.now, "last": self.last}

    def _begin(self, info):
        with self.lock:
            if self.now or self.stages:
                raise ValueError("Songs are still being added: wait for them first")
            self.now, self.stop = info, False

    # ---- chosen with Browse: copied from where they are
    def add(self, paths, sure=False):
        songs = [p for p in find_songs(paths, self.working)
                 if self.working.resolve() not in p.resolve().parents]
        if not songs:
            inside = any(Path(p).resolve() == self.working.resolve() or self.working.resolve() in Path(p).resolve().parents
                         for p in paths)
            raise ValueError("Those songs are already in the Working folder" if inside else NOTHING)
        there = [p.name for p in songs if (self.working / p.name).exists()]
        new = [p for p in songs if p.name not in there]
        total = sum(size_of(p) for p in new)
        if len(new) > MANY and not sure:
            return {"ask": {"n": len(new), "bytes": total}}
        if total > shutil.disk_usage(self.working).free - (1 << 30):
            raise ValueError(f"There isn't enough room on the Working folder's drive for {total / 1024 ** 3:.1f} GB")
        aid = uuid.uuid4().hex[:8]
        if not new:
            self.last = {"id": aid, "added": [], "there": there, "error": None}
            return {"id": aid}
        self._begin({"id": aid, "n": 0, "of": len(new), "name": "", "bytes": 0, "total": total})
        threading.Thread(target=self._copy, args=(aid, new, there), daemon=True).start()
        return {"id": aid}

    def _copy(self, aid, songs, there):
        stage, added, err = self.working / (STAGE + aid), [], None
        try:
            for i, p in enumerate(songs):
                self.now.update(n=i + 1, name=p.name)
                to = stage / p.name
                if p.is_file():
                    stage.mkdir(parents=True, exist_ok=True)
                    self._file(p, to)
                else:
                    for d, _subs, files in os.walk(p):
                        rel = Path(d).relative_to(p)
                        (to / rel).mkdir(parents=True, exist_ok=True)
                        for f in files:
                            self._file(Path(d) / f, to / rel / f)
                if self._place(to):
                    added.append(p.name)
                else:
                    there.append(p.name)
        except InterruptedError:
            err = "stopped"
        except OSError as e:
            err = f"{self.now['name']} could not be copied: {e.strerror or e}"
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            self.last = {"id": aid, "added": added, "there": there, "error": err}
            self.now = None
            if added and self.on_added:
                self.on_added()

    def _file(self, src, to):
        """The contents and date only: a read-only mark would stop RhythmSync from changing the copy later."""
        with open(src, "rb") as a, open(to, "wb") as b:
            while True:
                if self.stop:
                    raise InterruptedError
                x = a.read(4 << 20)
                if not x:
                    break
                b.write(x)
                self.now["bytes"] += len(x)
        st = src.stat()
        os.utime(to, ns=(st.st_atime_ns, st.st_mtime_ns))

    def _place(self, p):
        """From the waiting place into the Working folder; False when that name is there already (never replaced)."""
        to = self.working / p.name
        if to.exists():
            return False
        for k in range(6):
            try:
                os.rename(p, to)
                return True
            except PermissionError:                          # a virus scanner looks at new files for a moment
                if k == 5:
                    raise
                time.sleep(0.5)

    # ---- dropped on the page: the browser sends the files one by one
    def drop_begin(self, names, total):
        names = [safe_rel(n)[0] for n in names]
        there = [n for n in names if (self.working / n).exists()]
        new = [n for n in names if n not in there]
        aid = uuid.uuid4().hex[:8]
        if new:
            if total > shutil.disk_usage(self.working).free - (1 << 30):
                raise ValueError(f"There isn't enough room on the Working folder's drive for {total / 1024 ** 3:.1f} GB")
            self._begin({"id": aid, "n": 0, "of": len(new), "name": "", "bytes": 0, "total": total})
            stage = self.working / (STAGE + aid)
            stage.mkdir(parents=True)
            self.stages[aid] = {"dir": stage, "there": there, "at": time.time(), "names": set(new)}
        return {"id": aid, "new": new, "there": there}

    def drop_file(self, aid, rel, stream, length, mtime=None):
        st = self.stages.get(aid)
        try:
            if not st:
                raise ValueError("this drop was cut off: drop the songs again")
            parts = safe_rel(rel)
            if parts[0] not in st["names"]:
                raise ValueError(f"not part of this drop: {rel}")
            to = st["dir"].joinpath(*parts)
            to.parent.mkdir(parents=True, exist_ok=True)
            now = self.now
            if now and now["name"] != parts[0]:
                now.update(n=min(now["n"] + 1, now["of"]), name=parts[0])
            with open(to, "wb") as f:
                while length > 0:
                    x = stream.read(min(4 << 20, length))
                    if not x:
                        raise ValueError("the drop was cut off")
                    length -= len(x)
                    f.write(x)
                    st["at"] = time.time()
                    if now:
                        now["bytes"] += len(x)
            if mtime:
                os.utime(to, (mtime, mtime))
        finally:
            while length > 0:                                # read the rest, so the page gets the answer
                x = stream.read(min(4 << 20, length))
                if not x:
                    break
                length -= len(x)

    def drop_end(self, aid, cancel=False):
        st = self.stages.pop(aid, None)
        if not st:
            raise ValueError("this drop was cut off: drop the songs again")
        added, there, err = [], st["there"], None
        try:
            if cancel:
                err = "stopped"
            else:
                for p in find_songs([st["dir"]]):
                    (added if self._place(p) else there).append(p.name)
        except OSError as e:
            err = f"The songs could not be added: {e.strerror or e}"
        finally:
            shutil.rmtree(st["dir"], ignore_errors=True)
            self.last = {"id": aid, "added": added, "there": there, "error": err}
            self.now = None
            if added and self.on_added:
                self.on_added()
        return self.last

    def tidy(self):
        """A drop whose page was closed halfway."""
        for aid, st in list(self.stages.items()):
            if time.time() - st["at"] > 60:
                try:
                    self.drop_end(aid, cancel=True)
                except ValueError:
                    pass


NOTHING = ("No songs found there. Choose folders that have a song.ini in them, or Rock Band CONs. "
           "Zipped songs have to be unzipped first, and .sng files can't be used")


# ---------------------------------------------------------------- noticing songs put in the folder by hand
class Watch:
    """Looks at the Working folder every few seconds. When a song came or went, and is not still being copied,
    self.version goes up (the page then shows it) and on_new(names) is called for the new ones."""
    TICK = 3.0

    def __init__(self, working, known, on_change):
        self.working, self.on_change = Path(working), on_change
        self.version = 0
        self.known = set(known) if known is not None else None
        self.shown = self.last = None
        self.sizes, self.each = {}, None
        self.kick = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _look(self):
        songs, files = set(), {}
        with os.scandir(self.working) as it:
            for e in it:
                if e.name.startswith((".", cs.READING)):
                    continue
                if e.is_dir():
                    if os.path.isfile(os.path.join(e.path, "song.ini")):
                        songs.add(e.name)
                elif not os.path.splitext(e.name)[1] or is_con(Path(e.path)):
                    st = e.stat()
                    files[e.name] = (st.st_size, st.st_mtime_ns)
        return songs, files

    def step(self):
        try:
            songs, files = self._look()
        except OSError:                                      # a drive that is away for a moment
            return
        now = (frozenset(songs), tuple(sorted(files.items())))
        if self.shown is None:                               # the start: what is there is what the page shows
            self.shown = now
            fresh = songs - self.known if self.known is not None else set()
            self.known = songs
            self.on_change(sorted(fresh), sorted(songs))
            return
        if now == self.shown:
            self.last = None
            return
        new = songs - self.shown[0]
        sizes = {n: self._files(n) for n in new}
        settled = now == self.last and sizes == self.sizes
        self.last, self.sizes = now, sizes
        if not settled:                                      # still being copied: look again
            return
        self.shown, self.last, self.known = now, None, songs
        self.version += 1
        self.on_change(sorted(new), sorted(songs))

    def _files(self, name):
        out = []
        for d, _s, fs in os.walk(self.working / name):
            for f in fs:
                try:
                    st = os.stat(os.path.join(d, f))
                    out.append((f, st.st_size, st.st_mtime_ns))
                except OSError:
                    out.append((f, -1, 0))
        return sorted(out)

    def _run(self):
        while True:
            try:
                self.step()
                if self.each:
                    self.each()
            except BaseException as e:                       # never let the thread die
                print(f"looking for new songs: {e!r}", flush=True)
            self.kick.wait(self.TICK)
            if self.kick.is_set():
                self.kick.clear()
                time.sleep(0.2)
