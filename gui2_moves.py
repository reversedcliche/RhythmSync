"""RhythmSync GUI 2 - files inside the Working folder: Finish, cleanup and the Recycle Bin."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from con_support import read_marker

# files that are backups / leftovers inside a song folder
BACKUP_RE = re.compile(r"^(video\.original\d*\.(webm|mov|mkv|avi|m4v|mp4)|video\.(orig|originaltiming|rejected|parked|withcover)\d*\.mp4|song\.ini\.bak|song\.ini\.before-restore|song\.ini\.before-tune)$", re.I)
TEMP_RE = re.compile(r"^video\.(repaired|retimed|trimmed|regular_try)\d*\.mp4$|^song\.ini\.tuning$", re.I)


def is_song(p):
    return p.is_dir() and (p / "song.ini").is_file()


def folder_size(p):
    total = 0
    for dp, dn, fn in os.walk(p):
        for f in fn:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def unique_dir(parent, name):
    d = Path(parent) / name
    i = 2
    while d.exists():
        d = Path(parent) / f"{name} ({i})"
        i += 1
    return d


# ------------------------------------------------------------------ Recycle Bin

def _unhide(paths):
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetFileAttributesW.restype = ctypes.c_uint32
        for p in paths:
            a = k.GetFileAttributesW(str(p))
            if a != 0xFFFFFFFF and a & 0x02:
                k.SetFileAttributesW(str(p), a & ~0x02)
    except Exception:
        pass


def recycle(paths):
    """Send files/folders to the Windows Recycle Bin (never a permanent delete).
    Returns (recycled list, errors list)."""
    paths = [str(p) for p in paths if Path(p).exists()]
    if not paths:
        return [], []
    _unhide(paths)        # the Recycle Bin call fails on a hidden folder (CON work folders are hidden)
    fd, lst = tempfile.mkstemp(suffix=".json", prefix="gui2_recycle_")
    os.close(fd)
    Path(lst).write_text(json.dumps(paths), encoding="utf-8")
    ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; "
          f"$l = Get-Content -Raw -Encoding UTF8 '{lst}' | ConvertFrom-Json; "
          "foreach ($p in $l) { try { "
          "if (Test-Path -LiteralPath $p -PathType Container) { "
          "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p, 'OnlyErrorDialogs', 'SendToRecycleBin') } "
          "else { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p, 'OnlyErrorDialogs', 'SendToRecycleBin') } "
          "Write-Output ('OK ' + $p) } catch { Write-Output ('ERR ' + $p + ' :: ' + $_.Exception.Message) } }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        out = r.stdout.splitlines()
    finally:
        try:
            os.unlink(lst)
        except OSError:
            pass
    ok = [l[3:] for l in out if l.startswith("OK ")]
    err = [l[4:] for l in out if l.startswith("ERR ")]
    missing = [p for p in paths if p not in ok and not any(e.startswith(p) for e in err)]
    return ok, err + [m + " :: no answer from PowerShell" for m in missing if Path(m).exists()]


# ------------------------------------------------------------------ cleanup scan

def cleanup_items(working, state, done):
    """Everything that can be cleaned, grouped by kind. Pre-ticked = safe.
    The newest backup of a song that is not finished is kept (never listed)."""
    working = Path(working)
    items = []
    now = time.time()

    def add(kind, path, song, safe, note=""):
        p = Path(path)
        try:
            st = p.stat()
        except OSError:
            return
        size = folder_size(p) if p.is_dir() else st.st_size
        items.append({"kind": kind, "path": str(p), "song": song, "size": size,
                      "age_days": round((now - st.st_mtime) / 86400, 1), "safe": safe, "note": note})

    for f in sorted(working.iterdir()) if working.is_dir() else []:
        if not is_song(f):
            continue
        s = (state.get("songs") or {}).get(f.name, {})
        con = read_marker(f)
        if con and not (working / con["con_name"]).is_file():
            add("Work folders of CONs you moved away", f, f.name, f.name in done,
                "" if f.name in done else "this song was not finished")
            continue
        if f.name in done:
            for c in leftovers(f):
                add("Leftovers of finished songs", c, f.name, c.name in PREVIEW_DIRS or bool(TEMP_RE.match(c.name)))
            continue
        for d, kind in (("sync_preview", "Preview clips"), ("audacity_preview", "Audacity clips")):
            if (f / d).is_dir():
                add(kind, f / d, f.name, True)
        undone = set(s.get("undo_leftovers") or [])
        vids = []
        for c in f.iterdir():
            if not c.is_file():
                continue
            n = c.name
            if TEMP_RE.match(n):
                add("Temporary videos", c, f.name, True)
            elif n in undone:
                add("Undone versions (kept by Undo)", c, f.name, True)
            elif re.match(r"^video\.rejected\d*\.mp4$", n, re.I):
                add("Rejected videos", c, f.name, True)
            elif n.lower() == "song.ini.before-restore":
                add("song.ini before an undo", c, f.name, True)
            elif re.match(r"^video\.(orig|originaltiming)\d*\.mp4$", n, re.I):
                vids.append(c)
        # keep the newest backup video of every unfinished song; older ones are listed
        vids.sort(key=lambda c: c.stat().st_mtime, reverse=True)
        for c in vids[1:]:
            add("Older backup videos", c, f.name, False, "the newest backup is kept until the song is finished")
    return items


# ------------------------------------------------------------------ Finish

PREVIEW_DIRS = ("sync_preview", "audacity_preview")


def size_of(p):
    return folder_size(p) if p.is_dir() else p.stat().st_size


def leftovers(folder):
    """What Clean up removes from a finished song: backups, set-aside and temporary videos, and previews."""
    return sorted(c for c in Path(folder).iterdir() if (c.is_dir() and c.name in PREVIEW_DIRS)
                  or (c.is_file() and (BACKUP_RE.match(c.name) or TEMP_RE.match(c.name))))


def stage_song(src, dst):
    """The song as Finish needs it, in a temporary folder: big files are hard links where the drive allows it (nothing
    writes into them), small ones that change are copies."""
    dst.mkdir()
    for c in src.iterdir():
        if not c.is_file() or BACKUP_RE.match(c.name) or TEMP_RE.match(c.name) or c.name == "audio_stripped.txt":
            continue
        if c.suffix.lower() not in (".ini", ".json", ".txt"):
            try:
                os.link(c, dst / c.name)
                continue
            except OSError:
                pass
        shutil.copy2(c, dst / c.name)


def put_back(stage, folder):
    """Puts the finished video, song.ini and measurements into the song's folder. The old video and song.ini become the
    newest backup there, the pair that Undo brings back. Returns the backup's name; an error puts everything back."""
    n = 0
    while (folder / f"video.orig{n or ''}.mp4").exists():
        n += 1
    keep = folder / f"video.orig{n or ''}.mp4"
    names = ("song.ini", ".yarg_sync.json", "audio_stripped.txt")
    was = {x: (folder / x).read_bytes() if (folder / x).is_file() else None for x in names + ("song.ini.bak",)}
    os.rename(folder / "video.mp4", keep)
    try:
        (folder / "song.ini.bak").write_bytes(was["song.ini"])
        for x in names:
            if (stage / x).is_file():
                shutil.copy2(stage / x, folder / x)
        shutil.move(str(stage / "video.mp4"), str(folder / "video.mp4"))
    except OSError:
        (folder / "video.mp4").unlink(missing_ok=True)
        os.rename(keep, folder / "video.mp4")
        for x, data in was.items():
            if data is None:
                (folder / x).unlink(missing_ok=True)
            else:
                (folder / x).write_bytes(data)
        raise
    return keep.name
