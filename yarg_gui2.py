#!/usr/bin/env python3
r"""RhythmSync GUI: the browser page for yarg_sync.py.

It works on the songs in one folder, the Working folder, which is chosen on the
setup page at the first start. Everything happens inside that folder. Finish
(trim, remove the video's sound, clean up) is the last step for a song.

    python yarg_gui2.py                 (opens http://127.0.0.1:8766)
    python yarg_gui2.py --no-browser --working "D:\RhythmSync\Working"

Every action is a queued job (one at a time) that runs yarg_sync.py, or this
file's own helper mode (check = verify + delay curve). Listen-queue clips are
built by a second, background worker. The server binds to 127.0.0.1 only.

State lives in <working>\.yarg_gui_state.json, settings in yarg_config.py's
config.json. The page is static/.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gui2_moves as mv   # noqa: E402
import gui2_safe as safe
import gui2_rules as rules   # noqa: E402
import gui2_audio as au   # noqa: E402
import con_support as cs   # noqa: E402  (Rock Band CONs)
import gui2_score as sco   # noqa: E402  (star scores, Anchored stamp)
import gui2_separation   # noqa: E402
import gui2_setup   # noqa: E402
import gui2_add   # noqa: E402  (Browse, dropped songs, noticing new songs)
import gui2_update   # noqa: E402
import yarg_config as cfg   # noqa: E402

TOOL = HERE / "yarg_sync.py"
CON_PY = HERE / "con_support.py"
WRAP = Path(os.environ.get("YARG_GUI_PREVIEW_WRAP") or (HERE / "gui2_toolwrap.py"))    # 2.4.2 (env: tests only): previews run through this (stereo AAC, own tmp file)
ME = str(Path(__file__).resolve())
STATIC = HERE / "static"
def _tool_version():
    """The installed yarg_sync.py's __version__, read from the file (so the label never goes stale)."""
    try:
        m = re.search(r'^__version__\s*=\s*"([^"]+)"', (HERE / "yarg_sync.py").read_text(encoding="utf-8", errors="replace"), re.M)
        return m.group(1) if m else "?"
    except OSError:
        return "?"


try:
    from app_name import APP_NAME           # 2.24.0: the visible name, in one place
except ImportError:
    APP_NAME = "RhythmSync"
GUI_VERSION = "1.0.0-beta.1"
BUILD = f"{APP_NAME} GUI {GUI_VERSION} (tool {_tool_version()})"
STATE_NAME = ".yarg_gui_state.json"
RESULT_TAG = "RESULT_JSON: "
ORDER = {"Excellent": 4, "Good": 3, "Fair": 2, "Poor": 1}

TOOL_COMMANDS = {"repair", "fix", "trim", "restore", "preview", "audacity", "video-search", "apply"}
# commands that measure against the song audio: they get --song when the folder has no song.*/vocals.* (2.2.1)
AUDIO_COMMANDS = {"measure", "apply", "fix", "trim", "repair", "audacity", "preview"}
CHANGING = {"repair", "fix", "trim", "restore", "apply"}

# seconds for a 200 s song until real runs are learned (from the 2026-11-26/27 tests)
DEFAULT_SECS = {"verify": 30, "repair": 120, "fix": 60, "chords": 150, "preview": 20, "clip": 20,
                "apply": 15, "restore": 10, "search": 25, "download": 60, "trim": 60,
                "audacity": 10, "strip": 10, "finish": 45, "cleanup": 10, "fullsong": 90,
                "fp": 3, "cover": 15, "convert": 120, "hevc": 120,
                "anchorsuggest": 45, "anchorrepair": 150, "anchorprep": 20, "anchoruse": 20,
                "vocalpropose": 40, "anchorextra": 30}


# ------------------------------------------------------------------ state

class State:
    def __init__(self, working):
        self.path = Path(working) / STATE_NAME
        self.lock = threading.RLock()
        self.data = {"songs": {}, "jobs": [], "settings": {}, "timings": {},
                     "summaries": []}
        if self.path.is_file():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        for k, v in (("settings", {}), ("timings", {}), ("summaries", [])):
            self.data.setdefault(k, v)

    def song(self, name):
        with self.lock:
            return self.data["songs"].setdefault(name, {})

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)


# ------------------------------------------------------------------ songs

def _ini_get(folder, key):
    try:
        for line in (folder / "song.ini").read_text(encoding="utf-8", errors="replace").splitlines():
            k, _, v = line.partition("=")
            if k.strip().lower() == key:
                return v.strip()
    except OSError:
        pass
    return None


# 3.2.0: fine-tune: one steady shift of the whole song, read off the check's own note-onset windows (the same
# windows the score is made of). Tested on copies shifted by a known 20 / 40 ms: the
# windows' median miss followed the shift to within 0.1-4 ms; the delay curve's "shifted" figure can sit ~16 ms off
# where the onset check is right, so the curve alone never changes a delay.
TUNE_MIN_MS = 10.0          # smaller shifts are left alone (and shown nowhere)
TUNE_MAX_MAD = 8.0          # the lined-up windows agree with each other within this (no wobble)
TUNE_MAX_DRIFT = 30.0       # and don't drift over the song
TUNE_MIN_COUNTED, TUNE_MIN_SHARE = 10, 0.85


def tune_shift(verify):
    """{'ms': the correction to add to song.ini, ...} when the check's windows show one steady shift worth
    correcting; else None."""
    v = verify or {}
    rows = v.get("windows_detail") or []
    landed = [float(r[1]) for r in rows if len(r) > 3 and r[3]]
    if len(rows) < TUNE_MIN_COUNTED or len(landed) < TUNE_MIN_SHARE * len(rows):
        return None
    landed.sort()
    med = landed[len(landed) // 2] if len(landed) % 2 else (landed[len(landed) // 2 - 1] + landed[len(landed) // 2]) / 2
    dev = sorted(abs(x - med) for x in landed)
    mad = dev[len(dev) // 2]
    if mad > TUNE_MAX_MAD or abs(float(v.get("drift_ms") or 0)) > TUNE_MAX_DRIFT or abs(med) < TUNE_MIN_MS:
        return None
    return {"ms": round(med, 1), "mad": round(mad, 1), "landed": len(landed), "counted": len(rows)}


def tool_wrote_delay(folder):
    """True when song.ini's delay is the tool's own last measured value (not one typed in by hand)."""
    ini = _float(_ini_get(folder, "video_start_time"))
    try:
        r = (json.loads((Path(folder) / ".yarg_sync.json").read_text(encoding="utf-8")).get("result") or {})
        return ini is not None and r.get("offset_ms") is not None and abs(float(r["offset_ms"]) - ini) < 0.05
    except (OSError, ValueError, TypeError):
        return False


def write_delay(folder, ms):
    """Write video_start_time (bytes kept as they are otherwise); the earlier song.ini -> song.ini.before-tune."""
    p = Path(folder) / "song.ini"
    raw = p.read_bytes()
    new, n = re.subn(rb"(?m)^(\s*video_start_time\s*=)[^\r\n]*", lambda m: m.group(1) + f" {ms:.2f}".encode(), raw)
    if n != 1:
        raise ValueError("song.ini has no single video_start_time line")
    shutil.copy2(str(p), str(p.with_name("song.ini.before-tune")))
    tmp = p.with_name("song.ini.tuning")
    tmp.write_bytes(new)
    tmp.replace(p)


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def video_sig(folder):
    v = folder / "video.mp4"
    try:
        s = v.stat()
        vs = [s.st_size, int(s.st_mtime)]
    except OSError:
        vs = None
    return {"video": vs, "ini": _ini_get(folder, "video_start_time")}


def backups(folder):
    out = []
    for p in sorted(folder.iterdir(), key=lambda p: p.name):
        n = p.name
        kind = None
        if re.fullmatch(r"video\.orig\d*\.mp4", n):
            kind = "video before trim/repair"
        elif re.fullmatch(r"video\.originaltiming\d*\.mp4", n):
            kind = "video before fix (retime)"
        elif re.fullmatch(r"video\.parked\d*\.mp4", n):
            kind = "video moved aside (No video)"
        elif re.fullmatch(r"video\.rejected\d*\.mp4", n):
            kind = "rejected video (kept until cleanup)"
        elif re.fullmatch(r"video\.original\d*\.mp4", n):
            kind = "the original video before Convert to AV1 / H.265"
        elif re.fullmatch(r"video\.original\d*\.(webm|mov|mkv|avi|m4v)", n):
            kind = "the original video before Convert to video.mp4"
        elif re.fullmatch(r"video\.withcover\d*\.mp4", n):
            kind = "video with its embedded cover image (before Remove cover image)"
        elif n == "song.ini.bak":
            kind = "song.ini before the last change"
        elif n == "song.ini.original":
            kind = "song.ini as first downloaded"
        if kind:
            st = p.stat()
            out.append({"name": n, "kind": kind, "mtime": int(st.st_mtime), "size": st.st_size})
    return out


_RES_CACHE = {}


def resolution(folder):
    v = folder / "video.mp4"
    if not v.is_file() or not shutil.which("ffprobe"):
        return None
    key = (str(v), v.stat().st_size, int(v.stat().st_mtime))
    if key not in _RES_CACHE:
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                  "stream=codec_name,width,height,r_frame_rate:stream_disposition=attached_pic:format=duration",
                                  "-of", "json", str(v)],
                                 capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            j = json.loads(out.stdout or "{}")
            vs = j.get("streams") or []
            # 2.8.1: an embedded cover image (attached picture) is not the video
            real = [x for x in vs if not (x.get("disposition") or {}).get("attached_pic")]
            cover = len(real) < len(vs)
            s = (real or [{}])[0]
            fr = s.get("r_frame_rate", "0/1").split("/")
            fps = float(fr[0]) / float(fr[1]) if len(fr) == 2 and float(fr[1]) else None
            _RES_CACHE[key] = {"w": s.get("width"), "h": s.get("height"), "fps": round(fps, 2) if fps else None,
                               "dur": _float((j.get("format") or {}).get("duration")), "cover": cover,
                               "codec": s.get("codec_name")}
        except Exception:
            _RES_CACHE[key] = None
    return _RES_CACHE[key]


def _source_url(folder):
    try:
        for line in (folder / "video_source.txt").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("url:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return None


def _clock(s):
    return f"{int(s or 0) // 60}:{int(s or 0) % 60:02d}"


FINISH_TMP = ".finishing"        # inside the Working folder, only while Finish runs


def con_video_there(folder, d):
    """The video Finish made for this CON song is still beside the CON, as it was made."""
    v = (d or {}).get("con_video") or {}
    try:
        s = (folder.parent / v["name"]).stat()
        return [s.st_size, int(s.st_mtime)] == v["sig"]
    except (KeyError, OSError):
        return False


def done_state(folder, st, stripped, sig):
    """When Finish was done on this very video and delay. A video without sound counts as finished too: it can't be
    checked or repaired again. A song from a CON is finished while its video is beside the CON, and after both were
    moved away together."""
    d = st.get("done")
    m = cs.read_marker(folder)
    if m:
        ok = d and d.get("sig") == sig and (con_video_there(folder, d) or not (folder.parent / m["con_name"]).is_file())
        return {"at": d.get("at")} if ok else None
    if d and d.get("sig") == sig:
        return {"at": d.get("at")}
    return {"at": None} if stripped and sig["video"] and sig["ini"] not in (None, "") else None


def all_songs(working):
    """Every song folder in the Working folder, also the work folders whose CON is gone."""
    try:
        return sorted(p.name for p in working.iterdir() if mv.is_song(p) and not p.name.startswith(cs.READING))
    except OSError:
        return []


def con_gone(working, name):
    """3.10.5: a song from a CON that is no longer in the Working folder. It is left out everywhere; its work folder
    stays (Cleanup lists it), so the song is back as it was when the CON is put back."""
    m = cs.read_marker(working / name)
    return bool(m) and not (working / m["con_name"]).is_file()


def list_songs(working):
    return [n for n in all_songs(working) if not con_gone(working, n)]


def _measured_ms(folder):
    """The tool's last measured offset (ms) from .yarg_sync.json, or None."""
    try:
        r = json.loads((Path(folder) / ".yarg_sync.json").read_text(encoding="utf-8")).get("result") or {}
        v = r.get("offset_ms")
        return round(float(v), 2) if v is not None else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


_LEN_CACHE = {}


def _media_len(path):
    """Duration in seconds (ffprobe), cached per file size + date; None if unknown."""
    try:
        st_ = Path(path).stat()
    except OSError:
        return None
    key = (str(path), st_.st_size, int(st_.st_mtime))
    if key not in _LEN_CACHE:
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True, timeout=20,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            _LEN_CACHE[key] = round(float(r.stdout.strip()), 2)
        except (OSError, ValueError, subprocess.SubprocessError):
            _LEN_CACHE[key] = None
    return _LEN_CACHE[key]


def _stream_end(path, sel, cf=0):
    """3.9.0: (pictures/packets, real end time) of one stream, from every packet in the file (one per picture):
    the latest start + duration, not the length the file's header claims. None if it can't tell."""
    try:
        o = subprocess.run(["ffprobe", "-v", "error", "-select_streams", sel, "-show_entries",
                            "packet=pts_time,duration_time", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=120, creationflags=cf).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    end, n, first = None, 0, None
    for ln in o.split():
        a = (ln.split(",") + ["", ""])[:2]
        try:
            t = float(a[0])
        except ValueError:
            continue
        try:
            d = float(a[1])
        except ValueError:
            d = 0.0
        n += 1
        first = t if first is None else min(first, t)
        end = t + d if end is None else max(end, t + d)
    return (n, end, first) if n else None


def clip_selfcheck(path):
    """2.17.0: a finished preview clip is checked before it is shown: the picture must run as long as
    the sound (a clip whose picture stopped early showed one frame frozen while the sound went on) at a constant
    frame rate. Returns {"ok", "why", "video_s", "audio_s", "fps", "tail_still_s"}; ok None = could not tell."""
    cf = 0x08000000 if os.name == "nt" else 0
    out = {"ok": None, "why": "", "video_s": None, "audio_s": None, "fps": None, "tail_still_s": None}
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,r_frame_rate,avg_frame_rate,nb_frames,duration:stream_disposition=attached_pic",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=30, creationflags=cf)
        ss = json.loads(r.stdout or "{}").get("streams") or []
    except (OSError, ValueError, subprocess.SubprocessError):
        return out
    rate = lambda x: (lambda a, b: float(a) / float(b) if float(b) else 0.0)(*(str(x or "0/1") + "/1").split("/")[:2])  # noqa: E731
    v = next((s for s in ss if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in ss if s.get("codec_type") == "audio"), None)
    if v is None:
        out.update(ok=False, why="the clip has no picture")
        return out
    fr, avg = rate(v.get("r_frame_rate")), rate(v.get("avg_frame_rate"))
    vd = _float(v.get("duration"))
    if vd is None and v.get("nb_frames") and avg:
        vd = int(v["nb_frames"]) / avg
    ad = _float((a or {}).get("duration"))
    # 3.9.0: the real picture and sound ends, from every picture in the file: a picture that stops early
    # (1.27.17 Before/After) still had a full-length header, so the check passed it
    pv = _stream_end(path, "V:0", cf)
    pa = _stream_end(path, "a:0", cf) if a is not None else None
    if pv:
        vd = pv[1]
        out["pictures"] = pv[0]
    if pa:
        ad = pa[1]
    out.update(video_s=vd, audio_s=ad, fps=round(avg or fr, 3))
    bad = []
    if vd is not None and ad is not None:
        if vd < ad - 0.5:
            bad.append(f"the picture stops {ad - vd:.1f} s before the sound ({vd:.1f} s of picture, {ad:.1f} s of sound)")
        elif vd > ad + 1.0:
            bad.append(f"the picture runs {vd - ad:.1f} s past the sound")
    if fr and avg and abs(fr - avg) / fr > 0.02:
        bad.append(f"the frame rate is not constant ({avg:.2f} fps on average against {fr:.2f})")
    # how long the picture holds still at the very end (an early-stopping picture held on its last frame)
    try:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-sseof", "-20", "-i", str(path), "-an", "-vf",
                            "scale=160:-2,tblend=all_mode=difference,signalstats,"
                            "metadata=mode=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=120, creationflags=cf)
        run, last_t = 0.0, None
        for ln in p.stdout.splitlines():
            m = re.search(r"pts_time:([\d.]+)", ln)
            if m:
                last_t = float(m.group(1))
                continue
            m = re.search(r"YAVG=([\d.]+)", ln)
            if m and last_t is not None:
                run = run + (1.0 / (avg or 25.0)) if float(m.group(1)) < 0.6 else 0.0
        out["tail_still_s"] = round(run, 1)
    except (OSError, subprocess.SubprocessError):
        pass
    out["ok"] = not bad
    out["why"] = "; ".join(bad)
    return out


def _song_len(folder, chk):
    """2.8.0: the song's length: the check's measurement, else song.ini song_length, else the longest stem."""
    v = rules.song_length(folder, chk)
    if v:
        return v
    try:
        m = re.search(r"(?im)^\s*song_length\s*=\s*(\d+)", (Path(folder) / "song.ini").read_text(encoding="utf-8", errors="replace"))
        if m and int(m.group(1)) > 10000:
            return int(m.group(1)) / 1000.0
    except OSError:
        pass
    best = 0.0
    try:
        for f in Path(folder).iterdir():
            if f.suffix.lower() in (".ogg", ".opus", ".mp3", ".wav", ".flac") and not f.stem.lower().startswith(("preview", "crowd")):
                best = max(best, _media_len(f) or 0.0)
    except OSError:
        pass
    return best or None


ALT_VIDEO_EXTS = (".webm", ".mov", ".mkv", ".avi", ".m4v")


def alt_video(folder):
    """2.8.3: video.webm / .mov / … when there is no video.mp4 (YARG plays them; the tool needs video.mp4)."""
    folder = Path(folder)
    if (folder / "video.mp4").is_file():
        return None
    for ext in ALT_VIDEO_EXTS:
        if (folder / ("video" + ext)).is_file():
            return folder / ("video" + ext)
    return None


def song_info(app, name, full=False):
    folder = app.working / name
    st = app.state.song(name)
    artist = _ini_get(folder, "artist") or ""
    title = _ini_get(folder, "name") or name
    has_video = (folder / "video.mp4").is_file()
    ss = au.strip_state(folder)
    sig = video_sig(folder)
    chk = st.get("check")
    stale = bool(chk) and chk.get("sig") != sig
    if chk and "beat" not in chk and (chk.get("verify_full") or {}).get("windows_detail"):
        # 2.11.1: checks made before this version: work out the beat-ambiguous misses once from the stored windows
        try:
            import yarg_sync as _y
            chk["beat"] = _y.beat_ambiguity(folder, [(r[0], r[1], r[3]) for r in chk["verify_full"]["windows_detail"]])
        except Exception:
            chk["beat"] = None
    mt = 0
    for f in ("video.mp4", "song.ini"):
        try:
            mt = max(mt, int((folder / f).stat().st_mtime))
        except OSError:
            pass
    sy = st.get("sync")
    cur = lambda d: bool(d) and d.get("sig") == sig       # noqa: E731
    info = {
        "name": name, "artist": artist, "title": title, "has_video": has_video,
        "delay_ms": _float(sig["ini"]), "last_change": mt, "ear": bool(st.get("ear")),
        "audio_stripped": ss["stripped"], "stale_marker": ss["stale_marker"], "stale": stale,
        "anchored": len(load_anchor_file(folder)) if (folder / ANCHOR_FILE).is_file() else 0,
        "done": done_state(folder, st, ss["stripped"], sig),
        "synced": bool(cur(sy) and sy.get("outcome") in ("good", "tried")),
        "blocked": bool(cur(sy) and sy.get("outcome") == "blocked"),
        "sync_note": sy.get("note") if cur(sy) else None,
        "stuck": st.get("stuck") if cur(st.get("stuck")) else None,
        "tried": sorted(tried(folder, st)) if has_video else [],
        "ear_note": st.get("ear_note") if cur(st.get("ear_note")) else None,
        "locked": st.get("novideo_locked"),
        "alt_video": (lambda a: a.name if a else None)(alt_video(folder)) if not has_video else None,
        # Sync could not write a delay (e.g. refused for a speed mismatch): Finish waits until song.ini has one
        "no_delay": has_video and sig["ini"] in (None, ""),
        "measured_ms": _measured_ms(folder),
        "found": _found(st, folder, title, artist),
        "yt_block": app.youtube_block(),
        "fp": app.current_fp(name) if has_video else None,
        "fp_strip": app.current_fp_strip(name) if has_video else None,
        "leftovers": [n for n in st.get("undo_leftovers", []) if (folder / n).exists()],
        "cover": any((folder / c).is_file() for c in ("album.png", "album.jpg", "album.jpeg", cs.COVER)),   # 3.0.0: list covers
        "con": app.con_of(name, folder, st),          # None for a normal song folder
    }
    if chk:
        info["check"] = {k: chk.get(k) for k in ("verdict", "windows", "miss_ms", "drift_ms", "shape", "at",
                                                 "fingerprint", "beat")}
    if not has_video:
        info["verdict"] = "No video"
    elif chk and not stale:
        info["verdict"] = chk.get("verdict")
    elif info["audio_stripped"]:
        info["verdict"] = "Unverified"
    else:
        info["verdict"] = None
    # 3.2.0: the Anchored stamp (current video + delay made by Repair with anchors) and the star score
    info["anchored_stamp"] = bool(has_video and sco.is_anchored(folder, sig["video"], info["delay_ms"]))
    if info.get("stuck") and info.get("tried"):        # 3.2.0: never suggest again what was tried on this video
        info["stuck"] = rules.adjust_for_tried(info["stuck"], info["tried"])
    info["score"] = (sco.score(info["verdict"], (chk or {}).get("windows"), (chk or {}).get("miss_ms"),
                               info["anchored_stamp"]) if has_video else None)
    info["bucket"], info["next"] = classify(info)
    info["tune"] = None
    if (chk and not stale and has_video and not info["anchored_stamp"] and not info["ear"]
            and not info["audio_stripped"]):
        t_ = tune_shift(chk.get("verify_full"))
        if t_ and tool_wrote_delay(folder):
            info["tune"] = t_
    if full:
        info["undo_tune"] = bool(st.get("tune") and st["tune"].get("sig") == sig)
        info["folder"] = str(folder)
        info["sig"] = sig
        info["facts"] = {
            "video_start_time": sig["ini"], "resolution": resolution(folder),
            "source": (folder / "video_source.txt").read_text(encoding="utf-8", errors="replace").strip()
            if (folder / "video_source.txt").is_file() else None,
            "markers": [m for m in ("audio_stripped.txt", "reviewed.txt", "different_version.txt")
                        if (folder / m).is_file()],
            "song_len": _song_len(folder, chk),
            "video_len": _media_len(folder / "video.mp4") if has_video else None,
        }
        ref = au.fallback_ref(folder)
        info["sync_audio"] = ref.name if ref else None
        info["backups"] = backups(folder)
        for b in info["backups"]:
            if b["name"] in info["leftovers"]:
                b["kind"] = "undone version (kept by Undo)"
        info["check_full"] = chk
        cp = st.get("check_prev")
        if cp:
            cp = dict(cp, score=sco.score(cp.get("verdict"), cp.get("windows"), cp.get("miss_ms"), bool(cp.get("anchored"))))
        info["check_prev"] = cp
        pn = st.get("panel")                    # 3.2.0: shown again only while the video and delay are the same
        info["panel"] = pn if pn and pn.get("sig") == sig else None
        info["guided"] = st.get("guided")
        info["guided_hints"] = st.get("guided_hints")
        info["history"] = st.get("history", [])[-30:]
        info["sync"] = sy
        s = st.get("search")
        if s and s.get("ranked"):
            info["candidates"] = rules.rank_candidates(s["ranked"], title, artist, info["facts"]["song_len"],
                                                       st.get("rejected_urls", []),
                                                       _source_url(folder) if has_video else None)
            info["search_meta"] = {"query": s.get("query"), "searched_at": s.get("searched_at")}
        prev = folder / "sync_preview"
        info["previews"] = {f: int((prev / f).stat().st_mtime) for f in ("preview.mp4", "preview_compare.mp4")
                            if clip_ready(prev / f)}
        fc = st.get("full_clip") or {}
        if (prev / "q_full.mp4").is_file():          # the Full song clip is kept under its own name
            info["previews"]["q_full.mp4"] = int((prev / "q_full.mp4").stat().st_mtime)
            info["full_current"] = fc.get("sig") == sig
        info["mix"] = app.mix()
        info["view"] = app.view()
        info["has_backup"] = any(re.fullmatch(r"video\.(orig|originaltiming)\d*\.mp4", b["name"]) for b in info["backups"])
        info["clips_made"] = [c for c in st.get("clips_made", []) if clip_ready(prev / c["file"])]
    return info


def _last_repair_view(f, st):
    """3.2.0: the editor's 'Last anchor repair' line, with star texts; the repaired version shows as Anchored."""
    ar = st.get("anchor_repair") or {}
    if ar.get("sig") != video_sig(f)["video"]:
        return None
    ar = dict(ar)
    for k in ("before", "after"):
        x = ar.get(k) or {}
        ar[k] = dict(x, text=sco.word_text(x.get("verdict"), x.get("windows")))
    if ar.get("changed") and not ar.get("refused"):
        ar["after"]["text"] = "Anchored"
    if ar.get("warning"):          # the tool's warning quotes check verdicts: keep its first clause only
        w = str(ar["warning"])
        if re.search(r"\b(Excellent|Good|Fair|Poor)\b", w):
            ar["warning"] = w.split(":")[0].strip().rstrip(".") + "."
    return ar


def _scored_summary(summ):
    """3.2.0: summaries saved before the stars have only verdict words: give their rows a score from the word
    (Excellent shows as 5 stars, not gold; Poor without a count as 1 star). Nothing is written back."""
    if not any("after_score" not in r for r in summ.get("rows") or []):
        return summ
    out = dict(summ, rows=[])
    for r in summ.get("rows") or []:
        r = dict(r)
        r.setdefault("before_score", sco.score(r.get("before")))
        r.setdefault("after_score", sco.score(r.get("after")))
        out["rows"].append(r)
    return out


def _found(st, folder=None, title="", artist=""):
    """2.6.0: the cached YouTube search: how many results, the top one (in the
    GUI's own order: official first, wrong words / rejected last), when."""
    s = st.get("search") or {}
    r = s.get("ranked") or []
    if not r and not s.get("searched_at") and not st.get("search_error"):
        return None
    if r and folder is not None:
        try:
            r = rules.rank_candidates(r, title, artist, rules.song_length(folder, st.get("check")),
                                      st.get("rejected_urls", []), None) or r
        except Exception:
            pass
    top = r[0] if r else {}
    return {"n": len(r), "top": (top.get("title") or "")[:90], "dur": top.get("duration"),
            "at": s.get("searched_at"), "error": st.get("search_error")}


def tried_steps(steps):
    """Which repairs a Sync's steps ran: any of "repair", "chords", "fix"."""
    out = set()
    for s in steps or []:
        t = str(s.get("step", "")).lower()
        out |= {"chords"} if "chords" in t else {"fix"} if t.startswith("fix") else {"repair"} if t.startswith("repair") else set()
    return out


def tried(folder, st):
    """Repairs that already ran on this download, by Sync or by a click, so the advice doesn't name them again.
    Another video starts fresh."""
    now, src = video_sig(folder)["video"], _file_sig(anchor_source(folder))
    t, sy, out = st.get("tried") or {}, st.get("sync") or {}, set()
    if t and (t.get("source") == src or t.get("video") in (src, now)):
        out |= set(t.get("did", []))
    if now and (sy.get("sig") or {}).get("video") == now:
        out |= tried_steps(sy.get("steps"))
    return out


def classify(info):
    """(bucket, next). Buckets: novideo | needs | ear | ready | done | locked.
    Good/Excellent after Sync go to Ready without the ear (standing
    decision 2026-11-26); Fair and worse wait for the ear; a 'needs work'
    note from the ear sends a song back to needs."""
    if info.get("locked"):
        return "locked", "No video wanted"
    if info.get("done"):
        return "done", "Finished"
    if not info["has_video"] and info.get("alt_video"):
        return "needs", f"Convert {info['alt_video']} to video.mp4"
    if not info["has_video"]:
        return "novideo", "Find a video"
    if info.get("ear_note"):
        return "needs", "You marked it: " + str(info["ear_note"].get("reason") or "sounds off")
    if info.get("anchored_stamp"):                       # lined up by hand with anchors: ready, no score
        return "ready", "Finish"
    chk = info.get("check")
    v = (chk or {}).get("verdict")
    stuck = info.get("stuck")
    if info.get("blocked"):
        return "ear", stuck["reason"] if stuck else "Listen"
    if info["audio_stripped"]:
        return "ear", "Has no sound, so it can't be checked"
    if not chk or info.get("stale") or info.get("delay_ms") is None:
        return "needs", "Sync"
    if v in ("Poor", "Fair"):
        if info.get("synced") or info.get("ear"):
            if info.get("ear"):
                return "ready", "Finish"
            return "ear", stuck["reason"] if stuck else "Listen"
        return "needs", "Sync"
    if v in ("Excellent", "Good"):
        if info.get("synced") or info.get("ear"):
            return "ready", "Finish"
        return "needs", "Sync"
    return "ear", "Listen"


# ------------------------------------------------------------------ jobs

class Job:
    seq = 0

    def __init__(self, kind, song, label, argv=None, meta=None):
        Job.seq += 1
        self.id = Job.seq
        self.kind, self.song, self.label, self.argv = kind, song, label, argv or []
        self.meta = meta or {}
        self.status = "queued"          # queued | running | done | failed | stopped
        self.settling = False           # 3.10.7: from its start until job_finished is through
        self.lines = []
        self.proc = None
        self.result = None
        self.queued_at = time.time()
        self.started = self.ended = None
        self.plan = None                # list of {title, tkind, status, est, secs, result}

    def busy(self):
        """Running, or done with work left to do on its result: the next job can't start yet."""
        return self.status == "running" or self.settling

    def to_page(self, log=False):
        """What the page gets: a job that isn't through yet is still running."""
        d = self.to_dict(log)
        if self.settling and self.status != "running":
            d.update(status="running", ended=None, last=self.meta.get("waiting") or "Finishing up")
        return d

    def to_dict(self, log=False):
        last = ""
        for l in reversed(self.lines[-12:]):
            if l.strip() and not l.startswith("$ "):
                last = l.strip()
                break
        d = {"id": self.id, "kind": self.kind, "song": self.song, "label": self.label,
             "status": self.status, "queued_at": self.queued_at, "started": self.started,
             "ended": self.ended, "last": last[:200], "act": self.meta.get("act"),
             "plan": self.plan, "summary": self.meta.get("summary"), "est": self.meta.get("est"),
             "batch": self.meta.get("batch"), "lane": lane_of(self), "pos": self.meta.get("pos"),
             "anim": self.meta.get("anim")}
        if log:
            d["log"] = "".join(self.lines[-800:])
        return d


# 2.10.1: download retries (tests shorten the waits with YARG_GUI_DL_WAITS="1,2" / YARG_GUI_DL_GAP)
DL_RETRY_WAITS = [float(x) for x in (os.environ.get("YARG_GUI_DL_WAITS") or "20,60").split(",")]
DL_GAP_S = float(os.environ.get("YARG_GUI_DL_GAP") or 8)
_DL_TEMPORARY = re.compile(r"HTTP Error (403|429|5\d\d)|timed out|Connection(Reset|Error| reset| aborted)|"
                           r"getaddrinfo|Temporary failure|IncompleteRead|Unable to download (video data|webpage)|"
                           r"confirm you.re not a bot|fragment \d+ not found|Got error:|SSL", re.I)
_DL_GONE = re.compile(r"Video unavailable|Private video|has been removed|is not available|copyright|"
                      r"members-only|Join this channel|age[- ]restricted|no longer available|does not exist|"
                      r"Incomplete YouTube ID|not a valid URL|Unsupported URL", re.I)


def _download_retryable(out):
    return bool(_DL_TEMPORARY.search(out)) and not _DL_GONE.search(out)


# 3.10.3: YouTube refuses this PC, not this video: it wants a sign-in, or says there were too many requests
_YT_BLOCK = re.compile(r"confirm you.{1,3}re not a bot|HTTP Error 429", re.I)
YT_BLOCK_TEXT = "YouTube is blocking this PC for now (it suspects a bot). See Find a video for what to try"
YT_BLOCK_H = 12


def _download_error(out):
    """A short reason for the job log, from yt-dlp's output."""
    m = re.search(r"HTTP Error (\d{3})[^\n]*", out)
    if m:
        return {"403": "HTTP 403: YouTube refused it", "429": "HTTP 429: too many requests"}.get(
            m.group(1), m.group(0).strip()[:80])
    for pat, txt in ((r"confirm you.re not a bot", "YouTube's 'not a bot' check"),
                     (r"timed out", "the connection timed out"), (r"Video unavailable", "the video is unavailable"),
                     (r"Private video", "the video is private")):
        if re.search(pat, out, re.I):
            return txt
    m = re.search(r"ERROR: ([^\n]{0,100})", out)
    return m.group(1).strip() if m else "no video was downloaded"


def clear_stale_tmp(folder, min_age_s=1800):
    """Half-written preview.tmp*.mp4 files left by a run that died or hung:
    removed when they are old and no process holds them any more (a held
    file cannot be removed, and is then simply left alone)."""
    sp = Path(folder) / "sync_preview"
    gone = []
    if not sp.is_dir():
        return gone
    for f in sp.glob("preview.tmp*.mp4"):
        try:
            if time.time() - f.stat().st_mtime < min_age_s:
                continue
            f.unlink()
            gone.append(f.name)
        except OSError:
            pass
    return gone


class PreviewWatch:
    """2.4.2 watchdog for one preview run: if its output file stops growing
    (90 s once it has started, 4 min before), or the whole run takes longer
    than 5 min + 4 x the clip length, the process tree is killed, its own
    half-written file is removed and .why says what happened."""

    def __init__(self, proc, folder, clip_s, progress=None):
        self.proc, self.folder, self.clip_s, self.progress = proc, Path(folder), float(clip_s), progress
        self.why = None
        self.tmp = self.folder / "sync_preview" / f"preview.tmp.{proc.pid}.mp4"
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        t0 = last = time.time()
        size, prog = -1, None
        while self.proc.poll() is None:
            time.sleep(2.0)
            try:
                s = self.tmp.stat().st_size
            except OSError:
                s = -1
            pg = self.progress() if self.progress else None
            if s != size or pg != prog:
                size, prog, last = s, pg, time.time()
            stall = 90.0 if s > 0 else 240.0
            if time.time() - last > stall:
                self.why = (f"the preview stopped making progress for {int(time.time() - last)} s "
                            f"(ffmpeg stuck at {max(s, 0) / 1024 ** 2:.0f} MB)")
            elif time.time() - t0 > 300 + 4 * self.clip_s:
                self.why = f"the preview took longer than {int(300 + 4 * self.clip_s)} s"
            if self.why:
                _kill_tree(self.proc)
                break
        if self.why or self.proc.returncode:             # also when it was stopped
            for _ in range(10):
                try:
                    if self.tmp.exists():
                        self.tmp.unlink()
                    break
                except OSError:
                    time.sleep(1.0)

    def join(self):
        self.t.join(timeout=60)


def _anim_line(job, line):
    """2.23.0: the tool's progress for the GUI's animations (sync points, the repair plan and its encode); never logged"""
    try:
        d = json.loads(line[5:])
    except ValueError:
        return
    a = job.meta.setdefault("anim", {})
    a["seq"] = a.get("seq", 0) + 1
    k = d.pop("kind", "")
    if k == "sync":
        a["sync"] = dict(d, at=time.time(), seq=a["seq"])
    elif k == "sync_written" and a.get("sync"):
        a["sync"]["written"] = d.get("action")
    elif k == "plan":
        a["repair"] = dict(d, at=time.time(), seq=a["seq"], enc=0.0)
        a["_enc"] = "repair"
    elif k == "fix":                                  # 3.2.0: Fix's stages (tool 1.27.16)
        stg = d.get("stage")
        if stg == "measured" or not a.get("fix"):
            a["fix"] = dict(d, at=time.time(), seq=a["seq"], enc=0.0, passes=[], status="running")
        f = a["fix"]
        f["seq"], f["stage"] = a["seq"], stg
        if stg == "pass":
            f["passes"].append({"n": d.get("n"), "speed_pct": d.get("speed_pct"), "direction": d.get("direction"),
                                "slope": d.get("slope")})
            f["enc"] = 0.0
            a["_enc"] = "fix"
        elif stg == "remeasured":
            f["after"] = {k_: d.get(k_) for k_ in ("offset_ms", "drift_ms", "mismatch", "n_agree", "n_points", "points")}
        elif stg in ("refused", "nothing"):
            f["status"], f["why"] = stg, d.get("why")
        elif stg == "done":
            f["status"], f["new_ms"], f["residual_ms"] = "done", d.get("offset_ms"), d.get("drift_ms")
    elif k == "chords":                               # 3.2.0: the chord fallback's stages (tool 1.27.16)
        stg = d.get("stage")
        if stg == "why":
            a["chords"] = {"via": "repair", "stage": "why", "status": "running", "at": time.time(), "seq": a["seq"],
                           "first": _chords_side(d), "repaired": d.get("repaired")}
        c = a.get("chords")
        if c is None:
            return
        c["seq"] = a["seq"]
        if stg == "match" and c.get("match"):
            pass                                      # the repaired video's re-measure: the first match is the one shown
        elif stg == "match":
            c["match"] = {k_: d.get(k_) for k_ in ("key", "pts", "song_len", "video_len")}
            c["stage"] = "match"
        elif stg == "second":
            c["second"] = _chords_side(d) if d.get("landed") is not None else None
            c["changed"] = d.get("changed")
            c["stage"] = "second"
        elif stg == "result":
            c["kept"], c["stage"], c["status"] = d.get("kept"), "result", "done"
    elif k == "encode" and a.get("_enc") == "fix" and a.get("fix"):
        a["fix"]["enc"] = d.get("frac")
    elif k == "encode" and a.get("repair"):
        a["repair"]["enc"] = d.get("frac")


def _chords_side(d):
    """3.2.0: one side of the chords animation (the first repair's check, or the chord repair's)"""
    w = [d.get("landed") or 0, d.get("counted") or 0]
    return {"landed": w[0], "counted": w[1], "verdict": d.get("verdict"), "miss_ms": d.get("miss_ms"),
            "rows": d.get("rows") or [], "score": sco.score(d.get("verdict"), w, d.get("miss_ms"))}


def _chords_side_of(res):
    """the same from one of Sync's own checks"""
    vf = (res or {}).get("verify") or (res or {}).get("verify_full") or {}
    w = list(sco.windows_of(vf.get("windows")) or (0, 0))
    return {"landed": w[0], "counted": w[1], "verdict": vf.get("verdict"), "miss_ms": vf.get("miss_ms"),
            "rows": [[r[0], r[1], 0, bool(r[3])] for r in (vf.get("windows_detail") or [])][:400],
            "score": sco.score(vf.get("verdict"), w, vf.get("miss_ms"))}


# ---- 2.23.0: light waveforms (peaks) and album-art thumbnails for the animations, cached under tmp\ by file
# size and time. Peaks: 40 a second, 0..255, from a 4 kHz mono decode at below-normal priority, made in the
# background the first time they are asked for (the request returns {"ready": false} until then).
PEAK_RATE = 40
_peak_jobs, _peak_lock = {}, threading.Lock()


def _peak_src(folder, video):
    folder = Path(folder)
    if video:
        v = folder / "video.mp4"
        return v if v.is_file() else None
    files = au._audio_files(folder)
    for stem in ("song", "vocals"):
        for p in files:
            if p.stem.lower() == stem:
                return p
    return au.fallback_ref(folder) or (files[0] if files else None)


def _peak_key(p):
    st = p.stat()
    return hashlib.sha1(f"{p}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8")).hexdigest()[:20]


def _make_peaks(src, out):
    import numpy as np
    flags = 0x00004000 if os.name == "nt" else 0
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "4000", "-f", "s16le", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL, creationflags=flags)
    a = np.abs(np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32))
    n = 4000 // PEAK_RATE
    m = len(a) // n
    pk = a[:m * n].reshape(m, n).max(axis=1) if m else np.zeros(0)
    top = float(np.percentile(pk, 99.5)) if m else 0.0
    q = np.clip(pk / top * 255, 0, 255).astype(int).tolist() if top > 0 else [0] * m
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    tmp.write_text(json.dumps({"rate": PEAK_RATE, "len": m / PEAK_RATE, "p": q}), encoding="utf-8")
    os.replace(tmp, out)


def peaks_for(folder, video=False):
    src = _peak_src(folder, video)
    if src is None:
        return {"ready": True, "none": True}
    key = _peak_key(src)
    out = HERE / "tmp" / "peaks" / (key + ".json")
    if out.is_file():
        try:
            return dict(json.loads(out.read_text(encoding="utf-8")), ready=True, key=key)
        except (OSError, ValueError):
            pass
    with _peak_lock:
        t = _peak_jobs.get(str(out))
        if t is None or not t.is_alive():
            def run():
                t0 = time.time()
                try:
                    _make_peaks(src, out)
                    print(f"peaks: {src.parent.name}/{src.name} in {time.time() - t0:.2f} s", flush=True)
                except Exception as e:
                    print(f"peaks failed for {src}: {e!r}", flush=True)
            t = threading.Thread(target=run, daemon=True)
            _peak_jobs[str(out)] = t
            t.start()
    return {"ready": False, "key": key}


def cover_thumb(folder):
    folder = Path(folder)
    src = next((folder / n for n in ("album.png", "album.jpg", "album.jpeg", cs.COVER) if (folder / n).is_file()), None)
    if src is None:
        return None
    out = HERE / "tmp" / "thumbs" / (_peak_key(src) + ".jpg")
    if not out.is_file():
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.stem + ".part.jpg")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf",
                            "scale=112:112:force_original_aspect_ratio=increase,crop=112:112", "-frames:v", "1",
                            "-q:v", "4", str(tmp)], capture_output=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0 or not tmp.is_file():
            return None
        os.replace(tmp, out)
    return out


_DL_PCT = re.compile(r"\[download\]\s+([\d.]+)%")


def _dl_progress(job, line):
    a = job.meta.setdefault("anim", {}).setdefault("dl", {"part": 0, "pct": 0.0})
    if "Destination:" in line:
        a["part"] = a.get("part", 0) + 1
        a["pct"] = 0.0
        return
    m = _DL_PCT.search(line)
    if m:
        try:
            a["pct"] = min(100.0, float(m.group(1)))
        except ValueError:
            pass


CUT_HELPERS = {"hevc", "convertvideo", "anchorrepair", "anchoruse", "stripcover", "setdelay"}


def _changes_song(argv_tail):
    """The song folder this command changes, or None."""
    a = [str(x) for x in argv_tail]
    if a[1:2] == ["--helper"] and a[2] in CUT_HELPERS:
        return a[3]
    if a[:1] == [str(TOOL)] and a[1:2] == ["--folder"] and a[3] in CHANGING:
        return a[2]
    return None


def run_sub(job, argv_tail):
    """One step of a job. When it is stopped half way, the song is put back as it was before the step."""
    if job.meta.get("stopped"):
        return 1, None
    f = _changes_song(argv_tail)
    tok = safe.begin(f) if f else None
    try:
        rc, result = _run_sub(job, argv_tail)
    except BaseException:
        safe.rollback(tok)
        raise
    if tok is not None:
        if not job.meta.get("stopped"):
            safe.end(tok)
        elif safe.rollback(tok):
            job.lines.append("\nStopped: the song is as it was before this step.\n")
    return rc, result


def _run_sub(job, argv_tail):
    """Run python <argv_tail> for a job, streaming output into its log.
    Returns (returncode, helper RESULT_JSON or None). Stop kills it."""
    argv = [sys.executable, "-u"] + argv_tail
    job.lines.append("$ " + " ".join(f'"{a}"' if " " in a else a for a in argv_tail[1:]) + "\n")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", YARG_ANIM="1")     # 2.23.0: the tool's ANIM: progress lines
    result = None
    low = job.meta.get("low_priority") or str(TOOL) in argv_tail[:1]          # 2.9.1: every tool run
    flags = 0x00004000 if (os.name == "nt" and low) else 0   # BELOW_NORMAL_PRIORITY_CLASS
    job.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", cwd=str(HERE), env=env,
                                creationflags=flags)
    if job.meta.get("stopped"):                      # Stop came while it was starting
        _kill_tree(job.proc)
    watch = None
    if job.meta.get("watch_preview"):
        watch = PreviewWatch(job.proc, job.meta["watch_folder"], job.meta.get("clip_s", 900),
                             progress=lambda: len(job.lines))
    for line in job.proc.stdout:
        if line.startswith("ANIM:"):
            _anim_line(job, line)
            continue
        if job.kind == "download" and line.startswith("[download]"):
            _dl_progress(job, line)              # 2.24.0: yt-dlp's own percent for the download animation
        if line.startswith(RESULT_TAG):
            try:
                result = json.loads(line[len(RESULT_TAG):])
            except ValueError:
                job.lines.append("(could not read the helper result)\n")
            continue
        job.lines.append(line)
    job.proc.wait()
    rc = job.proc.returncode
    job.proc = None
    if watch is not None:
        watch.join()
        if watch.why:
            job.meta["timed_out"] = watch.why
            job.lines.append(f"\nPreview timed out: {watch.why}. It was stopped and its half-written file "
                             "removed; the queue carries on.\n")
            rc = rc or 1
    return rc, result


def lane_of(job):
    """2.5.0: 'batch' for Sync all / Verify all songs and background fingerprints,
    'click' for everything the user starts on one song (and Sync on a song that was
    waiting in a batch, which becomes his click)."""
    if job.meta.get("clicked"):
        return "click"
    return "batch" if (job.meta.get("batch") or job.kind == "fp") else "click"


class Jobs:
    """The main queue: strictly one job at a time (2.5.0: in two lanes).
    When the worker is free it takes, in this order:
      1. jobs moved with "Do next" (the latest press first),
      2. the user's clicks, oldest first,
      3. batch jobs (Sync all / Verify all songs, background fingerprints), oldest first.
    A running job is never interrupted, so a click made while a batch song is
    syncing waits for that song's whole Sync (all its steps), then runs; the
    batch then carries on by itself."""

    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.items = []
        self.held = False            # an update is about to replace the program: nothing new starts
        threading.Thread(target=self._worker, daemon=True).start()

    def hold(self, on):
        """Stops new jobs from starting. False when one is running or waiting: then nothing changes."""
        with self.cv:
            if on and any(j.status == "queued" or j.busy() for j in self.items):
                return False
            self.held = on
            self.cv.notify()
            return True

    def close(self):
        """Nothing new starts, what waits is dropped and what runs is stopped."""
        with self.cv:
            self.held = True
            for j in self.items:
                if j.status == "queued":
                    j.status, j.ended = "stopped", time.time()
            run = [j.id for j in self.items if j.busy()]
        for i in run:
            self.stop(i)

    def add(self, job):
        with self.cv:
            for j in self.items:          # never queue the same action twice for one song
                if j.status in ("queued", "running") and j.song == job.song and j.label == job.label \
                        and j.kind == job.kind:
                    if j.status == "queued" and lane_of(j) == "batch" and lane_of(job) == "click":
                        j.meta["clicked"] = time.time()      # his click: it moves up to the click lane
                        self._renumber()
                    return j
            self.items.append(job)
            active = [j for j in self.items if j.status in ("queued", "running")]
            done = [j for j in self.items if j.status not in ("queued", "running")][-120:]
            self.items = sorted(active + done, key=lambda j: j.id)
            self._renumber()
            self.cv.notify()
        return job

    def order(self):
        """Queued jobs in the order the worker will take them (call with the lock held)."""
        q = [j for j in self.items if j.status == "queued"]
        return sorted(q, key=lambda j: (0 if j.meta.get("front") else (1 if lane_of(j) == "click" else 2),
                                        -(j.meta.get("front") or 0),
                                        j.meta.get("clicked") or j.queued_at or 0, j.id))

    def _renumber(self):
        for k, j in enumerate(self.order()):
            j.meta["pos"] = k + 1
        for j in self.items:
            if j.status != "queued":
                j.meta.pop("pos", None)

    def do_next(self, jid):
        with self.cv:
            j = next((x for x in self.items if x.id == jid and x.status == "queued"), None)
            if j is None:
                return False
            j.meta["front"] = time.time()
            self._renumber()
            return True

    def summary(self):
        """What runs now, what is next and how a batch is doing."""
        with self.lock:
            run = next((j for j in self.items if j.busy()), None)
            order = self.order()
            batches = {}
            for j in self.items:
                b = j.meta.get("batch")
                if b and j.status in ("queued", "running"):
                    d = batches.setdefault(b, {"id": b, "kind": b.split("-")[0], "left": 0, "running": False,
                                               "est": 0})
                    d["left"] += 1
                    d["running"] = d["running"] or j.status == "running"
            clicks = [j for j in order if lane_of(j) == "click"]
            for d in batches.values():
                d["paused_for"] = len(clicks) if (not d["running"]) or clicks else 0
                # time until the batch is done: everything queued ahead of its last song, plus the running job
                last = max((k for k, j in enumerate(order) if j.meta.get("batch") == d["id"]), default=-1)
                d["est"] = sum((j.meta.get("est") or 0) for j in order[:last + 1])
                if run is not None and (last >= 0 or run.meta.get("batch") == d["id"]):
                    d["est"] += max(0, (run.meta.get("est") or 0) - (time.time() - (run.started or time.time())))
            nxt = order[0] if order else None
            return {"running": run.id if run else None,
                    "next": ({"id": nxt.id, "label": nxt.label, "song": nxt.song, "lane": lane_of(nxt)}
                             if nxt else None),
                    "batches": list(batches.values())}

    def stop(self, jid):
        with self.lock:
            for j in self.items:
                if j.id == jid:
                    if j.status == "queued":
                        j.status = "stopped"
                        j.ended = time.time()
                        self._renumber()
                    elif j.busy():
                        j.meta["stopped"] = True
                        if j.proc:
                            _kill_tree(j.proc)
                    return True
        return False

    def get(self, jid):
        with self.lock:
            return next((j for j in self.items if j.id == jid), None)

    def snapshot(self):
        with self.lock:
            return [j.to_page() for j in self.items]

    def active_for(self, song):
        with self.lock:
            return [j for j in self.items if j.song == song and j.status in ("queued", "running")]

    def _worker(self):
        while True:
            with self.cv:
                while True:
                    order = self.order()
                    job = order[0] if order and not self.held else None
                    if job:
                        job.status = "running"
                        job.settling = True
                        job.started = time.time()
                        self._renumber()
                        break
                    self.cv.wait()
            try:
                lk = self.app.song_lock(job.song)
                if not lk.acquire(blocking=False):
                    job.lines.append("Waiting for this song's listen-queue clip to finish building…\n")
                    lk.acquire()
                try:
                    self.app.run_job(job)
                finally:
                    lk.release()
            except BaseException as e:               # also SystemExit: it would end this thread, and the queue with it
                job.lines.append(f"\nGUI error: {e!r}\n")
                print(f"{job.label} ({job.song}): {e!r}", flush=True)
                job.status = "failed"
            job.ended = time.time()
            try:
                self.app.job_finished(job)
            except BaseException as e:
                job.lines.append(f"\nGUI error after the job: {e!r}\n")
                print(f"after {job.label} ({job.song}): {e!r}", flush=True)
            job.settling = False


# ------------------------------------------------------------------ app

class App:
    def __init__(self, working):
        self.working = Path(working)
        self.working.mkdir(parents=True, exist_ok=True)
        self.state = State(self.working)
        self._song_locks = {}
        self._song_locks_lock = threading.Lock()
        self.batches = {}
        self.batch_seq = int(time.time())
        self.closing = False
        for f in safe.recover(lambda p: mv.recycle([p])):
            print(f"Put back after a step that was cut off: {f}", flush=True)
        safe.sweep(self.working)
        if (self.working / FINISH_TMP).is_dir():              # Finish's own temporary copies
            shutil.rmtree(self.working / FINISH_TMP, ignore_errors=True)
        self.jobs = Jobs(self)
        self.clips = ClipWorker(self)
        self.bg = BgPreviews(self)
        self.apply_codec_setting()
        self.bgprep = {"state": "starting", "song": None, "step": None, "done": 0}
        if not os.environ.get("YARG_NO_GPU_WORKER"):          # 2.21.0: a worker left from an older GUI
            threading.Thread(target=gpu_worker_quit, daemon=True).start()
        threading.Thread(target=self._bgprep_loop, daemon=True).start()
        self.watch = gui2_add.Watch(self.working, self.state.data.get("known_songs"), self._songs_changed)
        self.adder = gui2_add.Adder(self.working, self.watch.kick.set)
        self.watch.each = self.adder.tidy
        self.watch.start()

    def _songs_changed(self, new, names):
        """The Working folder has other songs than before. New ones with a video are synced when that is switched on."""
        if self.state.data.get("known_songs") != names:
            self.state.data["known_songs"] = names
            self.state.save()
        if self.setting("auto_sync") is not True:
            return
        for n in new:
            if con_gone(self.working, n):
                continue
            try:
                i = song_info(self, n)
                if i["has_video"] and i["bucket"] == "needs" and not i.get("ear_note") and not i.get("alt_video"):
                    self.queue_sync(n)
            except (OSError, ValueError) as e:
                print(f"{n} could not be synced by itself: {e}")

    def features(self):
        """Which optional parts are set up, so the page hides what is not there."""
        return {"sep": cfg.separation() is not None}

    # ---- basics
    def is_done(self, name):
        f = self.working / name
        return done_state(f, self.state.song(name), au.strip_state(f)["stripped"], video_sig(f)) is not None

    def setting(self, k):
        return self.state.data["settings"].get(k)

    def mix(self):
        """The Vocals | Full mix switch: which audio every preview uses."""
        return "vocals" if self.state.data["settings"].get("mix") == "vocals" else "full"

    def view(self):
        """The Current | Before/After switch: 'current' (default) = song audio over the
        active video.mp4, no split; 'ab' = side by side with the backup, when there is one."""
        return "ab" if self.state.data["settings"].get("view") == "ab" else "current"

    def song_lock(self, name):
        with self._song_locks_lock:
            return self._song_locks.setdefault(name or "", threading.RLock())

    def folder(self, name):
        if not name or "/" in name or "\\" in name or ":" in name or name in (".", ".."):
            raise ValueError("bad song name")
        f = self.working / name
        if not mv.is_song(f):
            raise ValueError(f"not a song in the Working folder: {name}")
        return f

    def hist(self, name, what, status="done", last=""):
        self.state.song(name).setdefault("history", []).append(
            {"at": int(time.time()), "job": what, "status": status, "last": last[:200]})

    # ---- time estimates
    def song_len(self, name):
        try:
            return rules.song_length(self.working / name, self.state.song(name).get("check")) or 200.0
        except Exception:
            return 200.0

    def estimate(self, tkind, name):
        L = self.song_len(name) if name else 200.0
        runs = self.state.data["timings"].get(tkind) or []
        if len(runs) >= 2:
            # median, not mean: one slow outlier (a repair that also tried
            # chords inside the tool) made every later estimate far too high
            per = sorted(s / max(30.0, l) for s, l in runs[-12:])
            mid = per[len(per) // 2] if len(per) % 2 else (per[len(per) // 2 - 1] + per[len(per) // 2]) / 2
            return round(mid * max(30.0, L))
        base = DEFAULT_SECS.get(tkind, 30)
        if tkind in ("ask", "search", "restore", "audacity", "apply", "cleanup", "fp"):
            return base
        return round(base * max(30.0, L) / 200.0)

    def learn(self, tkind, secs, name):
        if not tkind or secs is None or secs <= 0:
            return
        t = self.state.data["timings"].setdefault(tkind, [])
        t.append([round(secs, 1), self.song_len(name) if name else 200.0])
        del t[:-30]

    # ---- queueing
    def _job(self, kind, name, label, argv, act, tkind, extra=None):
        meta = {"act": act, "tkind": tkind, "est": self.estimate(tkind, name)}
        meta.update(extra or {})
        j = Job(kind, name, label, argv, meta)
        j.plan = [{"title": label, "tkind": tkind, "status": "pending", "est": meta["est"]}]
        return self.jobs.add(j)

    def queue_tool(self, name, command, args, label, act, tkind, extra=None):
        if command not in TOOL_COMMANDS:
            raise ValueError("command not allowed")
        f = self.folder(name)
        if command in AUDIO_COMMANDS:
            args = au.song_args(f) + list(args)
        argv = [str(TOOL), "--folder", str(f), command] + args
        e = {"command": command, "args": args}
        if command == "preview":
            for n in clear_stale_tmp(f):
                pass
            argv = [str(WRAP)] + argv
            e.update({"watch_preview": True, "watch_folder": str(f),
                      "clip_s": 25 if "--length" in args else 900})
        e.update(extra or {})
        return self._job("tool", name, label, argv, act, tkind, e)

    def queue_check(self, name, batch=None):
        f = self.folder(name)
        if not (f / "video.mp4").is_file():
            return None
        return self._job("check", name, "Check", [ME, "--helper", "check", str(f)], "verify", "verify",
                         {"batch": batch})

    def queue_sync(self, name, batch=None):
        f = self.folder(name)
        if not (f / "video.mp4").is_file():
            return None
        j = Job("sync", name, "Sync", [], {"act": "sync", "tkind": None, "batch": batch})
        j.plan = self.sync_plan(name)
        j.meta["est"] = sum(p["est"] or 0 for p in j.plan if p["status"] == "pending" and not p.get("cond"))
        return self.jobs.add(j)

    def new_batch(self, kind, names):
        self.batch_seq += 1
        bid = f"{kind}-{self.batch_seq}"
        before, before_sc = {}, {}
        for n in names:
            try:
                i = song_info(self, n)
                before[n] = i.get("verdict") or "Not checked"
                before_sc[n] = i.get("score")
            except Exception:
                before[n] = "?"
        self.batches[bid] = {"id": bid, "kind": kind, "songs": list(names), "started": time.time(),
                             "before": before, "before_score": before_sc, "unclear": [], "done": set()}
        return bid

    # ---- running a job
    def run_job(self, job):
        try:
            self._run_job(job)
        except BaseException:
            if job.song:
                safe.settle(self.working / job.song, True)
            raise
        if job.song:
            safe.settle(self.working / job.song, bool(job.meta.get("stopped")))

    def shutdown(self, wait=12):
        """The window was closed: stops everything, and lets each worker clear up after itself."""
        self.closing = True
        self.jobs.close()
        self.clips.close()
        self.adder.stop = True
        end = time.time() + wait
        while time.time() < end and (any(j.busy() for j in list(self.jobs.items)) or self.clips.current
                                     or self.bg.current or self.adder.now):
            time.sleep(0.1)
        self.state.save()

    def _run_job(self, job):
        if job.kind == "sync":
            return self.run_sync(job)
        if job.kind == "finish":
            return self.run_finish(job)
        if job.kind == "cleanup":
            return self.run_cleanup(job)
        if job.kind == "download":
            return self.run_download(job)
        p = job.plan[0] if job.plan else None
        if p:
            p["status"] = "running"
            p["started"] = time.time()
        rc, job.result = run_sub(job, job.argv)
        if job.meta.get("stopped"):
            job.status = "stopped"
            job.lines.append("\nStopped.\n")
        else:
            job.status = "done" if rc == 0 else "failed"
            if rc != 0:
                # 2.19.1: say why it failed (the tool's last message), not just "Exit code 1."
                why = next((ln.strip() for ln in reversed("".join(job.lines).splitlines())
                            if ln.strip() and not ln.strip().startswith(("Traceback", "File \""))), "")
                if why and not job.meta.get("summary"):
                    job.meta["summary"] = why[:300]
                job.lines.append(f"\nExit code {rc}.\n")
        if p:
            p["status"] = job.status
            p["secs"] = round(time.time() - p["started"], 1)
            if job.status == "done":
                self.learn(p.get("tkind"), p["secs"], job.song)

    def note_youtube(self, what, out):
        """3.10.3: keeps when YouTube blocked a "search" or "download" (out: what yt-dlp said; None: it worked)."""
        d = self.state.data
        if out is not None and _YT_BLOCK.search(out):
            d["yt_block"] = {"at": int(time.time()), "what": what}
            d["yt_blocked_at"] = d["yt_block"]["at"]
            return True
        if out is None and (what == "download" or (d.get("yt_block") or {}).get("what") == what):
            d.pop("yt_block", None)          # a search that works says nothing about downloads
        return False

    def youtube_block(self):
        b = self.state.data.get("yt_block")
        return b if b and time.time() - b.get("at", 0) < YT_BLOCK_H * 3600 else None

    def note_tried(self, name, did):
        """Remembers which repairs ran on this download (see tried())."""
        f, st = self.working / name, self.state.song(name)
        if not (f / "video.mp4").is_file():
            return
        have = tried(f, st) | set(did)
        if have:
            st["tried"] = {"source": _file_sig(anchor_source(f)), "video": video_sig(f)["video"], "did": sorted(have)}

    # ---- after a job
    def job_finished(self, job):
        name = job.song
        st = self.state.song(name) if name else {}
        with self.state.lock:
            self.state.data["jobs"].append({"id": job.id, "song": name, "label": job.label, "status": job.status,
                                            "started": job.started, "ended": job.ended,
                                            "log_tail": "".join(job.lines[-40:])[-4000:]})
            self.state.data["jobs"] = self.state.data["jobs"][-200:]
        an = job.meta.get("anim") or {}
        last = max((x for x in ("sync", "repair", "fix", "chords") if isinstance(an.get(x), dict)),
                   key=lambda x: an[x].get("seq", 0), default=None)
        if name and last:                                                       # 3.2.0: the song's last stage panel
            try:
                st["panel"] = {"kind": last, "d": an[last], "at": an[last].get("at"), "status": job.status,
                               "title": ("Repair with anchors" if job.kind == "anchorrepair" else None),
                               "sig": video_sig(self.working / name)}
            except OSError:
                pass
        if job.kind == "conimport":
            self.con_import_done(job)
        if job.kind == "check" and job.status == "done" and job.result:
            self.store_check(name, job.result)
            v = job.result.get("verify") or {}
            try:
                i_ = song_info(self, name)
                job.meta["summary"] = sco.text(i_.get("score"), v.get("windows"))
            except Exception:
                job.meta["summary"] = sco.word_text(v.get("verdict"), v.get("windows"), v.get("miss_ms"))
        if job.meta.get("bgprep"):                                              # 2.20.0
            if job.status == "failed":
                st["bgprep_fail"] = {"source": _file_sig(anchor_source(self.working / name)), "step": job.meta["bgprep"],
                                     "at": int(time.time())}
            elif job.status == "done":
                self.bgprep["done"] = self.bgprep.get("done", 0) + 1
        if job.kind == "anchorsuggest" and job.status == "done" and job.result:
            st["anchor_suggest"] = {"at": int(time.time()), "items": job.result.get("items", []),
                                    "source": job.result.get("source"), "with_anchors": job.result.get("with_anchors", 0)}
            job.meta["summary"] = f"{len(job.result.get('items', []))} spot(s) where an anchor would help"
        if job.kind == "drumpropose" and job.status == "done" and job.result:     # 2.16.0
            st["anchor_drum"] = dict(job.result, at=int(time.time()))
            its = job.result.get("items", [])
            job.meta["summary"] = (f"{len(its)} anchor(s) proposed from the drums, "
                                   f"{sum(1 for i in its if i.get('confident'))} confident")
        if job.kind == "vocalpropose" and job.status == "done" and job.result:
            st["anchor_vocal"] = dict(job.result, at=int(time.time()))
            its = job.result.get("items", [])
            job.meta["summary"] = (f"{len(its)} proposed anchor(s), {sum(1 for i in its if i.get('confident'))} "
                                   f"confident ({job.result.get('model')}, {job.result.get('device')})"
                                   + (f"; {job.result['blank_lines']} line(s) left blank: nothing fit well"
                                      if job.result.get("blank_lines") else ""))
        if job.kind == "anchorrepair" and job.result:
            st["anchor_repair"] = dict(job.result, at=int(time.time()), sig=video_sig(self.working / name)["video"])
            b4, af = job.result.get("before") or {}, job.result.get("after") or {}
            if job.result.get("changed") and not job.result.get("refused"):
                vs_ = video_sig(self.working / name)
                try:
                    sco.mark_anchored(self.working / name, vs_["video"], _float(vs_["ini"]))   # 3.2.0
                except OSError as e:
                    job.lines.append(f"\n(could not save the Anchored mark: {e})\n")
            if job.result.get("changed"):
                self.queue_check(name)
            job.meta["summary"] = (f"{sco.word_text(b4.get('verdict'), b4.get('windows'))} → Anchored" if job.result.get("changed")
                                   else "nothing changed") + (" · anchors disagree with the audio" if job.result.get("warning") else "")
            if job.result.get("refused"):
                job.meta["summary"] = ("built but not used: " if job.result.get("repaired_file") else "not repaired: ") \
                    + job.result["refused"]
        if job.kind == "untune" and job.status == "done":                   # 3.2.0
            st.pop("tune", None)
            self.queue_check(name)
            job.meta["summary"] = f"delay back at {(job.result or {}).get('delay_ms', 0):.2f} ms"
        if job.kind == "anchoruse" and job.status == "done":
            ar = st.get("anchor_repair") or {}
            ar.pop("repaired_file", None)
            ar["refused"] = None
            ar["used_anyway"] = int(time.time())
            vs_ = video_sig(self.working / name)
            ar["sig"] = vs_["video"]                    # 3.2.0: the video now in use is the anchor repair
            try:
                sco.mark_anchored(self.working / name, vs_["video"], _float(vs_["ini"]), "use it anyway")
            except OSError as e:
                job.lines.append(f"\n(could not save the Anchored mark: {e})\n")
            self.queue_check(name)
            job.meta["summary"] = f"anchor repair in use; delay {(job.result or {}).get('delay_ms', 0):.0f} ms"
        if job.kind == "hevc" and job.status == "done" and (job.result or {}).get("changed"):
            r = job.result
            new = video_sig(self.working / name)["video"]
            for k in ("check", "sync", "stuck", "ear_note"):
                d = st.get(k)
                if isinstance(d, dict) and isinstance(d.get("sig"), dict) and d["sig"].get("video") == r.get("old_video"):
                    d["sig"]["video"] = new
            job.meta["summary"] = f"{r.get('type', 'AV1')}: {r.get('pct')} % of the size (original kept as {r.get('original')})"
        elif job.kind == "hevc" and job.status == "done" and (job.result or {}).get("why"):
            job.meta["summary"] = "kept as it is: " + job.result["why"]
        if job.kind == "fp" and job.status == "done" and job.result:
            self.store_fp(name, job.result)
            job.meta["summary"] = rules.fp_line(job.result)
        if job.kind == "tool" and job.meta.get("command") == "restore" and job.status == "done":
            self.note_leftovers(name, job.lines)
        if job.kind == "sync" and job.status in ("done", "stopped"):
            self.note_tried(name, tried_steps((st.get("sync") or {}).get("steps"))
                            if (st.get("sync") or {}).get("at", 0) >= int(job.started or 0) else set())
        if job.kind == "tool":
            cmd = job.meta.get("command")
            args = job.meta.get("args") or []
            if cmd in CHANGING and job.status != "stopped":
                did = {"chords"} if "--chords" in args else {cmd} & {"repair", "fix"}
                if cmd == "repair" and any("trying the chord method" in ln for ln in job.lines):
                    did.add("chords")           # Repair goes on to the chord method by itself
                self.note_tried(name, did)
            if job.status == "done" and cmd in CHANGING:
                self.queue_check(name)
            if cmd == "video-search" and "--report" in args:
                try:
                    rp = Path(args[args.index("--report") + 1])
                    st["search"] = json.loads(rp.read_text(encoding="utf-8"))
                    st["search"].setdefault("searched_at", int(time.time()))
                    st.pop("search_error", None)
                    self.note_youtube("search", None)
                    if any("refused the resolution look-up" in ln for ln in job.lines):
                        self.state.data["yt_blocked_at"] = int(time.time())
                    rp.unlink()
                    job.meta["summary"] = f"{len(st['search'].get('ranked') or [])} results"
                except (OSError, ValueError, IndexError):
                    if job.status != "stopped" and self.note_youtube("search", "".join(job.lines)):
                        # more searches would only make the block last longer: the rest of the batch stops too
                        st["search_error"] = {"at": int(time.time()), "why": YT_BLOCK_TEXT}
                        job.meta["summary"] = YT_BLOCK_TEXT
                        if job.meta.get("batch"):
                            for j2 in list(self.jobs.items):
                                if j2.status == "queued" and j2.meta.get("batch") == job.meta["batch"]:
                                    self.jobs.stop(j2.id)
                                    self.batches[job.meta["batch"]]["done"].add(j2.song)
                    elif job.meta.get("batch") and job.status != "stopped":
                        tries = job.meta.get("tries", 0) + 1
                        last = (job.to_dict()["last"] or "no results file")[:160]
                        if tries < 3:
                            # YouTube may be rate-limiting: wait, then try this song again at the
                            # back of the batch (a polite backoff), at most 3 times
                            job.meta["waiting"] = f"The search failed. Waiting {15 * tries} s before the next one"
                            self._wait_or_stop(job, 15 * tries)
                            if job.meta.get("stopped"):
                                st["search_error"] = {"at": int(time.time()), "why": last}
                                job.meta["summary"] = f"search failed ({last}); stopped"
                            else:
                                self.queue_tool(name, "video-search", args, "Search for videos", "search",
                                                "search", {"batch": job.meta["batch"], "tries": tries})
                                job.meta["summary"] = f"search failed ({last}); retrying (try {tries + 1} of 3)"
                        else:
                            st["search_error"] = {"at": int(time.time()), "why": last}
                            job.meta["summary"] = f"search failed 3 times: {last}"
                if job.meta.get("batch"):
                    self._wait_or_stop(job, 2.0)     # a small pause between searches, so YouTube is not hammered
            if cmd == "preview" and job.meta.get("timed_out"):
                job.meta["summary"] = "preview timed out (stopped; the queue carried on)"
            if cmd == "preview" and job.status == "done":
                job.meta["summary"] = "clip ready"
                cache = job.meta.get("cache_file")
                if cache:
                    # keep every clip under its own name (per kind, time and Vocals/Full mix
                    # mode), so switching modes never rebuilds and queue clips can't overwrite it
                    sp = self.working / name / "sync_preview"
                    cands = [sp / n for n in ("preview_compare.mp4", "preview.mp4") if (sp / n).is_file()]
                    if cands:
                        newest = max(cands, key=lambda p: p.stat().st_mtime)
                        if newest.stat().st_mtime >= (job.started or 0) - 2:
                            newest.replace(sp / cache)          # move, don't copy: full songs are big
                            made = st.setdefault("clips_made", [])
                            made[:] = [c for c in made if c.get("file") != cache]
                            made.append({"file": cache, "kind": job.meta.get("clip_kind"), "at": job.meta.get("clip_at"),
                                         "mix": job.meta.get("mix"), "compare": job.meta.get("compare"),
                                         "sig": video_sig(self.working / name), "built": int(time.time())})
                            del made[:-40]
                            job.meta["summary"] = f"clip ready ({'full mix' if job.meta.get('mix') == 'full' else 'vocals'})"
                            self._selfcheck_clip(job, name, sp / cache, made[-1])
        if name:
            # 2.17.0: written after the result is known, so the history (and the song panel's Last action) shows
            # the outcome ("not repaired: ...", "Poor -> Good") rather than the job's last log line
            self.hist(name, job.label, job.status, job.meta.get("summary") or job.to_dict()["last"])
        bid = job.meta.get("batch")
        if bid and bid in self.batches:
            self._batch_progress(bid, job)
        self.state.save()

    # ---- 2.17.0: clip self-check
    def _selfcheck_clip(self, job, name, path, entry):
        """Check a finished clip (see clip_selfcheck). A failed clip is built once more (the failed one is kept as
        <name>.selfcheck-failed.mp4, replaced by any later failure); if the second one fails too it is shown with a
        warning."""
        try:
            r = clip_selfcheck(path)
        except Exception as e:
            r = {"ok": None, "why": f"could not check ({e})"}
        entry["selfcheck"] = {k: r.get(k) for k in ("ok", "why", "video_s", "audio_s", "fps", "tail_still_s")}
        if r.get("ok") is not False:
            if (r.get("tail_still_s") or 0) >= 3:
                job.meta["summary"] += f" (the picture holds still for the last {r['tail_still_s']:.0f} s)"
            return False
        job.lines.append(f"\nSelf-check: {r['why']}.\n")
        if job.meta.get("selfcheck_retry"):
            job.meta["summary"] += f"; ⚠ failed the self-check twice: {r['why']}"
            return False
        try:
            path.replace(path.with_name(path.stem + ".selfcheck-failed.mp4"))
        except OSError:
            job.meta["summary"] += f"; ⚠ failed the self-check: {r['why']}"
            return False
        st = self.state.song(name)
        st["clips_made"] = [c for c in st.get("clips_made", []) if c is not entry]
        keep = {k: job.meta[k] for k in ("cache_file", "mix", "clip_kind", "clip_at", "compare", "low_priority",
                                         "command", "args", "watch_preview",
                                         "watch_folder", "clip_s") if k in job.meta}
        keep["selfcheck_retry"] = True
        self._job(job.kind, name, job.label + " (built again: self-check)", list(job.argv), job.meta.get("act"),
                  job.meta.get("tkind"), keep)
        job.meta["summary"] += f"; failed the self-check ({r['why']}): building it again"
        return True

    # ---- 2.17.0: why songs are Poor / Unverified
    # ---- 2.20.0: get the anchor editor ready in the background
    BGPREP_IDLE_S = 120          # no keyboard or mouse use for this long

    @staticmethod
    def _user_idle_s():
        if os.name != "nt":
            return 1e9
        try:
            import ctypes

            class LII(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
            li = LII()
            li.cbSize = ctypes.sizeof(LII)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
                return 0
            return ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0
        except Exception:
            return 0

    def _bgprep_set(self, state, song=None, step=None):
        self.bgprep.update(state=state, song=song, step=step)

    def _bgprep_loop(self):
        """Songs that are Poor, Unverified or stuck (the ones likely to need the anchor editor) get the editor's audio,
        separation, proposals, lyrics and suggestions made ahead, one step at a time as a background job, only when:
        the setting is on, no job is queued or running, the editor's lyrics are not running, the PC has not been used
        for 2 minutes and the graphics card is not busy (a game). A step that fails is
        not tried again for that video."""
        time.sleep(60)
        while True:
            try:
                self._bgprep_tick()
            except BaseException as e:                  # also SystemExit: it would end this thread
                self._bgprep_set(f"error: {e}"[:120])
            time.sleep(30)

    def _bgprep_tick(self):
        if self.setting("bg_prep") is False:
            return self._bgprep_set("off")
        if any(j.status in ("queued", "running") for j in list(self.jobs.items)):
            return self._bgprep_set("waiting: other jobs first")
        if LYRICS.alive():
            return self._bgprep_set("waiting: the anchor editor is open")
        if self._user_idle_s() < self.BGPREP_IDLE_S:
            return self._bgprep_set("waiting until the PC is idle")
        name, step = self._bgprep_next()
        if name is None:
            return self._bgprep_set("all ready")
        if step in ("separate", "vocals", "drums", "lyrics"):
            b = _gpu_busy()
            if b is not None and b >= 30:
                return self._bgprep_set("waiting: the graphics card is busy (a game?)")
        f = self.working / name
        meta = {"low_priority": True, "batch": "bgprep", "bgprep": step}
        lab = "Preparing a hard song: " + PREP_LABELS[step].lower()
        if step == "audio":
            self._job("anchorprep", name, lab, [ME, "--helper", "anchorprep", str(f)], "anchor-prep", "anchorprep", meta)
        elif step == "separate":
            self._job("anchorextra", name, lab, [ME, "--helper", "anchorextra", str(f), "vocals"], "anchor-extra",
                      "anchorextra", meta)
        elif step == "vocals":
            self._job("vocalpropose", name, lab, [ME, "--helper", "vocalpropose", str(f), "fast"], "anchor-vocals",
                      "vocalpropose", meta)
        elif step == "drums":
            self._job("drumpropose", name, lab, [ME, "--helper", "vocalpropose", str(f), "drums"], "anchor-drums",
                      "vocalpropose", meta)
        elif step == "lyrics":
            self._job("bglyrics", name, lab, [ME, "--helper", "anchorextra", str(f), "lyrics"], "anchor-bglyrics",
                      "lyrics", meta)
        elif step == "suggest":
            self._job("anchorsuggest", name, lab, [ME, "--helper", "anchorsuggest", str(f)], "anchor-suggest",
                      "anchorsuggest", meta)
        self._bgprep_set("preparing", name, step)

    def _bgprep_next(self):
        for n in list_songs(self.working):
            st = self.state.song(n)
            if st.get("novideo_locked") or self.is_done(n):
                continue
            f = self.working / n
            if not (f / "video.mp4").is_file():
                continue
            try:
                i = song_info(self, n)
            except Exception:
                continue
            if not (i.get("verdict") in ("Poor", "Unverified") or i.get("stuck")) or i.get("anchored_stamp"):
                continue
            fp = i.get("fp") or {}
            if i.get("audio_stripped") or str(fp.get("verdict", "")).startswith("n/a"):
                continue                       # no sound in the video: nothing to separate
            sig = _file_sig(anchor_source(f))
            if (st.get("bgprep_fail") or {}).get("source") == sig:
                continue
            todo = [s for s in prep_steps(self, n) if not s["done"] and not s["skip"]]
            if todo:
                return n, todo[0]["key"]
        return None, None

    def why_list(self):
        rows = []
        for n in list_songs(self.working):
            st = self.state.song(n)
            if st.get("novideo_locked") or self.is_done(n):
                continue
            try:
                i = song_info(self, n)
            except Exception:
                continue
            if not i["has_video"] or i.get("verdict") not in ("Poor", "Unverified") or i.get("anchored_stamp"):
                continue
            chk = st.get("check") or {}
            rs = []
            fp = i.get("fp") or {}
            if i.get("audio_stripped"):
                rs.append(("noaudio", "the video's own sound was removed, so nothing can be measured"))
            elif str(fp.get("verdict", "")).startswith("n/a"):
                rs.append(("noaudio", "the video has no sound of its own to compare with"))
            if fp.get("verdict") in ("different recording", "partly the same"):
                share = int(round((fp.get("match_share") or 0) * 100))
                rs.append(("take", ("the video's audio is a different recording" if fp["verdict"] == "different recording"
                                    else "the video's audio is only partly the same recording")
                           + f" ({share} % of it matches the song), so the check compares against other playing"))
            stk = i.get("stuck") or {}
            if i.get("blocked") or stk.get("tag") == "refused":
                note = (i.get("sync_note") or stk.get("detail") or "").strip()
                rs.append(("speed" if re.search(r"speed|tempo|rate", note, re.I) else "refused",
                           note[:240] or "see the Sync log"))
            b = chk.get("beat") or {}
            if b.get("beat_ambiguous"):
                rs.append(("beat", (b.get("summary") or "some parts match a neighbouring beat")
                           + " (the check may have locked onto the wrong beat)"))
            w = str(chk.get("windows") or "")
            m = re.match(r"(\d+)\s*/\s*(\d+)", w)
            if m and int(m.group(2)) < 8:
                rs.append(("few", f"only {m.group(2)} parts of the song could be checked ({m.group(1)} line up)"))
            if i.get("anchored"):
                ar = st.get("anchor_repair") or {}
                wtxt = (ar.get("warning") or "").split(" song.ini follows")[0].strip().rstrip(".")
                rs.append(("anchored", f"{i['anchored']} anchors set by ear; "
                           + (wtxt if wtxt else "the onset check can't confirm them")))
            if stk.get("reason") and not any(k in ("refused", "speed") for k, _t in rs) and not (
                    stk["reason"].startswith("Another performance") and any(k == "take" for k, _t in rs)):
                rs.append(("stuck", f"{stk['reason']}" + (f": {stk.get('detail')}" if stk.get("detail") else "")))
            if not rs:
                rs.append(("misses", f"{w or 'no'} measured spots line up"))
            rows.append({"name": n, "title": i["title"], "artist": i["artist"], "verdict": i.get("verdict"),
                         "score": i.get("score"), "windows": w, "reasons": [{"k": k, "txt": t} for k, t in rs], "ear": i.get("ear"),
                         "bucket": i.get("bucket"), "checked": chk.get("at")})
        return rows

    def store_check(self, name, r):
        st = self.state.song(name)
        old, sig = st.get("check"), video_sig(self.working / name)
        # 2.24.0: the check before a change to the video or the delay, kept small, for the Before-and-after animation
        if old and old.get("sig") != sig and (old.get("verify_full") or {}).get("windows_detail"):
            ov = old.get("sig") or {}
            st["check_prev"] = {"verdict": old.get("verdict"), "at": old.get("at"), "sig": old.get("sig"),
                                "windows": old.get("windows"), "miss_ms": old.get("miss_ms"),
                                "anchored": sco.is_anchored(self.working / name, ov.get("video"), _float(ov.get("ini"))),
                                "windows_detail": old["verify_full"]["windows_detail"], "until": int(time.time())}
        st["check"] = {"verdict": r["verify"].get("verdict"), "windows": r["verify"].get("windows"),
                       "miss_ms": r["verify"].get("miss_ms"), "drift_ms": r["verify"].get("drift_ms"),
                       "shape": r.get("shape"), "at": int(time.time()), "sig": video_sig(self.working / name),
                       "verify_full": r["verify"], "dense": r.get("dense"), "ini_ms": r.get("ini_ms"),
                       "fingerprint": ({k: v for k, v in r["fingerprint"].items() if k != "strip"} if r.get("fingerprint") else r.get("fingerprint")), "beat": r["verify"].get("beat")}
        if r.get("fingerprint"):
            self.store_fp(name, r["fingerprint"])

    def store_fp(self, name, fp):
        """Cached per video file (size + mtime), so it is never recomputed for the same video."""
        st = self.state.song(name)
        fp = dict(fp)
        strip = fp.pop("strip", None)          # 2.24.0: kept apart, so the saved fp (used by reviews) is as before
        vs = video_sig(self.working / name)["video"]
        st["fp"] = dict(fp, video=vs, at=int(time.time()))
        if strip and strip.get("parts"):
            st["fp_strip"] = dict(strip, video=vs)

    def current_fp(self, name):
        f = self.working / name
        if au.strip_state(f)["stripped"]:
            return {"verdict": "n/a, video stripped"}
        fp = self.state.song(name).get("fp")
        return fp if fp and fp.get("video") == video_sig(f)["video"] else None

    def current_fp_strip(self, name):
        x = self.state.song(name).get("fp_strip")
        return x if x and x.get("video") == video_sig(self.working / name)["video"] else None

    def queue_fp(self, name):
        f = self.working / name
        if not (f / "video.mp4").is_file() or au.strip_state(f)["stripped"]:
            return None
        return self._job("fp", name, "Fingerprint (same recording?)", [ME, "--helper", "fp", str(f)],
                         "fp", "fp", {"low_priority": True})

    def queue_missing_fps(self):
        for n in list_songs(self.working):
            if not self.is_done(n) and self.current_fp(n) is None:
                self.queue_fp(n)

    def note_leftovers(self, name, lines):
        st = self.state.song(name)
        left = set(st.get("undo_leftovers", []))
        for line in lines:
            m = re.search(r"Moved current video\.mp4 -> (video\.(?:orig|originaltiming)\d*\.mp4)", line)
            if m:
                left.add(m.group(1))
        if (self.working / name / "song.ini.before-restore").exists():
            left.add("song.ini.before-restore")
        st["undo_leftovers"] = sorted(left)

    def delete_leftovers(self, name):
        """On the user's click (after a confirm with the exact list): to the Recycle Bin."""
        f = self.folder(name)
        st = self.state.song(name)
        paths = [f / n for n in st.get("undo_leftovers", [])
                 if re.fullmatch(r"video\.(orig|originaltiming)\d*\.mp4", n) or n == "song.ini.before-restore"]
        ok, err = mv.recycle(paths)
        st["undo_leftovers"] = [n for n in st.get("undo_leftovers", []) if (f / n).exists()]
        self.hist(name, "Undone version to the Recycle Bin", "done" if not err else "failed",
                  ", ".join(Path(p).name for p in ok) or "; ".join(err))
        self.state.save()
        return [Path(p).name for p in ok], err

    def apply_codec_setting(self):
        """The chosen video type is also the tool's codec for downloads / repair / fix / retime / cut / pad."""
        os.environ["YARG_SYNC_VIDEO_CODEC"] = cfg.video_type()

    # ---- one-button Sync
    def sync_plan(self, name):
        f = self.working / name
        e = lambda k: self.estimate(k, name)      # noqa: E731
        plan = []
        if _ini_get(f, "video_start_time") in (None, ""):
            plan.append({"key": "apply", "title": "Measure and apply", "tkind": "apply", "est": e("apply")})
        plan.append({"key": "verify", "title": "Check", "tkind": "verify", "est": e("verify")})
        plan.append({"key": "fix1", "title": "Repair or Fix speed (if below 4 stars)", "tkind": "repair", "est": e("repair")})
        plan.append({"key": "verify2", "title": "Check again", "tkind": "verify", "est": e("verify")})
        plan.append({"key": "chords", "title": "Repair by chords (if still below 4 stars)", "tkind": "chords",
                     "est": e("chords")})
        plan.append({"key": "verify3", "title": "Check again", "tkind": "verify", "est": e("verify")})
        plan.append({"key": "tune", "title": "Fine-tune the delay (if the whole song is shifted)", "tkind": "verify",
                     "est": e("verify")})
        for p in plan:
            p["status"] = "pending"
            p["cond"] = p["key"] in ("fix1", "verify2", "chords", "verify3", "tune")   # only if still below Good
        return plan

    def run_sync(self, job):
        """measure+apply when blank -> verify -> (Fair/Poor) fix or repair
        by curve shape -> verify -> repair --chords if still below Good ->
        verify. An attempt is kept only if it verifies better than the best
        so far; otherwise it is undone with restore. Never --force."""
        name = job.song
        f = self.working / name
        steps = []
        plan = {p["key"]: p for p in job.plan}

        def log(s):
            job.lines.append(s + "\n")

        def begin(key, title=None):
            p = plan[key]
            if title:
                p["title"] = title
            p["status"] = "running"
            p["started"] = time.time()
            log(f"\n=== {p['title']} ===")
            return p

        def end(key, status="done", result=None):
            p = plan[key]
            p["status"] = status
            p["secs"] = round(time.time() - p.get("started", time.time()), 1)
            if result:
                p["result"] = result
            if status == "done":
                self.learn(p.get("tkind"), p["secs"], name)

        def skip_rest(reason="not needed"):
            for p in job.plan:
                if p["status"] == "pending":
                    p["status"] = "skipped"
                    p["result"] = reason

        def stopped():
            return job.meta.get("stopped")

        def score(res):
            v = (res or {}).get("verify") or {}
            w = str(v.get("windows") or "0/0").split("/")
            frac = int(w[0]) / int(w[1]) if len(w) == 2 and int(w[1] or 0) else 0
            return (ORDER.get(v.get("verdict"), 0), frac)

        def vtxt(res):
            v = (res or {}).get("verify") or {}
            return sco.word_text(v.get("verdict"), v.get("windows"), v.get("miss_ms"))

        def check():
            rc, res = run_sub(job, [ME, "--helper", "check", str(f)])
            if rc == 0 and res and res.get("verify"):
                self.store_check(name, res)
                self.state.save()
                return res
            return None

        def tune(best, hist_, wrote=True):
            """3.2.0: one steady shift over the whole song: correct the delay by it and check ONCE; keep the better."""
            if not best or stopped():
                return best
            st_ = self.state.song(name)
            vs_ = video_sig(f)
            if st_.get("ear") or sco.is_anchored(f, vs_["video"], _float(vs_["ini"])):
                return best
            ts = tune_shift(best.get("verify"))
            if not ts or not (tool_wrote_delay(f) or wrote and "apply" in plan):
                return best
            ini0 = _float(_ini_get(f, "video_start_time"))
            if ini0 is None:
                return best
            new = round(ini0 + ts["ms"], 2)
            if "tune" in plan:
                begin("tune", f"Fine-tune the delay ({ts['ms']:+.0f} ms)")
            log(f"The whole song is shifted by {ts['ms']:+.1f} ms ({ts['landed']} of {ts['counted']} windows agree "
                f"within {ts['mad']:.1f} ms): delay {ini0:.2f} -> {new:.2f} ms, then one check.")
            tok = safe.begin(f)                      # the new delay and its check are one step
            try:
                write_delay(f, new)
            except (OSError, ValueError) as e:
                safe.rollback(tok)
                log(f"Could not write the fine-tuned delay: {e}")
                if "tune" in plan:
                    end("tune", "done", "not written")
                return best
            res = check()
            m0 = (best.get("verify") or {}).get("miss_ms")
            m1 = ((res or {}).get("verify") or {}).get("miss_ms")
            if res and not stopped() and score(res) >= score(best) and m1 is not None and (m0 is None or m1 < m0):
                st_["tune"] = {"prev_ms": ini0, "new_ms": new, "ms": ts["ms"], "at": int(time.time()), "sig": video_sig(f)}
                msg = f"Fine-tuned the delay by {ts['ms']:+.0f} ms"
                log(f"{msg}: {vtxt(best)} -> {vtxt(res)}. Keeping it.")
                if "tune" in plan:
                    end("tune", "done", f"{ts['ms']:+.0f} ms, {vtxt(res)}")
                steps.append({"step": "fine-tune", "result": f"{ts['ms']:+.1f} ms, {vtxt(res)}", "prev_ms": ini0, "new_ms": new})
                hist_.append(f"{msg} -> {vtxt(res)}")
                safe.end(tok)
                return res
            back = safe.rollback(tok)
            if stopped() or not back:
                self.store_check(name, best)
                if "tune" in plan:
                    end("tune", "stopped" if stopped() else "failed")
                log("Stopped: the delay is as it was." if back else
                    "Another program has song.ini open: the delay is put back the next time RhythmSync starts.")
                return best
            log(f"Fine-tuning didn't check better ({vtxt(res) if res else 'check failed'}): the delay is back at {ini0:.2f} ms.")
            self.store_check(name, best)
            if "tune" in plan:
                end("tune", "done", "not better, delay put back")
            steps.append({"step": "fine-tune", "result": "not better, put back"})
            return best

        def finish(outcome, note, before=None, after=None):
            st = self.state.song(name)
            ref_ = au.fallback_ref(f)
            st["sync"] = {"at": int(time.time()), "outcome": outcome, "note": note, "steps": steps,
                          "audio": ref_.name if ref_ else None,
                          "sig": video_sig(f), "plan": job.plan, "before": before, "after": after}
            st.pop("stuck", None)
            if outcome in ("tried", "blocked"):
                info = song_info(self, name)
                r = rules.stuck_reason(f, info["title"], info["artist"], st.get("check"), outcome, note, steps,
                                       fp=self.current_fp(name))
                r["sig"] = video_sig(f)
                st["stuck"] = r
                note2 = f"Needs your ear: {r['reason']}"
                log(note2)
                if r.get("unclear"):
                    b = self.batches.get(job.meta.get("batch"))
                    if b is not None:
                        b["unclear"].append((0, name))    # listed in the summary; never asked automatically
            skip_rest("not run: Sync stopped at the step above" if outcome in ("blocked", "stopped")
                      else "not needed")
            job.meta["summary"] = (f"{before} → {after}" if before and after and before != after else note)[:160]
            log(f"\nSync result: {note}")
            job.status = "stopped" if stopped() else "done"
            self.state.save()

        def cut(tok):
            ok = safe.rollback(tok)
            return finish("stopped", "Stopped by you. " + ("The song is as it was before this step." if ok else
                                     "Another program has the video open: it is put back the next time RhythmSync starts."))

        t0 = time.time()
        if not (f / "video.mp4").is_file():
            return finish("skipped", "No video: nothing to sync (Next: Find video).")
        if (f / "different_version.txt").is_file():
            return finish("blocked", "Marked as a different version (different_version.txt). "
                                     "Sync never forces past that; check it by hand.")
        if au.strip_state(f)["stripped"]:
            return finish("blocked", "The video has no audio track (stripped), so it cannot be measured.")
        ref = au.fallback_ref(f)
        if ref is not None:
            log(f"No song.* or vocals.* audio here: syncing against {ref.name} (passed with --song).")
        if "apply" in plan:
            begin("apply")
            n0 = len(job.lines)
            rc, _ = run_sub(job, [str(TOOL), "--folder", str(f), "apply"] + au.song_args(f))
            if stopped():
                end("apply", "stopped")
                return finish("stopped", "Stopped by you.")
            ini = _ini_get(f, "video_start_time")
            steps.append({"step": "apply", "rc": rc, "ini": ini})
            if ini in (None, ""):
                # 2.1.1: a refusal is not the end. Decide the next step by its cause:
                # speed mismatch -> Fix (retime; it writes the delay), otherwise ->
                # Repair (dense measurement; it writes the delay), then Repair (chords).
                out = "".join(job.lines[n0:]).lower()
                if "speed mismatch with drift" in out:
                    cause, tries = "a speed mismatch (the video runs at a slightly different speed)", \
                        [("fix", [], "Fix speed")]
                elif "low confidence" in out:
                    cause, tries = "low confidence (the video's audio matches the song only weakly)", \
                        [("repair", [], "Repair"), ("repair", ["--chords"], "Repair by chords")]
                elif "measurements agreed" in out:
                    cause, tries = "the quick measurements disagree (repetitive audio, a live or other version)", \
                        [("repair", [], "Repair"), ("repair", ["--chords"], "Repair by chords")]
                else:
                    cause, tries = "the tool refused (see the log)", \
                        [("repair", [], "Repair"), ("repair", ["--chords"], "Repair by chords")]
                log(f"Apply refused: {cause}. Trying {' then '.join(t[2] for t in tries)} instead.")
                via = None
                for cmd, args, title in tries:
                    if _ini_get(f, "video_start_time") not in (None, ""):
                        break
                    plan["apply"]["title"] = f"Measure and apply → {title} (apply refused: {cause.split(' (')[0]})"
                    log(f"\n=== {title} (because apply refused) ===")
                    run_sub(job, [str(TOOL), "--folder", str(f), cmd] + au.song_args(f) + args)
                    if stopped():
                        end("apply", "stopped")
                        return finish("stopped", "Stopped by you.")
                    steps.append({"step": title + " after refused apply", "ini": _ini_get(f, "video_start_time")})
                    if _ini_get(f, "video_start_time") not in (None, ""):
                        via = title
                ini = _ini_get(f, "video_start_time")
                if ini in (None, ""):
                    end("apply", "failed", f"refused: {cause}; Fix/Repair could not write a delay either")
                    fp = self.current_fp(name)
                    return finish("blocked", f"No delay could be written: apply refused because of {cause}, and "
                                             f"{' and '.join(t[2] for t in tries)} could not set one either"
                                             + (f". Fingerprint: {rules.fp_line(fp)}" if fp else "") + ".")
                end("apply", "done", f"{ini} ms, written by {via} because apply refused ({cause.split(' (')[0]})")
            else:
                end("apply", "done", f"{ini} ms")
        begin("verify")
        best = check()
        if stopped():
            end("verify", "stopped")
            return finish("stopped", "Stopped by you.")
        if not best:
            end("verify", "failed")
            return finish("blocked", "The check failed (see the log).")
        start = vtxt(best)
        end("verify", "done", start)
        steps.append({"step": "verify", "result": start, "secs": round(time.time() - t0)})
        if score(best)[0] >= 3:
            t_hist = []
            best = tune(best, t_hist, wrote="apply" in plan)
            if stopped():
                return finish("stopped", "Stopped by you.")
            if t_hist:
                start2 = vtxt(best)
                return finish("good", f"{start} ; {t_hist[0]} ; final {start2}.", start, start2)
            if "apply" in plan and "written by" in str(plan["apply"].get("result", "")):
                return finish("good", f"No delay → {plan['apply']['result'].split(', ', 1)[1].split(' because')[0]} "
                                      f"set it → {start}.", "No delay", start)
            if "apply" in plan:
                return finish("good", f"Delay measured and applied → {start}.", "No delay", start)
            return finish("good", f"{start}: already good, nothing changed.", start, start)
        shape = best.get("shape")
        attempts = [("fix1", "verify2", "fix", [],
                     "Fix speed (the video drifts steadily)" if shape == "steady drift" else
                     f"Repair (the curve has {shape or 'no clear shape'})")]
        if shape == "steady drift":
            plan["fix1"]["tkind"] = "fix"
            plan["fix1"]["est"] = self.estimate("fix", name)
        else:
            attempts[0] = ("fix1", "verify2", "repair", [], attempts[0][4])
        attempts.append(("chords", "verify3", "repair", ["--chords"], "Repair by chords"))
        hist_ = [start]
        first_kept = False
        for key, vkey, cmd, args, title in attempts:
            if score(best)[0] >= 3:
                break
            before_sig = video_sig(f)
            tok = safe.begin(f)                 # the repair, its check and the decision to keep it are one step
            if key == "chords":          # 3.2.0: the chords animation: why the second try (Sync's own check)
                an_ = job.meta.setdefault("anim", {})
                an_["seq"] = an_.get("seq", 0) + 1
                an_["chords"] = {"via": "sync", "stage": "why", "status": "running", "at": time.time(),
                                 "seq": an_["seq"], "first": _chords_side_of(best), "repaired": first_kept}
            begin(key, title)
            t = time.time()
            rc, _ = run_sub(job, [str(TOOL), "--folder", str(f), cmd] + au.song_args(f) + args)
            if stopped():
                end(key, "stopped")
                return cut(tok)
            short = title.split(" (")[0]
            def chords_end(res_, kept_):
                c_ = (job.meta.get("anim") or {}).get("chords")
                if key != "chords" or not c_:
                    return
                job.meta["anim"]["seq"] += 1
                c_.update(second=_chords_side_of(res_) if res_ else None, changed=res_ is not None,
                          kept=kept_, stage="result", status="done", seq=job.meta["anim"]["seq"])
            if video_sig(f) == before_sig:
                chords_end(None, "first" if first_kept else "neither")
                log("No change was made (the tool refused or found nothing to do; see above).")
                end(key, "done", "no change")
                plan[vkey]["status"] = "skipped"
                plan[vkey]["result"] = "nothing changed"
                steps.append({"step": title, "result": "no change", "secs": round(time.time() - t)})
                hist_.append(f"{short}: no change")
                safe.end(tok)
                continue
            end(key, "done", "changed")
            begin(vkey, f"Check after {short.lower()}")
            res = check()
            if stopped():
                end(vkey, "stopped")
                return cut(tok)
            if res and score(res) > score(best):
                log(f"Better: {vtxt(best)} -> {vtxt(res)}. Keeping it.")
                end(vkey, "done", f"{vtxt(res)} (kept)")
                steps.append({"step": title, "result": f"kept, {vtxt(res)}", "secs": round(time.time() - t)})
                hist_.append(f"{short} -> {vtxt(res)} (kept)")
                best = res
                chords_end(res, "chords")
                first_kept = True
                safe.end(tok)
            else:
                got = vtxt(res) if res else "verify failed"
                chords_end(res, "first" if first_kept else "neither")
                end(vkey, "done", f"{got}: not better, undoing")
                log(f"\n=== Undo {short.lower()} ({got} is not better than {vtxt(best)}) ===")
                rc, _ = run_sub(job, [str(TOOL), "--folder", str(f), "restore"])
                if stopped():
                    return cut(tok)
                self.note_leftovers(name, job.lines[-60:])
                safe.end(tok)
                back = video_sig(f) == before_sig
                log("Back to the earlier video and delay." if back else
                    "WARNING: after the undo the video or delay is not exactly the earlier one.")
                steps.append({"step": title, "result": f"undone ({got})", "secs": round(time.time() - t),
                              "restored_exactly": back})
                hist_.append(f"{short} -> {got} (undone)")
                if back:
                    self.store_check(name, best)
                else:
                    best = check() or best
        best = tune(best, hist_)
        if stopped():
            return finish("stopped", "Stopped by you.")
        mins = (time.time() - t0) / 60
        note = " ; ".join(hist_) + f" ; final {vtxt(best)} ({mins:.1f} min)"
        if score(best)[0] >= 3:
            return finish("good", note, start, vtxt(best))
        return finish("tried", note + ". Still below 4 stars after everything Sync tries: watch the preview to decide.",
                      start, vtxt(best))

    # ---- batches (Sync all / Verify all / Finish): summary + capped auto-ask
    def _batch_progress(self, bid, job):
        b = self.batches[bid]
        if job.kind in ("sync", "check", "finish") or (job.kind == "tool" and b["kind"] == "search"
                                                        and "retrying" not in (job.meta.get("summary") or "")):
            if job.song not in b["done"]:
                b.setdefault("order", []).append(job.song)      # 2.24.0: finish order, for the batch-finish animation
            b["done"].add(job.song)
        if len(b["done"]) < len(b["songs"]) or b.get("closed"):
            return
        b["closed"] = True
        # Unclear songs are listed with a recommendation
        self.add_summary(b, [], [n for _s, n in b["unclear"]])

    def add_summary(self, b, asked=(), not_asked=()):
        rows, counts = [], {}
        for n in b["songs"]:
            try:
                i = song_info(self, n)
            except ValueError:
                continue
            counts[i["bucket"]] = counts.get(i["bucket"], 0) + 1
            st = self.state.song(n)
            sy = st.get("sync") or {}
            rows.append({"name": n, "title": i["title"], "artist": i["artist"], "before": b["before"].get(n),
                         "after": i.get("verdict") or "Not checked", "bucket": i["bucket"],
                         "before_score": (b.get("before_score") or {}).get(n), "after_score": i.get("score"),
                         "what": sy.get("note") if sy.get("at", 0) >= b["started"] else "",
                         "stuck": (i.get("stuck") or {}).get("reason"),
                         "stuck_tag": (i.get("stuck") or {}).get("tag"),
                         "order": (b.get("order") or []).index(n) if n in (b.get("order") or []) else None})
        summ = {"id": b["id"], "kind": b["kind"], "at": int(time.time()), "started": int(b["started"]),
                "secs": round(time.time() - b["started"]), "rows": rows, "counts": counts,
                "auto_asked": list(asked), "not_asked": list(not_asked), "extra": b.get("extra")}
        with self.state.lock:
            self.state.data["summaries"].append(summ)
            self.state.data["summaries"] = self.state.data["summaries"][-20:]
        self.state.save()

    # ---- "no video" decision (2.6.0)
    def lock_novideo(self, names, lock=True):
        """Lock: the song is decided as no video. A video.mp4 is set aside as
        video.rejected*.mp4 (a rename, never a delete); Unlock puts it back."""
        out = []
        for n in names:
            f = self.folder(n)
            st = self.state.song(n)
            with self.song_lock(n):
                if self.jobs.active_for(n):
                    raise ValueError(f"{n} has a job queued or running: wait for it first")
                if lock:
                    if st.get("novideo_locked"):
                        continue
                    parked = None
                    v = f / "video.mp4"
                    if v.is_file():
                        i = 0
                        while (f / f"video.rejected{i or ''}.mp4").exists():
                            i += 1
                        parked = f"video.rejected{i or ''}.mp4"
                        v.rename(f / parked)
                    st["novideo_locked"] = {"at": int(time.time()), "parked": parked}
                    self.hist(n, "No video wanted", "done",
                              f"video.mp4 -> {parked} (Unlock puts it back)" if parked else "locked")
                else:
                    lk = st.pop("novideo_locked", None)
                    if not lk:
                        continue
                    note = "unlocked"
                    pk = lk.get("parked")
                    if pk and (f / pk).is_file() and not (f / "video.mp4").exists():
                        (f / pk).rename(f / "video.mp4")
                        note = f"unlocked; {pk} -> video.mp4"
                    self.hist(n, "Unlocked (no video decision removed)", "done", note)
                out.append(n)
        self.state.save()
        return out

    def search_candidates(self, include_with_video=False, again=False):
        """Songs the Search videos button would search, and the ones it skips."""
        todo, skipped = [], 0
        for n in list_songs(self.working):
            st = self.state.song(n)
            if st.get("novideo_locked") or self.is_done(n):
                continue
            i = song_info(self, n)
            want = not i["has_video"] or (include_with_video and (
                i.get("verdict") in ("Poor", "Fair") or i.get("stuck") or i.get("blocked")) and not i.get("anchored_stamp"))
            if not want:
                continue
            if not again and (st.get("search") or {}).get("ranked") is not None and not st.get("search_error"):
                skipped += 1
                continue
            todo.append(n)
        return todo, skipped

    def queue_search_all(self, include_with_video=False, again=False):
        threading.Thread(target=gpu_worker_quit, daemon=True).start()     # frees the graphics memory
        names, _sk = self.search_candidates(include_with_video, again)
        if not names:
            return []
        bid = self.new_batch("search", names)
        tmp = HERE / "tmp"
        tmp.mkdir(exist_ok=True)
        ids = []
        for n in names:
            rp = tmp / f"search_{int(time.time() * 1000)}_{len(ids)}.json"
            j = self.queue_tool(n, "video-search", ["--limit", "8", "--fresh", "--report", str(rp)],
                                "Search for videos", "search", "search", {"batch": bid})
            ids.append(j.id)
        return ids

    # ---- bad videos
    @staticmethod
    def _wait_or_stop(job, secs):
        end = time.time() + secs
        while time.time() < end and not job.meta.get("stopped"):
            time.sleep(0.5)

    def run_download(self, job):
        """The user picked a result (or pasted a link): keep the current video as
        video.rejected*.mp4 and remember its link, download, then Sync."""
        name = job.song
        f = self.working / name
        st = self.state.song(name)
        p = job.plan[0]
        p["status"] = "running"
        p["started"] = time.time()
        v = f / "video.mp4"
        moved = new_rej = None
        tok = safe.begin(f)
        if v.is_file():
            url = _source_url(f)
            if url:
                rej = st.setdefault("rejected_urls", [])
                if url not in rej:
                    rej.append(url)
                    new_rej = url
            i = 0
            while True:
                moved = f / (f"video.rejected{i or ''}.mp4")
                if not moved.exists():
                    break
                i += 1
            v.rename(moved)
            job.lines.append(f"Kept the old video as {moved.name} (until cleanup).\n")
        args = ["--download-url", job.meta["url"]] if job.meta.get("url") else ["--download", str(job.meta["idx"])]
        job.meta["anim"] = {"seq": 1, "dl": {"part": 0, "pct": 0.0, "idx": job.meta.get("idx"), "url": job.meta.get("url"),
                                             "at": time.time()}}
        # 2.10.1: a short pause after the previous download (YouTube refuses more often when they come close)
        gap = DL_GAP_S - (time.time() - getattr(self, "_last_download_end", 0))
        if gap > 0:
            job.lines.append(f"Waiting {gap:.0f} s after the previous download.\n")
            self._wait_or_stop(job, gap)
        # 2.10.1: a failed download is tried again after 20 s and 60 s when the error looks temporary
        # (HTTP 403 / 429 / 5xx, network, "not a bot" check); a video that is gone is not retried
        ok, tries, why = False, 0, ""
        while not job.meta.get("stopped"):
            tries += 1
            n0 = len(job.lines)
            rc, _ = run_sub(job, [str(TOOL), "--folder", str(f), "video-search"] + args)
            ok = (f / "video.mp4").is_file()
            if ok or job.meta.get("stopped"):
                break
            out = "".join(job.lines[n0:])
            why = _download_error(out)
            if self.note_youtube("download", out):       # 3.10.6: trying again makes the block last longer
                break
            if not _download_retryable(out) or tries > len(DL_RETRY_WAITS):
                break
            wait = DL_RETRY_WAITS[tries - 1]
            job.lines.append(f"\nDownload failed ({why}). Trying again in {wait:.0f} s "
                             f"(attempt {tries + 1} of {len(DL_RETRY_WAITS) + 1}).\n")
            self._wait_or_stop(job, wait)
        self._last_download_end = time.time()
        if not ok and not job.meta.get("stopped"):
            job.lines.append(f"\nDownload failed after {tries} attempt(s) ({why or 'see above'}). "
                             + ("YouTube is refusing it for now: try again later, or update yt-dlp "
                                "(python -m pip install -U yt-dlp).\n" if _download_retryable("".join(job.lines))
                                else "This video cannot be downloaded: pick another one.\n"))
            job.meta["summary"] = f"download failed after {tries} attempt(s): {why or 'see the log'}"
            if _YT_BLOCK.search(out):
                job.meta["summary"] = YT_BLOCK_TEXT
        elif ok:
            self.note_youtube("download", None)
        ok = (f / "video.mp4").is_file() and not job.meta.get("stopped")
        if ok:
            safe.end(tok)
        else:
            if new_rej in st.get("rejected_urls", []):
                st["rejected_urls"].remove(new_rej)
            if safe.rollback(tok) and moved is not None:
                job.lines.append(f"{'Stopped' if job.meta.get('stopped') else 'Download failed'}: "
                                 "the previous video is back as video.mp4.\n")
        job.status = "stopped" if job.meta.get("stopped") else ("done" if ok else "failed")
        p["status"] = job.status
        p["secs"] = round(time.time() - p["started"], 1)
        if ok:
            self.learn("download", p["secs"], name)
            st.pop("stuck", None)
            st.pop("ear_note", None)
            job.meta["summary"] = "downloaded; syncing"
            if not job.meta.get("stopped"):
                vt = cfg.video_type()
                job.meta["waiting"] = "Downloaded. Converting the video if it isn't your video type"
                rc2, r2 = run_sub(job, [ME, "--helper", "hevc", str(f), vt, "auto"])
                if (r2 or {}).get("changed"):
                    job.meta["summary"] = f"downloaded, {cfg.VIDEO_TYPES[vt]} ({r2.get('pct')} % of the size); syncing"
                elif (r2 or {}).get("why") and not r2["why"].startswith("already"):
                    job.meta["summary"] = f"downloaded (kept as it is: {r2['why']}); syncing"
            if job.meta.get("stopped"):              # Stop while it was converting: the download stays
                job.meta["summary"] = "downloaded; stopped before Sync"
            else:
                self.queue_sync(name)

    def park_video(self, name):
        f = self.folder(name)
        v = f / "video.mp4"
        if not v.is_file():
            raise ValueError("no video.mp4 to move aside")
        i = 0
        while True:
            dst = f / (f"video.parked{i or ''}.mp4")
            if not dst.exists():
                break
            i += 1
        v.rename(dst)
        self.hist(name, "Set the video aside", "done", f"video.mp4 -> {dst.name}")
        self.state.save()
        return dst.name

    def unpark_video(self, name, fname):
        f = self.folder(name)
        if not re.fullmatch(r"video\.(parked|rejected)\d*\.mp4", fname or ""):
            raise ValueError("not a parked or rejected video")
        if (f / "video.mp4").exists():
            raise ValueError("this song already has a video.mp4")
        (f / fname).rename(f / "video.mp4")
        self.hist(name, "Bring video back", "done", f"{fname} -> video.mp4")
        self.state.save()

    # ---- finish: the last step, done inside the song's own folder
    def finish_plan(self, names):
        """What Finish would work on, and why a song can't be finished yet."""
        out = []
        for n in names:
            f = self.folder(n)
            i = song_info(self, n)
            left = mv.leftovers(f)
            v = f / "video.mp4"
            row = {"name": n, "title": i["title"], "artist": i["artist"], "verdict": i.get("verdict"),
                   "score": i.get("score"), "ear": i.get("ear"),
                   "ok": True, "notes": [], "confirm": False, "done": i["bucket"] == "done",
                   "has_video": i["has_video"], "sound": i["has_video"] and not i["audio_stripped"],
                   "video_len": _media_len(v) if i["has_video"] else None,
                   "song_len": _song_len(f, self.state.song(n).get("check")),
                   "video_bytes": v.stat().st_size if i["has_video"] else 0,
                   "left_n": len(left), "left_bytes": sum(mv.size_of(x) for x in left)}
            out.append(row)
            m = i.get("measured_ms")
            if i.get("con"):
                self._finish_con_row(row, i["con"])
            if not row["ok"]:
                pass
            elif i.get("alt_video"):
                row["ok"] = False
                row["notes"].append(f"the video is {i['alt_video']}: use Convert to video.mp4 on the song page first")
            elif not i["has_video"]:
                row["ok"] = False
                row["notes"].append("no video, so there is nothing to finish")
            elif i["audio_stripped"] and not (i.get("con") and i["delay_ms"] is not None):
                row["notes"].append("the video has no sound any more, so only the leftovers can be cleaned up")
            elif i.get("no_delay") and i.get("ear") and m is not None:
                # the preview the ear check used was built with the measured delay
                row["write_delay_ms"] = m
                row["notes"].append(f"will write the measured delay {m / 1000:+.2f} s that your ear check used "
                                    "(song.ini has no delay: Sync could not write one)")
            elif i.get("no_delay"):
                row["ok"] = False
                row["can_force_ms"] = m
                row["notes"].append("no delay in song.ini yet: Sync it first"
                                    + (", use the measured delay" if m is not None else "") + ", or pick another video")
            if row["ok"] and (row["sound"] or row.get("con")) and i.get("verdict") not in ("Excellent", "Good") and not i.get("ear") \
                    and not i.get("anchored_stamp"):
                row["confirm"] = True
                row["notes"].append(f"{sco.text(i.get('score'), (i.get('check') or {}).get('windows'))}, and you haven't said it sounds right yet: listen first, or confirm it when you finish")
        return out

    def queue_finish(self, names, trim, strip, clean, confirmed_extra=False):
        rows = [r for r in self.finish_plan(names) if r["ok"]]
        if rows and not (trim or strip or clean) and not all(r.get("con") for r in rows):
            raise ValueError("choose at least one thing to do")
        if not rows:
            raise ValueError("none of these songs can be finished yet")
        if any(r["confirm"] for r in rows) and not confirmed_extra:
            raise ValueError("some songs have 3 stars or fewer and you haven't said they sound right: confirm them first")
        bid = self.new_batch("finish", [r["name"] for r in rows])
        j = Job("finish", "", f"Finish {len(rows)} song{'' if len(rows) == 1 else 's'}", [],
                {"act": "finish", "rows": rows, "batch": bid, "tkind": "finish",
                 "trim": bool(trim), "strip": bool(strip), "clean": bool(clean)})
        j.plan = [{"title": f"Finish {r['name']}", "tkind": "finish", "status": "pending",
                   "est": self.estimate("finish", r["name"])} for r in rows]
        j.meta["est"] = sum(p["est"] for p in j.plan)
        return self.jobs.add(j)

    def run_finish(self, job):
        """Per song: the new video is made in a temporary folder and checked, then it takes the place of video.mp4 in
        the song's own folder. The video it replaces becomes a backup there, or goes to the Recycle Bin with the other
        leftovers when Clean up is on. A failure leaves the song as it was."""
        root = self.working / FINISH_TMP
        finished, results = [], []
        for p, r in zip(job.plan, job.meta["rows"]):
            if job.meta.get("stopped"):
                p["status"] = "stopped"
                continue
            name = r["name"]
            p["status"] = "running"
            p["started"] = time.time()
            job.lines.append(f"\n=== Finish {name} ===\n")
            res = {"name": name, "title": r["title"], "ok": False, "did": []}
            with self.song_lock(name):
                try:
                    row = self.finish_plan([name])[0]            # checked again right before it is changed
                    if not row["ok"]:
                        raise RuntimeError("; ".join(row["notes"]))
                    res["did"] = self._finish_one(job, name, row, root)
                    res["con"] = row.get("con")
                    res["ok"] = True
                    p["status"], p["result"] = "done", ", ".join(res["did"]) or "nothing needed changing"
                    p["secs"] = round(time.time() - p["started"], 1)
                    self.learn("finish", p["secs"], name)
                    self.hist(name, "Finished", "done", p["result"])
                    finished.append(name)
                except Exception as e:
                    stopped = job.meta.get("stopped")
                    res["error"] = ("stopped" if stopped else "another program has the video open: close it and try again"
                                    if isinstance(e, PermissionError) else str(e)[:300])
                    p["status"], p["result"] = ("stopped" if stopped else "failed"), res["error"]
                    job.lines.append(f"NOT finished, the song is as it was: {res['error']}\n")
                    self.hist(name, "Finish failed", "failed", res["error"])
                results.append(res)
                self.state.save()
        try:
            root.rmdir()
        except OSError:
            pass
        job.status = "stopped" if job.meta.get("stopped") else "done" if finished else "failed"
        job.meta["summary"] = f"{len(finished)} of {len(job.plan)} finished"
        b = self.batches.get(job.meta.get("batch"))
        if b is not None:
            b["extra"] = {"finished": finished, "results": results}
            b["songs"] = []
            self.add_summary(b)
            b["closed"] = True

    def _finish_one(self, job, name, row, root):
        f = self.working / name
        did = []
        log = lambda x: job.lines.append(x + "\n")    # noqa: E731
        made = self._finish_con(job, f, row, root, did, log) if row.get("con") else None
        work = not made and row["sound"] and (job.meta["trim"] or job.meta["strip"] or row.get("write_delay_ms") is not None)
        if work:
            root.mkdir(exist_ok=True)
            stage = mv.unique_dir(root, name)
            try:
                mv.stage_song(f, stage)
                if row.get("write_delay_ms") is not None:
                    want = float(row["write_delay_ms"])
                    run_sub(job, [str(TOOL), "--folder", str(stage), "apply", "--force"] + au.song_args(stage))
                    got = _float(_ini_get(stage, "video_start_time"))
                    if got is None or abs(got - want) > 5:
                        raise RuntimeError("the measured delay could not be written into song.ini")
                    did.append("delay written")
                before = video_sig(stage)["video"]
                if job.meta["trim"]:
                    rc, _r = run_sub(job, [str(TOOL), "--folder", str(stage), "trim"] + au.song_args(stage))
                    if rc != 0:
                        raise RuntimeError("the video could not be trimmed (see the log)")
                    if video_sig(stage)["video"] != before:
                        did.append(f"trimmed from {_clock(row['video_len'])} to {_clock(_media_len(stage / 'video.mp4'))}")
                if job.meta["strip"]:
                    au.strip_video_audio(stage)
                    if au.has_audio(stage / "video.mp4") is not False:
                        raise RuntimeError("the video's sound could not be removed")
                    did.append("sound removed")
                if job.meta.get("stopped"):
                    raise RuntimeError("stopped")
                if not _media_len(stage / "video.mp4"):
                    raise RuntimeError("the new video can't be read")
                old = video_sig(f)
                if video_sig(stage) != old:
                    tok = safe.begin(f)
                    kept = mv.put_back(stage, f)
                    safe.end(tok)
                    self._carry_check(name, old, video_sig(f))
                    log(f"The new video is in place; the one before it is {kept}")
            finally:
                shutil.rmtree(stage, ignore_errors=True)    # our own temporary copy
        if job.meta["clean"]:
            left = mv.leftovers(f)
            if left:
                size = sum(mv.size_of(x) for x in left)
                ok, err = mv.recycle(left)
                for x in ok:
                    log(f"Recycle Bin: {x}")
                for x in err:
                    log(f"Could not move: {x}")
                if ok:
                    did.append(f"{len(ok)} leftover file{'' if len(ok) == 1 else 's'} moved to the Recycle Bin "
                               f"({(size - sum(mv.size_of(x) for x in left if x.exists())) / 1024 ** 2:.0f} MB)")
                if err:
                    did.append(f"{len(err)} leftover file{'' if len(err) == 1 else 's'} could not be moved to the "
                               "Recycle Bin and stayed in the song's folder")
                self.state.song(name).pop("undo_leftovers", None)
        st = self.state.song(name)
        st["done"] = {"at": int(time.time()), "sig": video_sig(f)}
        if made:
            st["done"]["con_video"] = made
        return did

    def _carry_check(self, name, old, new):
        """Finish cuts the video and moves the delay by exactly that much, so the last check still holds: it is kept
        for the finished video, with its delay curve moved along."""
        st = self.state.song(name)
        a, b = _float(old["ini"]), _float(new["ini"])
        if sco.is_anchored(self.working / name, old["video"], a):
            sco.mark_anchored(self.working / name, new["video"], b, "finished")
        for k in ("check", "sync", "panel"):
            c = st.get(k)
            if not c or c.get("sig") != old:
                continue
            c["sig"] = new
            if k == "check" and a is not None and b is not None and a != b:
                if c.get("ini_ms") is not None:
                    c["ini_ms"] = b
                for r in (c.get("dense") or {}).get("rows") or []:
                    if r[1] is not None:
                        r[1] = round(r[1] + b - a, 1)

    # ---- Rock Band CONs (con_support.py): only ever read; Finish builds the delay into a video beside the CON
    def con_scan(self):
        """CONs dropped into the Working folder: read each new or replaced one once (a job). Cheap: a CON is
        recognised by its first 4 bytes, and a file already looked at is skipped while its size/time stay."""
        cons = self.state.data.setdefault("cons", {})
        seen = getattr(self, "_con_seen", None)
        if seen is None:
            seen = self._con_seen = {}
        queued = []
        try:
            files = [p for p in self.working.iterdir() if p.is_file() and not p.name.startswith(".")]
        except OSError:
            return queued
        names = {p.name for p in files}
        self._con_covers(cons, names)
        for n in set(seen) - names:
            seen.pop(n)                                  # moved away: read again if it comes back
        for n in [n for n, r in cons.items() if n not in names
                  and not any(s.get("folder") and (self.working / s["folder"]).is_dir() for s in r.get("songs") or [])]:
            cons.pop(n)                                  # the CON and its work folders are gone
        if not any(j.kind == "conimport" and j.status == "running" for j in list(self.jobs.items)):
            for p in self.working.glob(cs.READING + "*"):
                shutil.rmtree(p, ignore_errors=True)     # our own half-read copy, left by Stop
        for p in files:
            if p.suffix.lower() in (".json", ".tmp", ".txt", ".ini", ".mp4", ".mov", ".webm", ".mkv", ".ogg",
                                    ".mp3", ".wav", ".opus", ".png", ".jpg", ".jpeg", ".zip", ".7z", ".rar"):
                continue
            try:
                sig = cs.con_signature(p)
            except OSError:
                continue
            rec = cons.get(p.name) or {}
            gone = [s for s in rec.get("songs") or [] if not s.get("error") and not (self.working / s["folder"]).is_dir()]
            if seen.get(p.name) == sig and not gone:
                continue
            try:
                with open(p, "rb") as fh:
                    fh.read(1)
            except OSError:                              # still being copied: looked at again when it is complete
                continue
            seen[p.name] = sig
            if not cs.is_con(p):
                continue
            if rec.get("sig") == sig and (rec.get("songs") or rec.get("error")) and not gone:
                continue
            if any(j.kind == "conimport" and j.meta.get("con") == str(p) and j.status in ("queued", "running")
                   for j in list(self.jobs.items)):
                continue
            j = Job("conimport", "", f"Read the Rock Band CON {p.name}",
                    [str(CON_PY), "extract", str(p), "--working", str(self.working)],
                    {"act": "conimport", "tkind": "conimport", "con": str(p), "con_name": p.name, "sig": sig,
                     "low_priority": True, "est": 20})
            j.plan = [{"title": f"Read {p.name}", "tkind": "conimport", "status": "pending", "est": 20}]
            self.jobs.add(j)
            queued.append(j.id)
        return queued

    def _con_covers(self, cons, names):
        """3.10.3: the album covers of songs that were read from a CON before covers were: once each, in the background."""
        done = self.__dict__.setdefault("_covers_done", set())
        todo = []
        for n, rec in list(cons.items()):
            for s in rec.get("songs") or [] if n in names else []:
                k = (n, s.get("folder"), tuple(rec.get("sig") or ()))
                if s.get("folder") and not s.get("error") and k not in done:
                    done.add(k)
                    todo.append((self.working / n, self.working / s["folder"], rec.get("sig")))

        def run():
            for con, folder, sig in todo:
                try:
                    with self.song_lock(folder.name):
                        if cs.con_signature(con) == sig:
                            cs.add_cover(con, folder)
                except Exception as e:
                    print(f"cover of {folder.name}: {e!r}", flush=True)
        if todo:
            threading.Thread(target=run, daemon=True).start()

    def con_import_done(self, job):
        """After a conimport job: what each song of the CON became (a work folder, or why not)."""
        res = []
        for ln in "".join(job.lines).splitlines():
            if ln.startswith("CONRESULT "):
                try:
                    res.append(json.loads(ln[10:]))
                except ValueError:
                    pass
        name = job.meta["con_name"]
        rec = {"sig": job.meta["sig"], "at": int(time.time()), "songs": [], "error": None}
        for r in res:
            if r.get("short") is None:          # the whole CON could not be read
                rec["error"], rec["why"] = r.get("error"), r.get("why")
                continue
            rec["songs"].append({k: r.get(k) for k in ("short", "folder", "title", "artist", "error", "why")})
            if not r.get("error") and r.get("folder") and (self.working / r["folder"]).is_dir():
                st = self.state.song(r["folder"])
                st.setdefault("origin", {"how": f"read from the Rock Band CON {name}"})
                self.hist(r["folder"], f"Read from the CON {name}", "done", r.get("short") or "")
        if job.status == "stopped":
            rec["error"], rec["why"] = "stopped", "you stopped it before it was read"
        elif not res:
            rec["error"], rec["why"] = "damaged", "the CON could not be read (see the job's log)"
        with self.state.lock:
            self.state.data.setdefault("cons", {})[name] = rec
        ok = [s for s in rec["songs"] if not s.get("error")]
        bad = [s for s in rec["songs"] if s.get("error")]
        job.meta["summary"] = (f"{len(ok)} song{'' if len(ok) == 1 else 's'} ready to work on" if ok else "nothing could be read") + \
            (f"; {len(bad)} not: {bad[0]['why']}" if bad else "") + (f" ({rec['why']})" if rec.get("error") else "")
        self.state.save()

    def con_problems(self):
        """CONs in the Working folder that could not be used, with the reason (shown above the song list)."""
        out = []
        for n, rec in (self.state.data.get("cons") or {}).items():
            if not (self.working / n).is_file():
                continue
            if rec.get("error"):
                out.append({"file": n, "why": rec.get("why") or rec["error"], "kind": rec["error"]})
            for s in rec.get("songs") or []:
                if s.get("error"):
                    out.append({"file": n, "song": f"{s.get('artist')} - {s.get('title')}".strip(" -"),
                                "why": s.get("why") or s["error"], "kind": s["error"]})
        return out

    def con_reread(self, file):
        if file not in (self.state.data.get("cons") or {}):
            raise ValueError("this CON is not in the list any more")
        self.state.data["cons"].pop(file)
        self._con_seen.pop(file, None)
        return self.con_scan()

    def con_of(self, name, folder=None, st=None):
        """The CON facts of a work folder (None for a normal song folder)."""
        folder = folder or (self.working / name)
        m = cs.read_marker(folder)
        if not m:
            return None
        st = st if st is not None else self.state.song(name)
        rec = (self.state.data.get("cons") or {}).get(m["con_name"]) or {}
        multi = len(rec.get("songs") or []) > 1
        d = st.get("done")
        there = con_video_there(folder, d)
        return {"file": m["con_name"], "short": m["short"], "multi": multi,
                "present": (self.working / m["con_name"]).is_file(),
                "video_name": cs.video_name_for(m["con_name"], m["short"], multi),
                "made": there, "current": there and d.get("sig") == video_sig(folder),
                "plan": d["con_video"].get("plan") if there else None}

    def _finish_con_row(self, row, con):
        """What Finish does with a song from a CON, and what stands in the way."""
        row["con"] = {"file": con["file"], "video": con["video_name"]}
        src = self.working / con["file"]
        if not con["present"]:
            row["ok"] = False
            row["notes"].append(f"the CON {con['file']} is no longer in the Working folder: put it back to finish this song")
            return
        cons = self.state.data.get("cons") or {}
        if (cons.get(con["file"]) or {}).get("sig") != cs.con_signature(src):
            row["ok"] = False
            row["notes"].append(f"the CON {con['file']} changed since it was read: it is being read again, so wait a moment")
            return
        first = [p.name for p in cs.videos_that_win(self.working, con["file"], con["short"], con["video_name"])]
        if first:
            row["ok"] = False
            row["notes"].append(f"{first[0]} is beside the CON and YARG would play it instead: move it to another folder first")
            return
        row["notes"].append(f"makes {con['video_name']} beside the CON, with the delay built in and no sound")
        if con["multi"]:                    # YARG looks for the short name first, for every CON in a folder
            other = [n for n, r in cons.items() if n != con["file"] and (self.working / n).is_file()
                     and any(s.get("short") == con["short"] for s in r.get("songs") or [])]
            if other:
                row["notes"].append(f"{other[0]} has the same song: keep the two CONs in different folders in your game, or "
                                    "YARG plays this video for both")

    def _finish_con(self, job, f, row, root, did, log):
        """Makes the video for a CON song and puts it beside the CON. The CON, the synced video and song.ini stay."""
        name, out = f.name, self.working / row["con"]["video"]
        if out.resolve().parent != self.working.resolve():
            raise RuntimeError("the video for the CON would be saved outside the Working folder")
        if row.get("write_delay_ms") is not None:
            run_sub(job, [str(TOOL), "--folder", str(f), "apply", "--force"] + au.song_args(f))
            got = _float(_ini_get(f, "video_start_time"))
            if got is None or abs(got - float(row["write_delay_ms"])) > 5:
                raise RuntimeError("the measured delay could not be written")
            did.append("delay written")
        old = self.state.song(name).get("done")
        ours = con_video_there(f, old)
        sig = video_sig(f)
        if ours and old.get("sig") == sig:
            log(f"{out.name} is already up to date")
            return old["con_video"]
        root.mkdir(exist_ok=True)
        stage = mv.unique_dir(root, name)
        stage.mkdir()
        try:
            rc, plan = run_sub(job, [str(CON_PY), "bake", "--video", str(f / "video.mp4"), "--out", str(stage / "v.mp4"),
                                     "--delay", str(sig["ini"]), "--song-length", str(cs.song_length_s(f)),
                                     "--self-check", str(f)])
            if job.meta.get("stopped"):
                raise RuntimeError("stopped")
            if rc or not plan or plan.get("failed") or not (stage / "v.mp4").is_file():
                raise RuntimeError("the video for the CON could not be made, or did not line up (see the log)")
            if video_sig(f) != sig:
                raise RuntimeError("the video or delay changed while it was being made")
            if out.exists() and not ours:
                ok, err = mv.recycle([out])
                if out.exists():
                    raise RuntimeError(f"the old {out.name} could not be moved to the Recycle Bin")
                did.append(f"the old {out.name} to the Recycle Bin")
            os.replace(stage / "v.mp4", out)
        finally:
            shutil.rmtree(stage, ignore_errors=True)        # our own temporary copy
        s = out.stat()
        did.append(f"{out.name} made beside the CON")
        return {"name": out.name, "sig": [s.st_size, int(s.st_mtime)], "plan": plan}

    # ---- cleanup
    def cleanup_list(self):
        return mv.cleanup_items(self.working, self.state.data, {n for n in all_songs(self.working) if self.is_done(n)})

    def queue_cleanup(self, paths):
        allowed = {i["path"]: i for i in self.cleanup_list()}
        bad = [p for p in paths if p not in allowed]
        if bad:
            raise ValueError("not on the cleanup list: " + bad[0])
        j = Job("cleanup", "", f"Cleanup: {len(paths)} item(s) to the Recycle Bin", [],
                {"act": "cleanup", "paths": paths, "tkind": "cleanup"})
        j.plan = [{"title": "Move to the Recycle Bin", "tkind": "cleanup", "status": "pending", "est": 10}]
        return self.jobs.add(j)

    def run_cleanup(self, job):
        p = job.plan[0]
        p["status"] = "running"
        p["started"] = time.time()
        allowed = {i["path"]: i for i in self.cleanup_list()}
        paths = [x for x in job.meta["paths"] if x in allowed]
        ok, err = mv.recycle(paths)
        for x in ok:
            job.lines.append(f"Recycle Bin: {x}\n")
        for e in err:
            job.lines.append(f"Could not move: {e}\n")
        for n in all_songs(self.working):
            st = self.state.song(n)
            if st.get("undo_leftovers"):
                st["undo_leftovers"] = [x for x in st["undo_leftovers"] if (self.working / n / x).exists()]
        p["status"] = "done" if not err else "failed"
        p["secs"] = round(time.time() - p["started"], 1)
        job.status = p["status"]
        job.meta["summary"] = f"{len(ok)} item(s) moved to the Recycle Bin" + (f", {len(err)} failed" if err else "")
        self.state.save()


# ------------------------------------------------------------------ listen-queue clips (second worker)

def audio_stamp(folder):
    """Sizes + times of the song's audio files: part of a preview's cache key."""
    out = []
    try:
        for p in sorted(Path(folder).iterdir(), key=lambda p: p.name):
            if p.is_file() and p.suffix.lower() in au.AUDIO_EXTS:
                s = p.stat()
                out.append([p.name, s.st_size, int(s.st_mtime)])
    except OSError:
        pass
    return out


def preview_sig(folder):
    """Cache key of a preview clip (2.3.0): video size+time, the delay and the
    audio files, so a clip is never reused after any of them changes."""
    return dict(video_sig(folder), audio=audio_stamp(folder))


def _kill_tree(proc):
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


class BgPreviews:
    """2.3.0: builds the Full mix full-song preview of every Working song in
    the background, one at a time, at low priority, under the same cache name
    the panel's Full song button uses (so a later click is instant).
    - Off/On is the 'bg_previews' setting (kept in the state file).
    - Pauses while any job is queued or running, or listen-queue clips are
      being built; a clip that was half way is stopped and its half-written
      file removed. Resumes once the queue has been empty for a few seconds.
    - Never builds the same clip twice (the name holds video, delay and audio).
    - Skips songs with no video, finished songs, and songs with no delay or no usable audio.
    - Stops (does not delete) when its clips reach the size cap."""
    IDLE_S = 5.0

    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.state = "starting"
        self.current = None
        self.skipped = {}
        self.failed = {}            # cache name -> error (not retried for the same video/delay/audio)
        self.idle_since = None
        self.counts = {"built": 0, "total": 0, "todo": 0}
        threading.Thread(target=self._run, daemon=True).start()

    def enabled(self):
        return not self.app.closing and bool(self.app.state.data["settings"].get("bg_previews", True))

    def cap_bytes(self):
        return float(self.app.state.data["settings"].get("bg_cap_gb", 50)) * 1024 ** 3

    def _busy(self):
        j = self.app.jobs
        with j.lock:
            if any(x.status in ("queued", "running") for x in j.items):
                return "a job is running"
        c = self.app.clips.status()
        if c["current"] or c["queued"]:
            return "listen-queue clips first"
        return None

    def cache_bytes(self):
        total = 0
        for n in all_songs(self.app.working):
            sp = self.app.working / n / "sync_preview"
            for c in self.app.state.song(n).get("clips_made", []):
                if c.get("bg") and (sp / c["file"]).is_file():
                    total += (sp / c["file"]).stat().st_size
        return total

    def status(self):
        with self.lock:
            return {"on": self.enabled(), "state": self.state, "current": self.current,
                    "built": self.counts["built"], "total": self.counts["total"], "todo": self.counts["todo"],
                    "skipped": dict(self.skipped)}

    def plan(self):
        """[(song, cache name)] still to build, plus the counts and skip reasons."""
        todo, skipped, built, total = [], {}, 0, 0
        for n in list_songs(self.app.working):
            f = self.app.working / n
            if not (f / "video.mp4").is_file():
                skipped[n] = "no video"
                continue
            if self.app.is_done(n):
                skipped[n] = "finished"
                continue
            if _ini_get(f, "video_start_time") in (None, ""):
                skipped[n] = "no delay set yet"
                continue
            if not au.usable_audio(f):
                skipped[n] = "no usable song audio"
                continue
            total += 1
            st_ = self.app.state.song(n)
            chk = st_.get("check") or {}
            verdict = chk.get("verdict") if chk.get("sig") == video_sig(f) else None
            vsf = video_sig(f)
            prio = 3 if (st_.get("ear") or verdict == "Excellent"
                         or sco.is_anchored(f, vsf["video"], _float(vsf["ini"]))) else {"Good": 2, "Fair": 1}.get(verdict, 0)
            name = clip_name("full", None, "full", False, preview_sig(f))
            if (f / "sync_preview" / name).is_file():
                built += 1
            elif name in self.failed:
                skipped[n] = "build failed: " + self.failed[name][:120]
            else:
                todo.append((prio, n, name))
        # 2.8.0: worst first; Excellent and ear-ticked songs last
        todo = [(n, name) for _p, n, name in sorted(todo, key=lambda x: (x[0], x[1].lower()))]
        return todo, skipped, built, total

    def _set(self, state, current=None):
        with self.lock:
            self.state, self.current = state, current

    def _run(self):
        time.sleep(3)
        while True:
            try:
                self._tick()
            except BaseException as e:                  # never let the thread die
                self._set(f"error: {e!r}"[:200])
                time.sleep(10)

    def _tick(self):
        if not self.enabled():
            self._set("off")
            time.sleep(1.0)
            return
        why = self._busy()
        if why:
            self.idle_since = None
            self._set("paused: " + why)
            time.sleep(1.0)
            return
        if self.idle_since is None:
            self.idle_since = time.time()
        if time.time() - self.idle_since < self.IDLE_S:
            time.sleep(0.5)
            return
        todo, skipped, built, total = self.plan()
        with self.lock:
            self.skipped = skipped
            self.counts = {"built": built, "total": total, "todo": len(todo)}
        if not todo:
            self._set("all built" if total else "nothing to build")
            time.sleep(5.0)
            return
        if self.cache_bytes() >= self.cap_bytes():
            self._set(f"stopped: background previews reached {self.cap_bytes() / 1024 ** 3:.0f} GB")
            time.sleep(10.0)
            return
        for song, name in todo:
            if not self.app.jobs.active_for(song):
                self._build(song, name, built + 1, total)
                return
        time.sleep(1.0)

    def _build(self, song, name, k, total):
        app = self.app
        f = app.working / song
        lk = app.song_lock(song)
        if not lk.acquire(blocking=False):
            time.sleep(1.0)
            return
        sp = f / "sync_preview"
        kept = []
        t0 = time.time()
        try:
            self._set(f"building {k} of {total}", {"song": song, "started": t0})
            sp.mkdir(exist_ok=True)
            for nm in ("preview.mp4", "preview_compare.mp4"):       # the panel's own clips stay put
                if (sp / nm).is_file():
                    (sp / nm).replace(sp / (nm + ".bgkeep"))
                    kept.append(nm)
            clear_stale_tmp(f)
            argv = [sys.executable, "-u", str(WRAP), str(TOOL), "--folder", str(f), "preview", "--full-mix"] \
                + au.song_args(f)
            flags = 0x00004000 if os.name == "nt" else 0                 # BELOW_NORMAL_PRIORITY_CLASS
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                    cwd=str(HERE), creationflags=flags)
            watch = PreviewWatch(proc, f, 900)
            stopped = None
            while proc.poll() is None:
                time.sleep(0.5)
                why = None if self.enabled() else "turned off"
                why = why or self._busy()
                if why:
                    stopped = why
                    _kill_tree(proc)
                    proc.wait(timeout=30)
                    break
            made = sp / "preview.mp4"
            if stopped:
                for part in (made, sp / f"preview.tmp.{proc.pid}.mp4"):      # our own half-written clip
                    if part.is_file() and part.stat().st_mtime >= t0 - 1:
                        part.unlink()
                self._set("paused: " + stopped)
                self.idle_since = None
                return
            watch.join()
            err = (proc.stderr.read() if proc.stderr else "") or ""
            if watch.why:
                err = "timed out: " + watch.why
            if proc.returncode == 0 and made.is_file() and made.stat().st_mtime >= t0 - 1:
                made.replace(sp / name)
                app.learn("bgfull", time.time() - t0, song)
                st = app.state.song(song)
                m = st.setdefault("clips_made", [])
                old = [c for c in m if c.get("bg") and c.get("file") != name]
                for c in old:                            # older background full-song clips of this song
                    try:
                        (sp / c["file"]).unlink()
                    except OSError:
                        pass
                m[:] = [c for c in m if c.get("file") != name and c not in old]
                m.append({"file": name, "kind": "full", "at": None, "mix": "full", "compare": False,
                          "sig": video_sig(f), "built": int(time.time()), "bg": True})
                del m[:-40]
                app.state.save()
            else:
                if made.is_file() and made.stat().st_mtime >= t0 - 1:
                    made.unlink()
                self.failed[name] = (err.strip().splitlines() or ["the tool did not make a clip"])[-1]
        finally:
            for nm in kept:
                if (sp / (nm + ".bgkeep")).is_file():
                    (sp / (nm + ".bgkeep")).replace(sp / nm)
            self._set(self.state if self.state.startswith("paused") else "idle")
            lk.release()


class ClipWorker:
    """Builds listen-queue clips ahead, in the background, one at a time.
    The tool's preview always writes sync_preview/preview(.compare).mp4,
    so each clip is renamed to q_<at>_<kind>.mp4 straight after. A song
    being worked on by the main queue is skipped until it is free."""

    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.todo = []                 # (song, spot dict)
        self.current = None
        self.proc = None
        threading.Thread(target=self._run, daemon=True).start()

    def close(self):
        with self.lock:
            self.todo = []
        if self.proc is not None:
            _kill_tree(self.proc)

    def want(self, song, spots):
        with self.lock:
            for s in spots:
                if (song, s["file"]) not in [(a, b["file"]) for a, b in self.todo]:
                    self.todo.append((song, s))

    def status(self):
        with self.lock:
            return {"queued": len(self.todo), "current": self.current}

    def _run(self):
        while True:
            item = None
            with self.lock:
                # drop clips for songs that have left the listen queue
                keep = []
                for song, spot in self.todo:
                    try:
                        i = song_info(self.app, song)
                    except BaseException:
                        continue
                    if i["bucket"] == "ear" or (spot.get("spot") and i["bucket"] == "ready" and not i["ear"]):
                        keep.append((song, spot))
                self.todo = keep
                for k, (song, spot) in enumerate(self.todo):
                    if not self.app.jobs.active_for(song):
                        item = self.todo.pop(k)
                        break
            if not item or self.app.closing:
                time.sleep(1.0)
                continue
            song, spot = item
            try:
                self._build(song, spot)
            except BaseException as e:                  # never let the thread die
                print(f"clip of {song}: {e!r}", flush=True)
            self.current = None

    def _build(self, song, spot):
        app = self.app
        f = app.working / song
        out = f / "sync_preview" / spot["file"]
        if clip_ready(out):
            return
        self.current = {"song": song, "file": spot["file"], "started": time.time()}
        args = [str(WRAP), str(TOOL), "--folder", str(f), "preview"] + au.song_args(f)
        if spot.get("full"):
            pass
        else:
            args += ["--length", "25", "--at", f"{spot['at']:.1f}"]
        if spot.get("compare"):
            args.append("--compare")
        if spot.get("mix") == "full":
            args.append("--full-mix")
        with app.song_lock(song):
            t = time.time()
            # the tool always writes preview(.compare).mp4: keep the panel's own
            # A/B clip aside while a queue clip is built, then put it back
            sp = f / "sync_preview"
            kept = []
            for nm in ("preview.mp4", "preview_compare.mp4"):
                if (sp / nm).is_file():
                    (sp / nm).replace(sp / (nm + ".keep"))
                    kept.append(nm)
            try:
                clear_stale_tmp(f)
                p = subprocess.Popen([sys.executable, "-u"] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                     cwd=str(HERE), creationflags=0x00004000 if os.name == "nt" else 0)
                self.proc = p
                w = PreviewWatch(p, f, 900 if spot.get("full") else 25)
                if app.closing:
                    _kill_tree(p)
                p.communicate()
                self.proc = None
                w.join()
                made = sp / ("preview_compare.mp4" if spot.get("compare") else "preview.mp4")
                if w.why:
                    self.timed_out = {"song": song, "why": w.why, "at": int(time.time())}
                if p.returncode == 0 and made.is_file():
                    made.replace(out)
                    app.learn("clip", time.time() - t, song)
                    st = app.state.song(song)
                    m = st.setdefault("clips_made", [])
                    m[:] = [c for c in m if c.get("file") != out.name]
                    m.append({"file": out.name, "kind": "clip", "at": spot["at"], "mix": spot.get("mix", "vocals"),
                              "compare": bool(spot.get("compare")), "sig": video_sig(f), "built": int(time.time()),
                              "queue": True})
                    del m[:-40]
            finally:
                for nm in kept:
                    if (sp / (nm + ".keep")).is_file():
                        (sp / (nm + ".keep")).replace(sp / nm)
        self.current = None


def clip_ready(path):
    """A cached clip that can be shown again."""
    return Path(path).is_file()


def clip_name(kind, at, mix, compare, sig):
    """Cache file name for a preview clip: one per kind (25 s clip / full
    song), time, Vocals/Full mix mode, BEFORE|AFTER, and video version."""
    # 2.3.0: the whole key (video size+time, delay, audio files), not just the video size,
    # so a clip is rebuilt after the delay changes instead of reusing a stale one
    sid = zlib.crc32(json.dumps(sig, sort_keys=True).encode()) % 100000000
    t = "mid" if at is None else str(int(at))
    return f"p_{kind}{'_ab' if compare else ''}_{t}_{mix}_{sid}.mp4"


def listen_spots(app, name, spot_check=False):
    """2-4 helpful 25 s spots: listen-at times (from the current rule),
    the worst miss, start, end. 3 per song (1 for a Good/Excellent
    spot-check). BEFORE|AFTER when the song was changed (has a backup)."""
    f = app.working / name
    st = app.state.song(name)
    info = song_info(app, name)
    L = app.song_len(name)
    cand = []
    stuck = info.get("stuck")
    if stuck:
        for t in stuck.get("listen") or []:
            cand.append((t, "worth a look"))
    chk = st.get("check") or {}
    rows = (chk.get("verify_full") or {}).get("windows_detail") or []
    if rows:
        w = max(rows, key=lambda r: abs(r[1]))
        cand.append((w[0], f"the most off, about {abs(w[1]) / 1000:.2f} s"))
    cand.append((min(30.0, L / 4), "start"))
    cand.append((max(15.0, L - 20), "end"))
    picked = []
    for t, why in cand:
        t = max(12.5, min(L - 12.5, float(t)))
        if all(abs(t - p[0]) >= 20 for p in picked):
            picked.append((t, why))
    n = 1 if spot_check else 3
    picked = picked[:n]
    # Current (no split) by default, even for changed songs; Before/After only when switched on
    changed = app.view() == "ab" and any(re.fullmatch(r"video\.(orig|originaltiming)\d*\.mp4", c.name)
                                          for c in f.iterdir())
    mix = app.mix()
    return [{"at": round(t, 1), "why": why, "compare": changed, "spot": spot_check, "mix": mix,
             "file": clip_name("clip", round(t, 1), mix, changed, preview_sig(f))} for t, why in picked]


# ------------------------------------------------------------------ helper mode (subprocess)

def _shape(dense):
    try:
        rows = [r for r in dense["rows"] if r[3] in ("trusted", "retracked")]
    except (TypeError, KeyError):
        return None
    if len(rows) < 4:
        return None
    import numpy as np
    t = np.array([r[0] for r in rows])
    o = np.array([r[1] for r in rows])
    med = np.median(o)
    keep = np.abs(o - med) < 2000
    t, o = t[keep], o[keep]
    if len(t) < 4:
        return None
    a, b = np.polyfit(t, o, 1)
    res = np.abs(o - (a * t + b))
    span = abs(a) * (t.max() - t.min())
    if np.percentile(res, 80) <= 25:
        return "steady drift" if span > 40 else "flat"
    return "edits"


def helper_check(folder):
    import gui2_check as chk_
    import yarg_sync as y
    folder = Path(folder)
    st, val = y.read_ini_status(folder / "song.ini")
    out = {"ini_ms": val if st == "set" else None}
    import gui2_audio
    ss = gui2_audio.strip_state(folder)
    if ss["stale_marker"]:
        print("audio_stripped.txt is stale: the video has an audio track, so it is checked as usual.")
    if ss["stripped"]:
        print("The video's audio was stripped, so nothing can be measured.")
        out["verify"] = {"verdict": "Unverified", "note": "audio stripped"}
        print(RESULT_TAG + json.dumps(out))
        return 0
    t = time.time()
    if st == "set":
        print(f"Verifying the song.ini delay ({val} ms) across the whole song...", flush=True)
        v = chk_._quiet(chk_.verify_with_windows, folder, float(val))
    else:
        print("No delay in song.ini yet: verify skipped.", flush=True)
        v = {"verdict": "Unverified", "note": "no delay set"}
    print(f"  {v.get('verdict')} {v.get('windows', '')}, typical miss {v.get('miss_ms')} ms "
          f"({time.time() - t:.0f} s)", flush=True)
    if v.get("windows_detail"):
        try:
            v["beat"] = y.beat_ambiguity(folder, [(r[0], r[1], r[3]) for r in v["windows_detail"]])
        except Exception:
            v["beat"] = None
        if (v.get("beat") or {}).get("beat_ambiguous"):
            print(f"  Beat-ambiguous: {v['beat']['summary']}", flush=True)
    t = time.time()
    print("Measuring the delay curve (20 s windows every 10 s)...", flush=True)
    d = chk_.dense_curve(folder)
    print(f"  {len(d['rows'])} windows ({time.time() - t:.0f} s)", flush=True)
    out["verify"], out["dense"], out["shape"] = v, d, _shape(d)
    print(f"Curve shape: {out['shape']}")
    # is the video's audio the same RECORDING as the song? (Chromaprint, about 1 s)
    try:
        import gui2_fingerprint as fpm
        fp = fpm.compare(folder, delay_ms=float(val) if st == "set" else None)
        out["fingerprint"] = {k: fp[k] for k in ("verdict", "match_share", "no_match_ranges", "global_ber")}
        out["fingerprint"]["strip"] = _fp_strip(fp)
        print(f"Fingerprint: {fp['verdict']} ({int(fp['match_share'] * 100)} % of the song matches the video's audio)")
    except Exception as e:
        print(f"Fingerprint: could not compare ({e})")
    print(RESULT_TAG + json.dumps(out))
    return 0


ANCHOR_FILE = "sync_anchors.json"
ANCHOR_OLD_FILE = "sync_anchors.before-repair.json"     # 2.11.0 first test build wrote this; read only


def anchor_source(folder):
    """2.11.0: the original download, which anchor work always starts from: the oldest of video.mp4 and its
    repair/trim/fix backups (renames keep a file's time, so the download stays the oldest wherever it sits)."""
    folder = Path(folder)
    cands = [folder / "video.mp4"] + [p for p in folder.glob("video.orig*.mp4")
                                      if re.fullmatch(r"video\.(orig|originaltiming)\d*\.mp4", p.name, re.I)]
    cands = [p for p in cands if p.is_file()]
    if not cands:
        return folder / "video.mp4"
    return min(cands, key=lambda p: (p.stat().st_mtime, p.name != "video.mp4"))


def _file_sig(p):
    try:
        s = Path(p).stat()
        return [s.st_size, int(s.st_mtime)]
    except OSError:
        return None


def _read_anchor_json(path):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(d, list):
        d = {"anchors": d}
    try:
        d["anchors"] = sorted(({"t": float(a["t"]), "delay_ms": float(a["delay_ms"])} for a in d.get("anchors", [])),
                              key=lambda a: a["t"])
    except (KeyError, TypeError, ValueError):
        return None
    return d


def anchor_state(folder):
    """(anchors, stale) for the original video. Anchors are saved with the original's size+time; a file
    from the first 2.11.0 test build that was carried over to a repaired video falls back to the copy kept
    before that repair when that one was set on the original."""
    folder = Path(folder)
    src = _file_sig(anchor_source(folder))
    d = _read_anchor_json(folder / ANCHOR_FILE)
    if d is None:
        return [], False
    if d.get("source", d.get("video")) in (None, src):
        return d["anchors"], False
    old = _read_anchor_json(folder / ANCHOR_OLD_FILE)
    if old is not None and old.get("video") == src:
        return old["anchors"], False
    return d["anchors"], True


def load_anchor_file(folder):
    return anchor_state(folder)[0]


def save_anchor_file(folder, anchors):
    folder = Path(folder)
    rows = sorted(({"t": round(float(a["t"]), 3), "delay_ms": round(float(a["delay_ms"]), 2)} for a in anchors),
                  key=lambda a: a["t"])
    src = anchor_source(folder)
    tmp = folder / (ANCHOR_FILE + ".tmp")
    tmp.write_text(json.dumps({"source": _file_sig(src), "source_name_when_set": src.name, "anchors": rows},
                              indent=1), encoding="utf-8")
    os.replace(tmp, folder / ANCHOR_FILE)
    return rows


ANCHOR_AUDIO = "anchor_audio.json"


def _anchor_audio_stamp(folder):
    return {"source": _file_sig(anchor_source(folder)), "audio": audio_stamp(folder), "v": 4}   # v2 (2.14.1)/v3 (2.15.0): placeholder vocals stems skipped


def anchor_audio_ready(folder):
    """The anchor editor's audio files, if they were made from the original video and the current stems."""
    sp = Path(folder) / "sync_preview"
    try:
        d = json.loads((sp / ANCHOR_AUDIO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("stamp") != json.loads(json.dumps(_anchor_audio_stamp(Path(folder)))):
        return None
    if not all((sp / f"anchor_{k}.flac").is_file() for k in d.get("files", [])):
        return None
    return d


def _vocal_view(st, src, key="anchor_vocal", dkey="vocal_dismissed"):
    """2.12.0: the vocal proposals for the editor: only those found on this original video, without the ones
    the user dropped (hiding the ones near the user's own anchors is done live in the editor)."""
    v = st.get(key) or {}
    if not v or v.get("source") != _file_sig(src) or v.get("method") != VP_METHOD:
        return {"at": None, "items": []}
    gone = set(round(x, 1) for x in st.get(dkey, []))
    return {"at": v.get("at"), "model": v.get("model"), "device": v.get("device"), "separate_s": v.get("separate_s"),
            "lines": v.get("lines"), "lines_from": v.get("lines_from"), "base": v.get("base"), "note": v.get("note"),
            "song_drums": v.get("song_drums"), "blank_lines": v.get("blank_lines"),
            "items": [i for i in v.get("items", []) if round(i["t"], 1) not in gone],
            "blank": [i for i in v.get("blank", []) if round(i["t"], 1) not in gone]}


def vocals_stem_is_real(path):
    """2.15.0: a vocals stem counts as real only if it has sound through the song: its loudest 1-second window is
    louder than -60 dBFS AND at least 5 % of its 1-second windows are louder than -50 dBFS. Placeholders are either
    digital silence (Light House) or a short blip at the start and silence after (Happy Dictator: loudest -55 dBFS,
    no window over -50). Over the 425 vocals stems in Working, real ones have 27 % or more of such windows."""
    import numpy as np
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    x = np.frombuffer(r.stdout, dtype=np.float32)
    n = len(x) // 8000
    if n == 0:
        return False
    db = 20 * np.log10(np.sqrt(np.mean(x[:n * 8000].reshape(n, 8000).astype(np.float64) ** 2, axis=1)) + 1e-12)
    return float(db.max()) > -60.0 and float(np.mean(db > -50.0)) >= 0.05


_BEATS = {}


def chart_beats(folder):
    """2.16.0: the chart's beat grid from notes.mid's tempo map and time signatures: [[song time, bar, beat], ...]
    up to the end of the song. A small MIDI reader (tempo and time-signature events from every track; no mido)."""
    p = Path(folder) / "notes.mid"
    try:
        sg = _file_sig(p)
        if sg is None:
            return []
        if _BEATS.get(str(p), (None,))[0] == sg:
            return _BEATS[str(p)][1]
        data = p.read_bytes()
        if data[:4] != b"MThd":
            return []
        ntr, tpb = int.from_bytes(data[10:12], "big"), int.from_bytes(data[12:14], "big")
        if not tpb or tpb & 0x8000:
            return []
        pos, tempos, sigs, last = 14, [], [], 0

        def vlq(i):
            v = 0
            while True:
                b = data[i]
                i += 1
                v = (v << 7) | (b & 0x7F)
                if not b & 0x80:
                    return v, i
        for _ in range(ntr):
            if data[pos:pos + 4] != b"MTrk":
                break
            ln = int.from_bytes(data[pos + 4:pos + 8], "big")
            i, end, t, run = pos + 8, pos + 8 + ln, 0, None
            while i < end:
                dt, i = vlq(i)
                t += dt
                st = data[i]
                if st == 0xFF:
                    typ = data[i + 1]
                    ml, j = vlq(i + 2)
                    body = data[j:j + ml]
                    if typ == 0x51 and ml == 3:
                        tempos.append((t, int.from_bytes(body, "big")))
                    elif typ == 0x58 and ml >= 2:
                        sigs.append((t, body[0], 2 ** body[1]))
                    i = j + ml
                elif st in (0xF0, 0xF7):
                    ml, j = vlq(i + 1)
                    i = j + ml
                else:
                    if st & 0x80:
                        run = st
                        i += 1
                    hi = (run or 0) & 0xF0
                    i += 1 if hi in (0xC0, 0xD0) else 2
                last = max(last, t)
            pos = end
        tempos = sorted(tempos) or [(0, 500000)]
        if tempos[0][0] != 0:
            tempos.insert(0, (0, 500000))
        sigs = sorted(sigs) or [(0, 4, 4)]
        if sigs[0][0] != 0:
            sigs.insert(0, (0, 4, 4))
        segs, s, lt, lu = [], 0.0, 0, tempos[0][1]
        for tt, u in tempos:
            s += (tt - lt) / tpb * lu / 1e6
            segs.append((tt, s, u))
            lt, lu = tt, u

        def sec(tick):
            b = segs[0]
            for x in segs:
                if x[0] > tick:
                    break
                b = x
            return b[1] + (tick - b[0]) / tpb * b[2] / 1e6
        out, tick, bar, si = [], 0, 1, 0
        while tick <= last and len(out) < 20000:
            while si + 1 < len(sigs) and sigs[si + 1][0] <= tick:
                si += 1
            num, den = sigs[si][1], sigs[si][2]
            step = int(tpb * 4 / den)
            for beat in range(1, num + 1):
                out.append([round(sec(tick), 4), bar, beat])
                tick += step
                if si + 1 < len(sigs) and sigs[si + 1][0] <= tick and beat < num:
                    break                                  # a new time signature starts mid-bar
            bar += 1
        _BEATS[str(p)] = (sg, out)
        return out
    except (OSError, IndexError, ValueError):
        return []


def has_vocal_part(folder):
    """2.15.0: whether the chart has a vocal part (notes.mid PART VOCALS, or lyrics in notes.chart)."""
    folder = Path(folder)
    try:
        if (folder / "notes.mid").is_file():
            return b"PART VOCALS" in (folder / "notes.mid").read_bytes()
        if (folder / "notes.chart").is_file():
            return "lyric " in (folder / "notes.chart").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return False


def helper_anchorprep(folder):
    """2.11.0: lossless mono FLAC of the song's full mix, its vocals and the ORIGINAL video's own audio, for
    the anchor editor's waveforms and playback (lossless: no encoder delay to bias the line-up)."""
    import yarg_sync as y
    folder = Path(folder)
    sp = folder / "sync_preview"
    sp.mkdir(exist_ok=True)
    ns = y.argparse.Namespace(folder=str(folder), song=None, video=None, full_mix=True)
    _f, song, _video = y.resolve_folder_song_video(ns)
    src = anchor_source(folder)
    stems = y.preview_audio_inputs(folder, ns, song)
    files = []

    def enc(inputs, out, filt=None):
        cmd = ["ffmpeg", "-v", "error", "-y"]
        for i in inputs:
            cmd += ["-i", str(i)]
        if filt:
            cmd += ["-filter_complex", filt]
        cmd += ["-vn", "-ac", "1", "-ar", "44100", "-c:a", "flac", "-compression_level", "5", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[-400:])
    print(f"Song: mixing {len(stems)} stem(s): {', '.join(p.name for p in stems)}", flush=True)
    enc(stems, sp / "anchor_song.flac", f"amix=inputs={len(stems)}:duration=longest" if len(stems) > 1 else None)
    files.append("song")
    voc = [p for p in sorted(folder.glob("vocals.*")) if p.suffix.lower() in (".ogg", ".opus", ".mp3", ".wav", ".flac")]
    # 2.14.1: a silent vocals stem (a placeholder) is not used: the editor separates the vocals from the song
    voc = [p for p in voc if vocals_stem_is_real(p)]   # 2.15.0: also near-silent placeholders (Happy Dictator)
    if not voc and any(folder.glob("vocals.*")):
        print("Vocals: the vocals stem is silent; Vocals will separate them from the song", flush=True)
    if voc:
        print(f"Vocals: {voc[0].name}", flush=True)
        enc([voc[0]], sp / "anchor_vocals.flac")
        files.append("vocals")
    # 2.16.0: the chart's real drums stems (mixed), for the editor's Drums view; without them the editor separates
    # the drums from the song
    dr = [p for p in sorted(folder.iterdir()) if p.suffix.lower() in (".ogg", ".opus", ".mp3", ".wav", ".flac")
          and (p.stem.lower() == "drums" or p.stem.lower().startswith("drums_")) and vocals_stem_is_real(p)]
    if dr:
        print(f"Drums: {', '.join(p.name for p in dr)}", flush=True)
        enc(dr, sp / "anchor_drums.flac", f"amix=inputs={len(dr)}:duration=longest:normalize=0" if len(dr) > 1 else None)
        files.append("drums")
    print(f"Video audio: {src.name} (the original download)", flush=True)
    try:
        enc([src], sp / "anchor_video.flac")
    except RuntimeError as e:
        if "does not contain any stream" in str(e):     # 2.16.0: a silent video (no sound track at all)
            print(f"{src.name} has no sound at all, so there is nothing to line up by ear in the anchor editor.",
                  flush=True)
            return 1
        raise
    files.append("video")
    (sp / ANCHOR_AUDIO).write_text(json.dumps({"stamp": _anchor_audio_stamp(folder), "files": files}), encoding="utf-8")
    print(RESULT_TAG + json.dumps({"files": files}))
    return 0


ANCHOR_MEASURE = "anchor_measure.json"   # 2.11.3: cached measurements for quick suggestion refreshes


def _anchor_measure(folder, anchors=None):
    """2.11.3: the measurements the suggestions are built from, made once per original video and stems and
    cached in sync_preview: the dense delay curve (20 s windows every 10 s) with the repair planner's levels,
    and the note-onset correlation of 15 s windows every 5 s over a range of delays. Recomputed only when
    the video or stems change, or an anchor's delay falls outside the onset range."""
    import numpy as np
    import yarg_sync as y
    folder = Path(folder)
    sp = folder / "sync_preview"
    sp.mkdir(exist_ok=True)
    src = anchor_source(folder)
    stamp = json.loads(json.dumps({"source": _file_sig(src), "audio": audio_stamp(folder), "v": 1}))
    jp, npz = sp / ANCHOR_MEASURE, sp / "anchor_measure.npz"
    need = [a["delay_ms"] / 1000.0 for a in (anchors or [])]
    try:
        m = json.loads(jp.read_text(encoding="utf-8"))
        if m.get("stamp") == stamp and npz.is_file():
            lo, hi = m["onset_range_s"]
            if all(lo + 1.5 <= x <= hi - 1.5 for x in need):
                z = np.load(npz)
                m["onset_r"] = [z[f"r{i}"] for i in range(len(m["onset_t"]))]
                print("Using the measurements made earlier (video and stems unchanged).", flush=True)
                return m
    except (OSError, ValueError, KeyError):
        pass
    ns = y.argparse.Namespace(folder=str(folder), song=None, video=None)
    f, song, _video = y.resolve_folder_song_video(ns)
    print(f"Measuring the delay curve of {src.name} (the original download; 20 s windows every 10 s)...", flush=True)
    d = y._dense_measure_refs(f, song, src, explicit_song=False)
    runs = []
    try:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            plan = y.analyse_curve(d, force=True)
        runs = [[(float(p[0]), float(p[1])) for p in r["points"]] for r in plan.get("runs", []) if len(r["points"]) >= 2]
    except (Exception, SystemExit):
        pass
    if not runs:
        raw = sorted((float(p[0]), float(p[1])) for p in d["trusted"])
        groups = []
        for p in raw:
            if groups and abs(p[1] - groups[-1][-1][1]) <= 0.4:
                groups[-1].append(p)
            else:
                groups.append([p])
        runs = [g for g in groups if len(g) >= 2]
    offs = [o for g in runs for (_t, o) in g] + need
    lo, hi = (min(offs) - 5.0, max(offs) + 5.0) if offs else (-40.0, 40.0)
    print(f"Note onsets of the song and the video (delays {lo:+.0f} to {hi:+.0f} s)...", flush=True)
    stems = [p for p in y._onset_stems(folder / "song.ini") if p.suffix.lower() in y.AUDIO_EXTS]
    parts = []
    for p in stems:
        try:
            if y.loudest_window_db(p) > y.BLANK_DB:
                parts.append(y.decode(p, sr=y.ONSET_SR))
        except SystemExit:
            continue
    ot, orr, olag0 = [], [], []
    if parts:
        mix = np.zeros(max(len(x) for x in parts))
        for x in parts:
            mix[:len(x)] += x
        fs = y._onset_env(mix)
        fv = y._onset_env(y.decode(src, sr=y.ONSET_SR))
        fps = y.ONSET_SR / y.ONSET_HOP
        W = int(y.VERIFY_WIN_S * fps)
        t = 0
        while t + W <= len(fs):
            lg, r = y._live_ncc(fs, fv, t, int(lo * fps), int(hi * fps), W)
            if lg is not None and len(r) > 10:
                ot.append(round((t + W / 2) / fps, 2))
                olag0.append(int(lg[0]))
                orr.append(r.astype(np.float32))
            t += int(y.VERIFY_STEP_S * fps)
    m = {"stamp": stamp, "song_len": float(d["song_len"]), "runs": runs,
         "points": sorted((float(p[0]), float(p[1])) for p in d["points"]),
         "onset_range_s": [lo, hi], "onset_t": ot, "onset_lag0": olag0,
         "onset_fps": y.ONSET_SR / y.ONSET_HOP}
    np.savez_compressed(npz, **{f"r{i}": r for i, r in enumerate(orr)})
    jp.write_text(json.dumps(m), encoding="utf-8")
    m["onset_r"] = orr
    return m


def _measured_items(m, y):
    """The suggestions from the measurements alone (2.11.0 behaviour)."""
    import numpy as np
    runs = m["runs"]
    trusted = [p for g in runs for p in g]
    tset = {round(p[0], 1) for p in trusted}
    items = []

    def add(t, why, ms=None, kind="measured"):
        for it in items:
            if abs(it["t"] - t) < 8:
                if why not in it["why"]:
                    it["why"] += "; " + why
                return
        items.append({"t": round(t, 1), "why": why, "measured_ms": None if ms is None else round(ms, 1), "kind": kind})

    if trusted:
        add(trusted[0][0], "start of the song", trusted[0][1] * 1000)
        add(trusted[-1][0], "end of the song", trusted[-1][1] * 1000)
    for g1, g2 in zip(runs, runs[1:]):
        (t1, o1), (t2, o2) = g1[-1], g2[0]
        kind = "video jumps ahead (cut?)" if o2 > o1 else "video falls behind (pad?)"
        add(t1, f"before a {abs(o2 - o1):.1f} s change: {kind}", o1 * 1000)
        add(t2, f"after a {abs(o2 - o1):.1f} s change: {kind}", o2 * 1000)
    run = []
    for (t, o) in [tuple(p) for p in m["points"]] + [(1e9, 0)]:
        if round(t, 1) not in tset and t < 1e9:
            run.append(t)
        else:
            if len(run) >= 2:
                add((run[0] + run[-1]) / 2, f"measurements unclear or disagree {y.mmss(run[0])}-{y.mmss(run[-1])}",
                    kind="unclear")
            run = []
    for g in runs:
        if len(g) >= 4 and g[-1][0] - g[0][0] >= 40:
            ts, os_ = np.array([p[0] for p in g]), np.array([p[1] for p in g])
            slope = float(np.polyfit(ts, os_, 1)[0])
            if abs(slope) * (ts[-1] - ts[0]) > 0.08:
                mid = g[len(g) // 2]
                add(mid[0], f"the delay drifts {slope * 100:+.2f} % {y.mmss(g[0][0])}-{y.mmss(g[-1][0])} "
                            f"(speed difference)", mid[1] * 1000)
    if not trusted:
        L = float(m.get("song_len") or 0) or 180.0
        for t, why in ((min(20.0, L * 0.1), "start of the song (nothing could be measured: line it up by ear)"),
                       (L / 2, "middle of the song"), (max(L - 20.0, L * 0.9), "end of the song")):
            add(t, why)
    return items


def _anchor_items(m, anchors, measured, folder, y):
    """2.11.3: where the tool still wants an anchor, given the user's anchors. Stretches between anchors that agree
    (same delay, a small change, or a steady speed shared with a neighbour) count as covered."""
    import numpy as np
    A = [(a["t"], a["delay_ms"] / 1000.0) for a in anchors]
    L = float(m["song_len"])
    slopes = [(lb - la) / max(tb - ta, 1e-6) for (ta, la), (tb, lb) in zip(A, A[1:])]

    def kind(i):
        (ta, la), (tb, lb) = A[i], A[i + 1]
        d, s = lb - la, slopes[i]
        if abs(d) <= y.ANCHOR_TOL_S:
            return "same"
        if abs(d) <= y.ANCHOR_STEP_S:
            return "gradual"
        if abs(s) <= y.ANCHOR_WARP_MAX:
            for j in (i - 1, i + 1):
                if 0 <= j < len(slopes) and slopes[j] * s > 0 and \
                        abs(slopes[j] - s) <= y.ANCHOR_STEADY_REL * max(abs(s), abs(slopes[j])):
                    return "stretch"
        return "edit"
    kinds = [kind(i) for i in range(len(A) - 1)]

    def covered(t):
        for i, k in enumerate(kinds):
            if A[i][0] - 2 <= t <= A[i + 1][0] + 2 and k != "edit":
                return True
        return any(abs(t - a) < 6 for a, _ in A)

    def curve(t):
        """the anchors' delay at song time t (None inside an edit gap or far outside the anchors)"""
        if t < A[0][0]:
            return A[0][1] if A[0][0] - t <= 15 else None
        if t > A[-1][0]:
            return A[-1][1] if t - A[-1][0] <= 15 else None
        for i in range(len(A) - 1):
            (ta, la), (tb, lb) = A[i], A[i + 1]
            if ta <= t <= tb:
                if kinds[i] == "edit":
                    return None
                return la + (lb - la) * (t - ta) / max(tb - ta, 1e-6)
        return None
    items = []

    def add(t, why, ms=None, kind_="anchors"):
        for it in items:
            if abs(it["t"] - t) < 6:
                if why not in it["why"]:
                    it["why"] += "; " + why
                return
        items.append({"t": round(t, 1), "why": why, "measured_ms": None if ms is None else round(ms, 1), "kind": kind_})

    # 1. jumps between anchors: where exactly is the edit?
    for i, k in enumerate(kinds):
        (ta, la), (tb, lb) = A[i], A[i + 1]
        if k == "edit" and tb - ta > 6:
            add((ta + tb) / 2, f"your anchors {y.mmss(ta)} and {y.mmss(tb)} differ by {abs(lb - la):.1f} s: "
                               f"anchor both sides of the {'cut' if lb > la else 'pad'} closely so it lands in the right place")
    # 2. long stretches without an anchor
    first_t = (m["runs"][0][0][0] if m["runs"] else 10.0)
    last_t = (m["runs"][-1][-1][0] if m["runs"] else L - 10.0)
    if A[0][0] - first_t > 15:
        add(max(first_t, A[0][0] - 20), f"no anchor before {y.mmss(A[0][0])}: anchor the start of the song")
    if last_t - A[-1][0] > 15:
        add(min(last_t, A[-1][0] + 20), f"no anchor after {y.mmss(A[-1][0])}: anchor the end of the song")
    for (ta, _la), (tb, _lb) in zip(A, A[1:]):
        if tb - ta > 40:
            add((ta + tb) / 2, f"{tb - ta:.0f} s without an anchor ({y.mmss(ta)}-{y.mmss(tb)})")
    # 3. measurements (20 s windows) that disagree with the anchors
    bad = []
    for g in m["runs"]:
        for (t, o) in g:
            c = curve(t)
            if c is not None and abs(o - c) > 0.3:
                bad.append((t, o - c))
    for t, dd in bad:
        add(t, f"the measured delay is {dd * 1000:+.0f} ms from your anchors here", None)
    # 4. note onsets (15 s windows): misses, and beat-ambiguous spots
    tm = None
    try:
        tm = y.song_tempo_map(folder)
    except Exception:
        pass
    fps = m.get("onset_fps", 100.0)
    beat_w, ons_w = [], []
    for t, lag0, r in zip(m["onset_t"], m["onset_lag0"], m["onset_r"]):
        c = curve(t)
        if c is None:
            continue
        base = int(round(c * fps)) - lag0
        H = int(1.0 * fps)
        if base - H < 0 or base + H + 1 > len(r):
            continue
        loc = r[base - H:base + H + 1]
        j = int(np.argmax(loc))
        prom = (loc[j] - np.median(r)) / (r.std() + 1e-12)
        if prom < y.VERIFY_MIN_PROM:
            continue
        miss = (j - H) * 1000.0 / fps
        if abs(miss) <= y.VERIFY_LAND_MS:
            continue
        spb = None
        if tm:
            spb = tm[0][1]
            for s0, s in tm:
                if s0 <= t:
                    spb = s
                else:
                    break
        k = int(round(abs(miss) / (spb * 1000))) if spb else 0
        if spb and 1 <= k <= 2 and abs(abs(miss) - k * spb * 1000) <= y.BEAT_AMBIG_TOL_MS:
            beat_w.append((t, k))
        else:
            ons_w.append((t, miss))

    def grouped(ws):
        gs = []
        for w in ws:
            if gs and w[0] - gs[-1][-1][0] <= 12:
                gs[-1].append(w)
            else:
                gs.append([w])
        return gs
    for g in grouped(beat_w):
        ks = sorted({k for _t, k in g})
        span = f"{y.mmss(g[0][0])}-{y.mmss(g[-1][0])}" if len(g) > 1 else "here"
        add(g[len(g) // 2][0], f"beat-ambiguous {span}: the note onsets match {'-'.join(map(str, ks))} beat"
                               f"{'s' if ks[-1] > 1 else ''} away from your anchors; check by ear that you lined up "
                               f"the right beat", kind_="beat")
    for g in grouped(ons_w):
        span = f"{y.mmss(g[0][0])}-{y.mmss(g[-1][0])}" if len(g) > 1 else "here"
        med = sorted(mm for _t, mm in g)[len(g) // 2]
        add(g[len(g) // 2][0], f"the note onsets disagree with your anchors {span} (by about {med:+.0f} ms)",
            kind_="onsets")
    # 5. the measured suggestions your anchors do not cover yet
    for it in measured:
        if not covered(it["t"]):
            add(it["t"], it["why"], it.get("measured_ms"), kind_=it.get("kind", "measured"))
    items.sort(key=lambda it: it["t"])
    return items


# ---- 2.12.0: propose anchors from the vocals (vocal_propose.py, run in a separation venv)
VOCAL_SCRIPT = HERE / "vocal_propose.py"
VP_METHOD = "rule12-1"      # 3.9.0 (2.21.0: pattern-1): vocal_propose.METHOD; proposals made another way are made again
NO_SEPARATION = "Vocal and drum separation is not set up (optional). You can set it up under Settings."
VOCAL_NOISE = ("MIOpen", "offload-arch", "it/s]", "s/it]", "UserWarning", "_native_multi_head_attention",
               "HF_TOKEN", "bag of 1 models", " - INFO - ", " - DEBUG - ", "Separated tracks will be stored", "Separating track", "%|",
               "sec/s]", "segments failed to align", "aligner.align(", "Adjustment:", "RemoteException", "torch.from_numpy(")


EXTRA_SCRIPT = HERE / "anchor_extras.py"


def _extra_audio(folder, src):
    """2.13.0: the separated-vocals tracks made for the editor on this original (anchor_extras.py vocals)."""
    sp = Path(folder) / "sync_preview"
    try:
        d = json.loads((sp / "anchor_extra_vocals.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if d.get("source") != _file_sig(src):
        return []
    return [k for k in d.get("files", []) if (sp / f"anchor_{k}.flac").is_file()]


def _anchors_match(lyr_anchors, anchors):
    """2.20.0: lyrics placed with these anchors ([[t, delay s]] vs [{t, delay_ms}])."""
    a = sorted((round(float(x["t"]), 3), round(float(x["delay_ms"]) / 1000, 4)) for x in anchors or [])
    b = sorted((round(float(x[0]), 3), round(float(x[1]), 4)) for x in lyr_anchors or [])
    return len(a) == len(b) and all(abs(p[0] - q[0]) < 0.002 and abs(p[1] - q[1]) < 0.0002 for p, q in zip(a, b))


PREP_LABELS = {"audio": "Prepare audio", "separate": "Separate vocals and drums (graphics card)",
               "vocals": "Propose anchors from the vocals", "drums": "Propose anchors from the drums",
               "lyrics": "Find the lyrics (Whisper)", "suggest": "Find spots that need an anchor"}


def prep_steps(app, name):
    """2.20.0: what the anchor editor needs for this song and what is already made for its original video: [{key,
    label, done, skip, est}] in the order they are made."""
    f = app.folder(name)
    st = app.state.song(f.name)
    src = anchor_source(f)
    sig = _file_sig(src)
    voc = has_vocal_part(f)
    lyr = _lyrics_view(f, src)
    nlines = len((lyr or {}).get("lines") or []) or max(10, int(app.song_len(name) / 7))
    lyr_ok = bool(lyr and lyr.get("video_status") == "ok" and not lyr.get("stale")
                  and _anchors_match(lyr.get("anchors"), anchor_state(f)[0]))
    if lyr and lyr.get("video_status") == "the chart has no lyrics":
        lyr_ok = True
    rows = [("audio", bool(anchor_audio_ready(f)), False, app.estimate("anchorprep", name)),
            ("separate", bool(_extra_audio(f, src)), False, app.estimate("anchorextra", name)),
            ("vocals", (st.get("anchor_vocal") or {}).get("source") == sig
             and (st.get("anchor_vocal") or {}).get("method") == VP_METHOD, not voc, max(3, app.estimate("vocalpropose", name))),
            ("lyrics", lyr_ok, not voc, round(7 + 1.0 * nlines)),
            ("drums", (st.get("anchor_drum") or {}).get("source") == sig
             and (st.get("anchor_drum") or {}).get("method") == VP_METHOD, False, max(3, app.estimate("vocalpropose", name))),
            ("suggest", (st.get("anchor_suggest") or {}).get("source") == sig, False, app.estimate("anchorsuggest", name))]
    nosep = cfg.separation() is None              # optional: without it only the audio and the suggested spots are made
    return [{"key": k, "label": PREP_LABELS[k], "done": bool(d),
             "skip": s or (nosep and k in ("separate", "vocals", "drums", "lyrics")), "est": int(e)}
            for k, d, s, e in rows]


def _sep_progress(folder):
    """2.22.0: the separation that is running now for the editor: {"side": "video" | "song", "pct": 0-100 or None
    (no figure yet)}, or None"""
    try:
        d = json.loads((Path(folder) / "sync_preview" / "anchor_sep_progress.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("done") or time.time() - float(d.get("at") or 0) > 20:
        return None
    return {"side": d.get("side"), "pct": d.get("pct")}


def _lyrics_view(folder, src):
    """2.13.0: the editor's lyrics (chart words + the same words found in the video), if made on this original."""
    try:
        d = json.loads((Path(folder) / "sync_preview" / "anchor_lyrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("source") != _file_sig(src) or d.get("v") != 2:
        return None                    # 2.13.1: a 2.13.0 lyrics file (no lines) is made again
    d.pop("source", None)
    d["worker"] = LYRICS.alive()
    # 2.15.1 / 2.16.1: out of date when the lines were placed before there were any vocal proposals (re-made proposals,
    # 2.16.1: after every anchor change, don't count) (a 2.15.0 or older
    # file has no record of them), or when nothing at all was found: the editor then places them again
    pf = Path(folder) / "sync_preview" / "vocal_proposals.json"
    found = sum(1 for v in d.get("vlines") or [] if v)
    d["stale"] = bool(d.get("video_status") == "ok" and d.get("lines") and
                      (not d.get("props") and pf.is_file() or found == 0))
    return d


class LyricsWorker:
    """2.13.1: the anchor editor's live lyrics worker (anchor_extras.py serve) in the separation venv. It keeps
    Whisper loaded on the graphics card while the editor is open, so lines near a changed anchor are searched again
    in a second or two. Stopped when the editor closes; it also quits by itself after 10 idle minutes or when this
    GUI goes away (its stdin closes)."""

    def __init__(self, script=None, python=None, logname="yarg_lyrics_worker.log"):
        self.lock = threading.Lock()
        self.proc = None
        self.script, self.python, self.logname = script, python, logname

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def send(self, cmd):
        with self.lock:
            if not self.alive():
                py = self.python or (cfg.separation() or (None,))[0]
                if py is None:
                    raise RuntimeError(NO_SEPARATION)
                log = open(Path(tempfile.gettempdir()) / self.logname, "w", encoding="utf-8")
                env = dict(os.environ, PYTHONIOENCODING="utf-8", MIOPEN_LOG_LEVEL="1", HF_HUB_DISABLE_PROGRESS_BARS="1", **cfg.separation_env())
                self.proc = subprocess.Popen([str(py), "-u", str(self.script or EXTRA_SCRIPT), "serve"], stdin=subprocess.PIPE,
                                             stdout=log, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                             env=env, creationflags=(0x00004000 | 0x08000000) if os.name == "nt" else 0)
                log.close()
            self.proc.stdin.write(json.dumps(cmd) + "\n")
            self.proc.stdin.flush()

    def stop(self):
        with self.lock:
            if self.alive():
                try:
                    self.proc.stdin.write('{"cmd": "quit"}\n')
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
                    self.proc.wait(timeout=3)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    self.proc.kill()
            self.proc = None


LYRICS = LyricsWorker()
# 2.14.0: the after-repair preview: the tool's own anchored-repair plan, without encoding (anchor_plan.py)
PLAN_SCRIPT = HERE / "anchor_plan.py"
PLANNER = LyricsWorker(PLAN_SCRIPT, Path(sys.executable), "yarg_plan_worker.log")


def _plan_view(folder, src):
    try:
        d = json.loads((Path(folder) / "sync_preview" / "anchor_plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("source") != _file_sig(src):
        return None
    if d.get("status") == "ok" and d.get("tool") != _tool_version():
        return None            # 2.17.0: worked out by an older tool: the editor works it out again
    d.pop("source", None)
    d["worker"] = PLANNER.alive()
    return d


GPU_WORKER = HERE / "gpu_worker.py"
GPU_PORT = 8810          # as in gpu_worker.py


def _gpu_worker_connect(py, env):
    """2.20.0: a connection to the separation worker (gpu_worker.py, kept running in the Demucs venv so torch and the
    model load once); started if it is not running. None when it can't be reached (the job then runs on its own)."""
    import socket

    def conn():
        try:
            return socket.create_connection(("127.0.0.1", GPU_PORT), timeout=3)
        except OSError:
            return None
    c = conn()
    if c is not None or not GPU_WORKER.is_file():
        return c
    try:
        log = open(Path(tempfile.gettempdir()) / "yarg_gpu_worker.log", "a", encoding="utf-8")
        p = subprocess.Popen([str(py), "-u", str(GPU_WORKER)], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, env=env, cwd=str(HERE), close_fds=True,
                             creationflags=(0x00004000 | 0x08000000 | 0x00000200) if os.name == "nt" else 0)
        log.close()
    except OSError:
        return None
    t = time.time()
    while time.time() - t < 90 and p.poll() is None:
        time.sleep(0.5)
        c = conn()
        if c is not None:
            return c
    return conn()


def gpu_worker_quit():
    """2.20.0: end the separation worker (frees its graphics memory)."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", GPU_PORT), timeout=1) as c:
            c.sendall(b'{"cmd": "quit"}\n')
            c.settimeout(3)
            c.recv(64)
    except OSError:
        pass


def _sep_run(py, kind, script, args, env, on_line):
    """2.20.0: run anchor_extras.py / vocal_propose.py in the separation venv, through the kept-running worker when
    the graphics-card venv is used (falls back to a new process). Every output line goes to on_line. Returns the
    exit code."""
    args = [str(a) for a in args]
    if kind == "gpu" and os.environ.get("YARG_NO_GPU_WORKER") != "1":
        c = _gpu_worker_connect(py, env)
        if c is not None:
            try:
                c.settimeout(None)
                c.sendall((json.dumps({"cmd": "run", "script": Path(script).stem, "argv": args}) + "\n").encode())
                for line in c.makefile("r", encoding="utf-8", errors="replace"):
                    if line.startswith("\x00RC "):
                        try:
                            return int(line[4:].strip())
                        except ValueError:
                            return 1
                    on_line(line)
                on_line("The separation worker stopped before the end: running the step on its own.\n")
            except OSError as e:
                on_line(f"The separation worker could not be used ({e}): running the step on its own.\n")
            finally:
                c.close()
    proc = subprocess.Popen([str(py), "-u", str(script)] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env,
                            creationflags=0x00004000 if os.name == "nt" else 0)
    for line in proc.stdout:
        on_line(line)
    return proc.wait()


def helper_anchorextra(folder, mode):
    """2.13.0: the anchor editor's extras, run in the separation venv (anchor_extras.py): "vocals" = the vocals
    separated from the ORIGINAL video for the video track's Vocals switch (and from song.ogg when the song has no
    vocals stem); "lyrics" = the chart's words and the same words found in the video's vocals with Whisper
    (display only)."""
    folder = Path(folder)
    py = cfg.separation()
    if py is None:
        print(NO_SEPARATION, flush=True)
        return 2
    py, kind = py
    src = anchor_source(folder)
    (folder / "sync_preview").mkdir(exist_ok=True)
    if kind == "cpu":
        print("Separating on the processor (slow).", flush=True)
    else:
        for k in range(17):
            b = _gpu_busy()
            if b is None or b < 50:
                break
            if k == 0:
                print(f"The graphics card is busy ({b:.0f} % in use: a game?). Waiting for it (up to 4 minutes)…", flush=True)
            if k == 16:
                print("Still busy: going ahead anyway.", flush=True)
                break
            time.sleep(15)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", MIOPEN_LOG_LEVEL="1", HF_HUB_DISABLE_PROGRESS_BARS="1", **cfg.separation_env())
    result = None
    prog = {"side": None, "pct": None, "last": 0.0}
    pfile = folder / "sync_preview" / "anchor_sep_progress.json"

    def put_prog(**kw):
        # 2.22.0: how far the separation is (Demucs's own progress), for the editor's sweep
        try:
            tmp = pfile.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(kw, at=time.time())), encoding="utf-8")
            os.replace(tmp, pfile)
        except OSError:
            pass

    def on_line(line):
        nonlocal result
        if line.startswith("RESULT:"):
            result = line[len("RESULT:"):].strip()
            return
        if mode == "vocals":
            if line.startswith(("Video audio:", "Song audio:")):
                prog.update(side="video" if line.startswith("Video") else "song", pct=None)
                put_prog(side=prog["side"], pct=None)
            m = re.search(r"(\d{1,3})%\|", line)
            if m and prog["side"]:
                p = min(100, int(m.group(1)))
                if p != prog["pct"] and (time.time() - prog["last"] > 0.3 or p >= 100):
                    prog.update(pct=p, last=time.time())
                    put_prog(side=prog["side"], pct=p)
        if not line.strip() or any(n in line for n in VOCAL_NOISE) or line.strip().startswith("return torch."):
            return
        print(line, end="", flush=True)
    rc = _sep_run(py, kind, EXTRA_SCRIPT, [mode, folder, src], env, on_line)
    if mode == "vocals" and prog["side"]:
        put_prog(done=True)
    if rc or result is None:
        print(f"{'Separating the vocals' if mode == 'vocals' else 'Finding the lyrics'} failed (exit {rc}).", flush=True)
        return rc or 1
    print(RESULT_TAG + result)
    return 0


def _gpu_busy():
    """How busy the graphics cards' 3D engines are (%), e.g. a game running; None if it cannot be read."""
    if os.name != "nt":
        return None
    cmd = ("(Get-Counter '\\GPU Engine(*engtype_3D)\\Utilization Percentage' -SampleInterval 1 -MaxSamples 2 "
           "-ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum | ForEach-Object { $_.Sum }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                           text=True, timeout=40, stdin=subprocess.DEVNULL, creationflags=0x08000000)
        return float(r.stdout.strip().replace(",", ".")) / 2
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def helper_vocalpropose(folder, quality="fast"):
    """2.12.0: proposed anchors from the vocals: the ORIGINAL video's vocals are separated (htdemucs on the
    graphics card; the Mel-Band RoFormer model for best quality), once per video and cached in sync_preview,
    and every chart vocal line is found in them. Nothing is applied: the editor shows them to keep or drop."""
    folder = Path(folder)
    py = cfg.separation()
    if py is None:
        print(NO_SEPARATION, flush=True)
        return 2
    py, kind = py
    model = "roformer" if quality == "best" else "drums" if quality == "drums" else "htdemucs"
    src = anchor_source(folder)
    sp = folder / "sync_preview"
    sp.mkdir(exist_ok=True)
    try:
        m0 = "htdemucs" if model == "drums" else model
        cached = (json.loads((sp / f"vocals_video_{m0}.json").read_text(encoding="utf-8")).get("source") == _file_sig(src)
                  and (m0 != "htdemucs" or (sp / "drums_video_htdemucs.flac").is_file()))
    except (OSError, ValueError):
        cached = False
    if kind == "cpu":
        print("Separating on the processor (slow).", flush=True)
    elif not cached:
        for k in range(17):
            b = _gpu_busy()
            if b is None or b < 50:
                break
            if k == 0:
                print(f"The graphics card is busy ({b:.0f} % in use: a game?). Waiting for it (up to 4 minutes)…", flush=True)
            if k == 16:
                print("Still busy: separating anyway (it may slow the game down for a moment).", flush=True)
                break
            time.sleep(15)
    afile = sp / "anchors_for_vocals.json"
    afile.write_text(json.dumps({"anchors": load_anchor_file(folder)}), encoding="utf-8")
    out = sp / ("drum_proposals.json" if model == "drums" else "vocal_proposals.json")
    if out.exists():
        out.unlink()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", MIOPEN_LOG_LEVEL="1", HF_HUB_DISABLE_PROGRESS_BARS="1", **cfg.separation_env())
    def on_line(line):
        if not line.strip() or any(n in line for n in VOCAL_NOISE) or line.strip().startswith("return torch."):
            return
        print(line, end="", flush=True)
    rc = _sep_run(py, kind, VOCAL_SCRIPT, [folder, src, afile, model, out], env, on_line)
    if rc or not out.is_file():
        print(f"Proposing anchors from the {'drums' if model == 'drums' else 'vocals'} failed (exit {rc}).", flush=True)
        return rc or 1
    print(RESULT_TAG + out.read_text(encoding="utf-8"))
    return 0


def helper_anchorsuggest(folder):
    """2.11.0 / 2.11.3: song times where an anchor would help, measured on the ORIGINAL video. Without anchors:
    the start and end, both sides of every jump in the delay curve (likely edits), stretches where the
    measurements are unclear, and drift. With anchors (Refresh suggestions): what the anchors still leave open:
    jumps between anchors, long gaps, measurements or note onsets that disagree with the anchors, beat-ambiguous
    spots; stretches between anchors that agree count as covered. The measurements are cached, so a refresh
    takes seconds."""
    import yarg_sync as y
    folder = Path(folder)
    anchors = load_anchor_file(folder)
    m = _anchor_measure(folder, anchors)
    measured = _measured_items(m, y)
    items = _anchor_items(m, anchors, measured, folder, y) if anchors else measured
    print(f"{len(items)} spot(s)" + (f", taking your {len(anchors)} anchor(s) into account" if anchors else "") + ":",
          flush=True)
    for it in items:
        print(f"  {y.mmss(it['t'])}  {it['why']}" + (f"  (measured {it['measured_ms']:.0f} ms)" if it["measured_ms"] is not None else ""), flush=True)
    print(RESULT_TAG + json.dumps({"items": items, "source": _file_sig(anchor_source(folder)),
                                   "with_anchors": len(anchors)}))
    return 0


def helper_anchorrepair(folder):
    """2.11.0: repair --anchors, always from the ORIGINAL video. If video.mp4 is an earlier repair, it is kept
    as a backup (Undo last change puts it back) and the original is repaired instead. The onset check before
    and after and the tool's own warning are passed on."""
    import yarg_sync as y
    folder = Path(folder)

    def check():
        m = re.search(r"(?m)^\s*video_start_time\s*=\s*(-?[\d.]+)", (folder / "song.ini").read_text(encoding="utf-8", errors="replace"))
        if not m:
            return {"verdict": "no delay", "windows": [0, 0], "delay_ms": None}
        v = y.verify_delay(folder, float(m.group(1)), folder / "video.mp4")
        return {"verdict": v.get("verdict"), "windows": list(v.get("windows") or (0, 0)), "delay_ms": float(m.group(1))}
    before = check()
    print(f"Before: {before['verdict']} {before['windows'][0]}/{before['windows'][1]} at {before['delay_ms']} ms", flush=True)
    cur = folder / "video.mp4"
    src = anchor_source(folder)
    moved = None
    ini_text = (folder / "song.ini").read_text(encoding="utf-8", errors="replace")
    if src.resolve() != cur.resolve():
        # put the original back as video.mp4 for the repair; the earlier repair becomes a backup
        moved = y._next_backup_name(folder, "orig")
        shutil.move(str(cur), str(moved))
        shutil.move(str(src), str(cur))
        print(f"Starting from the original download ({src.name}); the earlier repair is kept as {moved.name}.",
              flush=True)
    sig0 = video_sig(folder)
    # the anchors the editor shows (set on the original), handed to the tool explicitly
    (folder / "sync_preview").mkdir(exist_ok=True)
    afile = folder / "sync_preview" / "anchors_for_repair.json"
    afile.write_text(json.dumps({"anchors": load_anchor_file(folder)}), encoding="utf-8")
    p = subprocess.Popen([sys.executable, "-u", str(TOOL), "--folder", str(folder), "repair", "--anchors", str(afile)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    warning, refused, missed_line = None, None, None
    t_start = time.time()
    for line in p.stdout:
        print(line, end="", flush=True)
        if "WARNING: the note onsets disagree" in line:
            warning = line.strip().replace("WARNING: ", "")
        if "anchor(s) missed by more than" in line:
            missed_line = line.strip()
        if refused is None and ("Not swapping it in" in line or line.startswith("Refusing:")):
            refused = _refusal_reason(line, missed_line)
    p.wait()
    changed = video_sig(folder) != sig0 or (moved is not None and p.returncode == 0 and not refused)
    built = folder / "video.repaired.mp4"
    repaired_file = (_file_sig(built) if refused and built.is_file() and built.stat().st_mtime >= t_start - 5
                     else None)
    if moved is not None and (p.returncode != 0 or refused):
        # the repair did not happen: put everything back as it was
        shutil.move(str(cur), str(src))
        shutil.move(str(moved), str(cur))
        (folder / "song.ini").write_text(ini_text, encoding="utf-8")
        print("Nothing changed: the earlier video is back as video.mp4.", flush=True)
        changed = False
    after = check()
    print(f"After: {after['verdict']} {after['windows'][0]}/{after['windows'][1]} at {after['delay_ms']} ms", flush=True)
    if refused:
        print(f"Not used: {refused}." + (" The repaired video is kept as video.repaired.mp4: Preview it, and "
                                         "'Use it anyway' if it looks right." if repaired_file else ""), flush=True)
    print(RESULT_TAG + json.dumps({"before": before, "after": after, "changed": changed, "warning": warning,
                                   "ok": p.returncode == 0, "from_original": src.name, "refused": refused,
                                   "repaired_file": repaired_file}))
    return 0 if p.returncode == 0 else 1


def _refusal_reason(line, missed_line=None):
    """2.11.2: the tool's refusal, in a few words for the job summary and the song panel."""
    s = line.strip()
    m = re.search(r"verification only covers (\d+)%", s)
    if m:
        return f"the audio check covered only {m.group(1)} % of the song"
    if "misses your anchors" in s:
        return "the repaired video misses your anchors" + (
            f" ({missed_line.split(':', 1)[1].strip()})" if missed_line and ":" in missed_line else "")
    if "no better than the original" in s:
        return "the audio check found it no better than before"
    if "picture is" in s and "audio is" in s:
        return "the repaired file's picture and audio lengths differ (an encoding problem)"
    if s.startswith("Refusing:"):
        return s[len("Refusing:"):].strip().rstrip(".")
    return s.split(" Not swapping")[0].strip().rstrip(".")


def helper_anchoruse(folder):
    """2.11.2: 'Use it anyway': swap in the anchor repair the tool built but did not use; the current video is
    kept as a backup (Undo last change puts it back). song.ini gets the delay the frames give at the anchors."""
    import yarg_sync as y
    folder = Path(folder)
    built = folder / "video.repaired.mp4"
    if not built.is_file():
        raise RuntimeError("video.repaired.mp4 is not there any more")
    src = anchor_source(folder)
    backup = y._swap_in(folder, folder / "video.mp4", built, "orig")
    print(f"Swapped: previous -> {backup.name}, the anchor repair -> video.mp4", flush=True)
    orig = backup if src.name == "video.mp4" else src
    anchors = [(a["t"], a["delay_ms"] / 1000.0) for a in load_anchor_file(folder)]
    sign, offs = y._anchor_frame_offsets(orig, folder / "video.mp4", anchors, 0.0)
    comp = [o for o in offs if o is not None and abs(o) < 0.95]
    ms = float(sign * (sorted(comp)[len(comp) // 2] if comp else 0.0) * 1000.0)
    action, _old = y.set_ini_delay(folder / "song.ini", ms, force=True, allow_add=True)
    print(f"song.ini: {action} -> video_start_time = {ms:.2f} (from the frames at {len(comp)} anchor(s))", flush=True)
    print(RESULT_TAG + json.dumps({"delay_ms": ms, "backup": backup.name}))
    return 0


VENC = {"h264": ["-c:v", "libx264", "-preset", "medium", "-crf", "18"],
        "h265": ["-c:v", "libx265", "-preset", "medium", "-crf", "24",
                 "-x265-params", "log-level=error:keyint=90:min-keyint=30", "-tag:v", "hvc1"],
        "av1": ["-c:v", "libsvtav1", "-preset", "6", "-crf", "32", "-g", "90"]}     # as the tool's _venc


def helper_hevc(folder, vtype="av1", auto=False):
    """video.mp4 → the chosen type (h264 / h265 / av1), audio copied as it is, timing kept exactly. Runs at idle
    priority (a game gets the CPU first). Skipped when it already is that type. auto (after a download): H.265 / AV1
    are also skipped for a video that is already compact, 360p or smaller, or that would not get 5 % smaller; when
    the user asks for a type they get it. The original is kept as video.original.mp4 until it is cleaned up."""
    label, want = cfg.VIDEO_TYPES[vtype], {"h265": "hevc"}.get(vtype, vtype)
    saving = auto and vtype != "h264"
    folder = Path(folder)
    src = folder / "video.mp4"
    def probe(p):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,codec_name,height,start_time:stream_disposition=attached_pic:format=duration",
                            "-of", "json", str(p)], capture_output=True, text=True, timeout=60)
        j = json.loads(r.stdout or "{}")
        vs = [s for s in j.get("streams", []) if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")]
        aus = [s for s in j.get("streams", []) if s.get("codec_type") == "audio"]
        return (vs[0] if vs else {}), aus, _float((j.get("format") or {}).get("duration")) or 0
    def done(**kw):
        print(RESULT_TAG + json.dumps(dict({"ok": True}, **kw)))
        return 0
    if not src.is_file():
        print("no video.mp4", flush=True)
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    v, aus, dur = probe(src)
    codec, h = v.get("codec_name"), v.get("height") or 0
    if codec == want or (saving and vtype == "av1" and codec in ("hevc", "vp9")):
        has = {"hevc": "H.265", "h264": "H.264"}.get(codec, codec.upper())
        print(f"video.mp4 is already {has}: nothing to do", flush=True)
        return done(changed=False, why=f"already {has}")
    if saving and h and h <= 360:
        print(f"video.mp4 is {h}p: {label} would not make it smaller, kept as it is", flush=True)
        return done(changed=False, why=f"{h}p, too small to gain")
    st0 = src.stat()
    tmp = folder / "video.hevc.tmp.mp4"
    print(f"Converting video.mp4 ({codec}, {h}p, {dur / 60:.1f} min) to {label} at idle priority", flush=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-nostats", "-progress", "pipe:1", "-i", str(src), "-map", "0:V:0",
           "-map", "0:a?", *VENC[vtype],
           "-pix_fmt", "yuv420p", "-c:a", "copy", "-map_metadata", "0", "-movflags", "+faststart",
           str(tmp)]
    t0, last = time.time(), 0.0
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         errors="replace", creationflags=(0x40 | 0x08000000) if os.name == "nt" else 0)   # IDLE priority
    for line in p.stdout:
        if line.startswith("out_time_us=") and time.time() - last > 10:
            last = time.time()
            try:
                pos = int(line.split("=")[1]) / 1e6
                print(f"  {pos / 60:.1f} of {dur / 60:.1f} min", flush=True)
            except ValueError:
                pass
    p.wait()
    err = p.stderr.read() if p.stderr else ""
    if p.returncode != 0 or not tmp.is_file():
        print("Not converted (the video is unchanged): " + err[-300:].strip(), flush=True)
        try:
            tmp.unlink()
        except OSError:
            pass
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    v2, aus2, dur2 = probe(tmp)
    same_time = abs((_float(v2.get("start_time")) or 0) - (_float(v.get("start_time")) or 0)) < 0.002
    ok = v2.get("codec_name") == want and abs(dur2 - dur) < 0.1 and len(aus2) == len(aus) and same_time
    size2 = tmp.stat().st_size
    pct = round(100 * size2 / st0.st_size)
    if not ok:
        print(f"Not used: the converted file did not check out (length {dur2:.2f} s of {dur:.2f} s)", flush=True)
        tmp.unlink()
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    if saving and codec == "h264" and size2 > 0.95 * st0.st_size:
        tmp.unlink()
        print(f"{label} would be {pct} % of the size: no real saving, kept the original", flush=True)
        return done(changed=False, why=f"{label} would be {pct} % of the size")
    n, keep = 0, folder / "video.original.mp4"
    while keep.exists():
        n += 1
        keep = folder / f"video.original{n}.mp4"
    src.replace(keep)
    tmp.replace(src)
    print(f"Done in {time.time() - t0:.0f} s: video.mp4 is {label}, {pct} % of the size "
          f"({st0.st_size / 1e6:.0f} MB → {size2 / 1e6:.0f} MB). The original is kept as {keep.name}.", flush=True)
    return done(changed=True, type=label, pct=pct, original=keep.name, old_video=[st0.st_size, int(st0.st_mtime)])


def helper_convertvideo(folder):
    """2.8.3: video.webm / .mov → video.mp4. H.264 video is re-packaged as it is (no quality loss);
    anything else (VP8/VP9/AV1 …) is re-encoded to H.264 at near-lossless quality. Audio becomes stereo
    AAC. The result is checked (length, streams) before it is used; the original is kept as
    video.original.<ext> until it is cleaned up."""
    folder = Path(folder)
    src = alt_video(folder)
    if src is None:
        print("Nothing to convert (no video.webm / video.mov, or video.mp4 already exists)", flush=True)
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    def probe(p):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,codec_name:stream_disposition=attached_pic:format=duration",
                            "-of", "json", str(p)], capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout or "{}")
    info = probe(src)
    vids = [s for s in info.get("streams", []) if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")]
    auds = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not vids:
        print(f"{src.name} has no video stream", flush=True)
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    vcodec = vids[0].get("codec_name")
    dur = _float((info.get("format") or {}).get("duration")) or 0
    tmp = folder / "video.converting.tmp.mp4"
    audio = (["-map", "0:a:0?", "-c:a", "aac", "-b:a", "256k", "-ac", "2"]
             if not (auds and auds[0].get("codec_name") == "aac") else ["-map", "0:a:0?", "-c:a", "copy"])
    base = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:V:0"]
    tail = audio + ["-map_metadata", "0", "-movflags", "+faststart", str(tmp)]
    if vcodec == "h264":
        print(f"{src.name}: H.264 video, re-packaged as it is (no quality loss)", flush=True)
        tries = [base + ["-c:v", "copy"] + tail]
    else:
        print(f"{src.name}: {vcodec} video, re-encoded to H.264 (near-lossless); "
              f"this takes a while for a {dur / 60:.0f}-minute video", flush=True)
        tries = [base + ["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "16", "-qp_p", "18",
                         "-pix_fmt", "yuv420p"] + tail,
                 base + ["-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p"] + tail]
    t0 = time.time()
    ok = False
    for cmd in tries:
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and tmp.is_file():
            o = probe(tmp)
            d1 = _float((o.get("format") or {}).get("duration")) or 0
            ov = [s for s in o.get("streams", []) if s.get("codec_type") == "video"]
            oa = [s for s in o.get("streams", []) if s.get("codec_type") == "audio"]
            if ov and ov[0].get("codec_name") == "h264" and abs(d1 - dur) < 1.0 and (bool(oa) == bool(auds)):
                ok = True
                break
            print(f"The converted file did not check out (length {d1:.1f} s of {dur:.1f} s)", flush=True)
        else:
            print("ffmpeg: " + (r.stderr or "")[-300:].strip(), flush=True)
    if not ok:
        try:
            tmp.unlink()
        except OSError:
            pass
        print("Not converted: the original is unchanged.", flush=True)
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    n, keep = 0, folder / f"video.original{src.suffix}"
    while keep.exists():
        n += 1
        keep = folder / f"video.original{n}{src.suffix}"
    src.replace(keep)
    tmp.replace(folder / "video.mp4")
    print(f"Done in {time.time() - t0:.0f} s: video.mp4 ({dur:.1f} s, H.264). The original is kept as {keep.name}.",
          flush=True)
    print(RESULT_TAG + json.dumps({"ok": True, "original": keep.name}))
    return 0


def helper_stripcover(folder):
    """2.8.1: video.mp4 without its embedded cover image: a lossless copy of the real video, audio and
    subtitle streams; the old file is kept as video.withcover.mp4."""
    folder = Path(folder)
    src, tmp = folder / "video.mp4", folder / "video.nocover.tmp.mp4"
    def probe(p):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type:stream_disposition=attached_pic:format=duration", "-of", "json", str(p)],
                           capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout or "{}")
    before = probe(src)
    vids = [s for s in before.get("streams", []) if s.get("codec_type") == "video"]
    if not any((s.get("disposition") or {}).get("attached_pic") for s in vids):
        print("video.mp4 has no embedded cover image: nothing to do", flush=True)
        print(RESULT_TAG + json.dumps({"ok": True, "changed": False}))
        return 0
    print("Copying the video without its cover image (lossless, no re-encoding)", flush=True)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:V", "-map", "0:a?", "-map", "0:s?",
                        "-c", "copy", "-map_metadata", "0", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        # 2.16.4: a subtitle stream an .mp4 cannot hold (closed captions, eia_608: Finger Eleven - One Thing):
        # copy without the subtitles; YARG doesn't use them
        print("The subtitle stream cannot be copied into an .mp4; copying without it", flush=True)
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:V", "-map", "0:a?",
                            "-c", "copy", "-map_metadata", "0", "-movflags", "+faststart", str(tmp)],
                           capture_output=True, text=True)
    after = probe(tmp) if tmp.is_file() else {}
    d0 = _float((before.get("format") or {}).get("duration")) or 0
    d1 = _float((after.get("format") or {}).get("duration")) or 0
    ok = (r.returncode == 0 and any(s.get("codec_type") == "video" for s in after.get("streams", []))
          and not any((s.get("disposition") or {}).get("attached_pic") for s in after.get("streams", []))
          and abs(d0 - d1) < 1.0)
    if not ok:
        print("Not changed: the copy did not check out. " + (r.stderr or "")[-400:], flush=True)
        try:
            tmp.unlink()
        except OSError:
            pass
        print(RESULT_TAG + json.dumps({"ok": False}))
        return 1
    n, keep = 0, folder / "video.withcover.mp4"
    while keep.exists():
        n += 1
        keep = folder / f"video.withcover{n}.mp4"
    src.replace(keep)
    tmp.replace(src)
    print(f"Done: video.mp4 has no cover image now ({d1:.1f} s, same as before). The old file is {keep.name}.", flush=True)
    print(RESULT_TAG + json.dumps({"ok": True, "changed": True, "backup": keep.name}))
    return 0


def _fp_strip(fp):
    """2.24.0: the 8 s parts, small, for the same-recording strips in the song panel: [t0, t1, ber, lag ms]."""
    return {"parts": [[p["t0"], p["t1"], p["ber"], p["lag_ms"]] for p in fp.get("parts") or []],
            "song_len_s": fp.get("song_len_s"), "video_len_s": fp.get("video_len_s")}


def helper_fp(folder):
    """Same recording? Chromaprint fingerprint of the song's stems vs the video's audio."""
    import gui2_fingerprint as fpm
    folder = Path(folder)
    import gui2_audio
    if gui2_audio.strip_state(folder)["stripped"]:
        print("The video's audio was stripped: nothing to compare.")
        print(RESULT_TAG + json.dumps({"verdict": "n/a, video stripped"}))
        return 0
    d = _float(_ini_get(folder, "video_start_time"))
    print("Fingerprinting the song and the video's audio (Chromaprint)...", flush=True)
    fp = fpm.compare(folder, delay_ms=d)
    res = {k: fp[k] for k in ("verdict", "match_share", "no_match_ranges", "global_ber")}
    res["strip"] = _fp_strip(fp)
    print(f"{res['verdict']}: {int(res['match_share'] * 100)} % of the song's 8 s parts match the video's audio")
    print(RESULT_TAG + json.dumps(res))
    return 0


# ------------------------------------------------------------------ HTTP

def _local(handler):
    local = {"127.0.0.1", "localhost", "::1"}
    host = (handler.headers.get("Host") or "").rsplit(":", 1)[0]
    if host not in local:
        return False
    origin = handler.headers.get("Origin")
    return not origin or urlparse(origin).hostname in local


STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8"}


def busy_count():
    """Work that must not be cut off: jobs, songs being added, programs being installed."""
    app = Handler.app
    return (sum(j.status == "queued" or j.busy() for j in list(app.jobs.items)) if app else 0) + \
        gui2_setup.installing() + bool(app and app.adder.now)


def hold_jobs(on):
    """For an update: False when something is still running."""
    app = Handler.app
    if app and not app.jobs.hold(on):
        return False
    if on and busy_count():
        if app:
            app.jobs.hold(False)
        return False
    return True


def quit_server():
    """Everything stops, each song is left whole, then this process ends."""
    if Handler.closing:
        return
    Handler.closing = True

    def run():
        try:
            Handler.updater.stop()
            Handler.sepset.close()
            if Handler.app:
                Handler.app.shutdown()
            t = time.time()
            while gui2_setup.installing() and time.time() - t < 120:      # a half-installed program would not work
                time.sleep(0.5)
        finally:
            os._exit(0)
    threading.Thread(target=run, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    app = None
    closing = False
    pages, page_seen, page_bye = [], False, False       # the open windows (static/here.js), and how the last one left
    updater = None
    sepset = None            # sets up vocal and drum separation (gui2_separation.py)
    requests = 0             # rhythmsync_app.py stops the server when no page asks for anything any more

    def log_message(self, *a):
        pass

    def end_headers(self):
        """On every answer: other websites can't show RhythmSync inside their own pages, and the page runs no
        scripts from anywhere else."""
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; script-src 'self' 'unsafe-inline'; "
                                                    "object-src 'none'; base-uri 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def send_json(self, obj, status=200):
        data = json.dumps(cfg.hide_home(obj)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_index(self):
        """index.html with the visible name filled in ({{APP_NAME}})."""
        data = (STATIC / "index.html").read_text(encoding="utf-8").replace("{{APP_NAME}}", APP_NAME).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES[".html"])
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, path, ctype):
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return cfg.show_home(json.loads(self.rfile.read(n).decode("utf-8"))) if n else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        app = self.app
        if u.path == "/api/app" and _local(self):
            return self.send_json({"home": str(HERE), "busy": busy_count(), "requests": Handler.requests,
                                   "pages": len(Handler.pages), "seen": Handler.page_seen, "bye": Handler.page_bye,
                                   "closing": Handler.closing})
        Handler.requests += 1
        if u.path == "/setup" or (app is None and u.path in ("/", "/index.html")):
            return self.send_file(STATIC / "setup.html", STATIC_TYPES[".html"])
        if u.path in ("/", "/index.html"):
            return self.send_index()
        if u.path.startswith("/static/"):
            name = u.path[len("/static/"):]
            p = STATIC / name
            if "/" in name or "\\" in name or p.suffix not in STATIC_TYPES or not p.is_file():
                return self.send_json({"error": "not found"}, 404)
            return self.send_file(p, STATIC_TYPES[p.suffix])
        if not u.path.startswith("/api/"):
            return self.send_json({"error": "not found"}, 404)
        if not _local(self):
            return self.send_json({"error": "request not from this machine"}, 403)
        if u.path == "/api/here":
            return self.here()
        if u.path == "/api/setup":
            return self.send_json(gui2_setup.status(app))
        if u.path == "/api/update":
            return self.send_json(self.updater.status())
        if u.path == "/api/separation":
            return self.send_json(self.sepset.status())
        if app is None:
            return self.send_json({"error": "choose your folder on the setup page first"}, 409)
        try:
            if u.path == "/api/home":
                rows = [song_info(app, n) for n in list_songs(app.working)]
                counts = {}
                for r in rows:
                    counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1
                items = app.cleanup_list()
                self.send_json({"working": str(app.working), "songs": len(rows), "counts": counts, "build": BUILD,
                                "video_type": cfg.video_type(),
                                "settings": app.state.data["settings"],
                                "cleanup": {"n": len(items), "bytes": sum(i["size"] for i in items),
                                            "safe_bytes": sum(i["size"] for i in items if i["safe"])},
                                "summaries": [_scored_summary(x) for x in app.state.data["summaries"][-3:]]})
            elif u.path == "/api/songs":
                try:
                    app.con_scan()                       # new Rock Band CONs in the Working folder
                except Exception as e:
                    print(f"could not look for CONs: {e}")
                rows = [song_info(app, n) for n in list_songs(app.working)]
                self.send_json({"working": str(app.working), "songs": rows,
                                "summary": (lambda x: _scored_summary(x) if x else None)((app.state.data["summaries"] or [None])[-1]),
                                "con_gone": len(all_songs(app.working)) - len(rows),
                                "con_problems": app.con_problems()})
            elif u.path == "/api/song":
                self.send_json(song_info(app, app.folder(q.get("name", "")).name, full=True))
            elif u.path == "/api/peaks":                 # 2.23.0: light waveforms for the song panel's animations
                self.send_json(peaks_for(app.folder(q.get("name", "")), q.get("src") == "video"))
            elif u.path == "/api/cover":                 # 2.23.0: a small cached album-art thumbnail
                p = cover_thumb(app.folder(q.get("name", "")))
                if p is None:
                    self.send_json({"error": "no album art"}, 404)
                else:
                    data = p.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "max-age=3600")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            elif u.path == "/api/jobs":
                self.send_json({"jobs": app.jobs.snapshot(), "now": time.time(), "clips": app.clips.status(),
                                "bg": app.bg.status(), "queue": app.jobs.summary(),
                                "bgprep": dict(app.bgprep, on=app.setting("bg_prep") is not False),
                                "features": app.features(), "songs_v": app.watch.version,
                                "adding": app.adder.status(), "auto_sync": app.setting("auto_sync") is True,
                                "upd": self.updater.status(), "sepset": self.sepset.status()})
            elif u.path == "/api/job":
                j = app.jobs.get(int(q.get("id", 0)))
                self.send_json(j.to_page(log=True) if j else {"error": "job not found"}, 200 if j else 404)
            elif u.path == "/api/song-log":
                js = [j for j in app.jobs.items if j.song == q.get("name")]
                self.send_json({"log": "".join(js[-1].lines[-400:]) if js else ""})
            elif u.path == "/api/anchors":
                f = app.folder(q.get("name", ""))
                st = app.state.song(f.name)
                dismissed = set(round(x, 1) for x in st.get("anchor_dismissed", []))
                sug = st.get("anchor_suggest") or {}
                src = anchor_source(f)
                if sug.get("source") != _file_sig(src):
                    sug = {}          # found on another video (or by the first test build): find them again
                anchors, stale = anchor_state(f)
                self.send_json({"anchors": anchors, "stale": stale,
                                "source": src.name, "source_is_current": src.name == "video.mp4",
                                "source_time": int(src.stat().st_mtime) if src.is_file() else None,
                                "suggest": {"at": sug.get("at"), "with_anchors": sug.get("with_anchors", 0),
                                            "items": [i for i in sug.get("items", []) if round(i["t"], 1) not in dismissed]},
                                "delay_ms": _float(_ini_get(f, "video_start_time")),
                                "last_repair": _last_repair_view(f, st),
                                "audio": (anchor_audio_ready(f) or {}).get("files", []),
                                "vocal": _vocal_view(st, src),
                                "extra_audio": _extra_audio(f, src),
                                "lyrics": _lyrics_view(f, src),
                                "sep_progress": _sep_progress(f),
                                "plan": _plan_view(f, src),
                                "vocal_part": has_vocal_part(f),
                                "drum": _vocal_view(st, src, "anchor_drum", "drum_dismissed"),
                                "beats": chart_beats(f),
                                "title": st.get("title") or f.name,
                                "clips": sorted(p.name for p in (f / "sync_preview").glob("p_anc_*.mp4"))
                                if (f / "sync_preview").is_dir() else []})
            elif u.path == "/api/preview-file":
                self._serve_clip(app.folder(q.get("name", "")), q.get("file", "preview.mp4"))
            elif u.path == "/api/cleanup":
                self.send_json({"items": app.cleanup_list()})
            elif u.path == "/api/listen":
                spot = q.get("spot") == "1"
                rows = []
                for n in list_songs(app.working):
                    i = song_info(app, n)
                    if i["bucket"] == "ear" or (spot and i["bucket"] == "ready" and not i["ear"]):
                        if not i["has_video"] or i["audio_stripped"] or i["delay_ms"] is None:
                            continue        # nothing to listen to yet (no delay: pick another video first)
                        sp = listen_spots(app, n, spot_check=(i["bucket"] == "ready"))
                        app.clips.want(n, sp)
                        f = app.working / n / "sync_preview"
                        for s in sp:
                            s["ready"] = clip_ready(f / s["file"])
                        full = clip_name("full", None, app.mix(), sp[0]["compare"] if sp else False,
                                         preview_sig(app.working / n))
                        rows.append({"name": n, "title": i["title"], "artist": i["artist"],
                                     "verdict": i["verdict"], "score": i.get("score"), "bucket": i["bucket"], "stuck": i.get("stuck"),
                                     "spots": sp, "full_file": full, "full_ready": (f / full).is_file()})
                self.send_json({"songs": rows, "clips": app.clips.status(), "mix": app.mix(), "view": app.view()})
            elif u.path == "/api/why":                 # 2.17.0
                self.send_json({"rows": app.why_list()})
            elif u.path == "/api/prep":                    # 2.20.0: the editor's progress pane
                n = app.folder(q.get("name", "")).name
                self.send_json({"steps": prep_steps(app, n), "bg": app.bgprep})
            elif u.path == "/api/summaries":
                self.send_json({"summaries": [_scored_summary(x) for x in app.state.data["summaries"]]})
            else:
                self.send_json({"error": "not found"}, 404)
        except ValueError as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:
            self.send_json({"error": f"GUI error: {e!r}"}, 500)

    def _serve_clip(self, folder, fname):
        if re.fullmatch(r"anchor_(song|vocals|drums|video|videovocals|videodrums)\.flac", fname or ""):
            ctype = "audio/flac"
        elif fname == "video.repaired.mp4":
            ctype = "video/mp4"         # 2.11.2: Preview of an anchor repair the tool did not use
        elif not re.fullmatch(r"(preview|preview_compare|[qp]_[\w.-]+)\.mp4", fname or ""):
            return self.send_json({"error": "unknown preview file"}, 400)
        path = folder / ("" if fname == "video.repaired.mp4" else "sync_preview") / fname
        if not path.is_file():
            return self.send_json({"error": "no clip yet"}, 404)
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", ctype if fname.endswith(".flac") else "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            pass

    def here(self):
        """An open window holds this request for as long as it is open. It is told how many jobs would be cut off."""
        import select
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        Handler.pages.append(self)
        Handler.page_seen, Handler.page_bye = True, False
        last, at = None, 0
        try:
            while True:
                n = busy_count() if os.environ.get("RHYTHMSYNC_APP") else 0
                if n != last or time.time() - at > 15:
                    self.wfile.write(f"data: {n}\n\n".encode())
                    self.wfile.flush()
                    last, at = n, time.time()
                if select.select([self.connection], [], [], 1.0)[0] and not self.connection.recv(1024):
                    break
        except (OSError, ValueError):
            pass
        finally:
            Handler.pages.remove(self)

    def drop_file(self, app, u):
        Handler.requests += 1
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            n = int(self.headers.get("Content-Length") or 0)
            app.adder.drop_file(q.get("id"), q.get("path"), self.rfile, n, float(q.get("t") or 0) / 1000)
            return self.send_json({"ok": True})
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        except OSError as e:
            return self.send_json({"error": f"the file could not be written: {e.strerror or e}"}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        app = self.app
        if not _local(self):
            return self.send_json({"error": "request not from this machine"}, 403)
        if u.path == "/api/drop-file" and app is not None:   # a dropped file: its bytes are the whole request
            return self.drop_file(app, u)
        b = self.body()
        if u.path == "/api/bye":                             # a page is left: closed, loaded again or another page
            Handler.page_bye = True
            return self.send_json({"ok": True})
        if u.path == "/api/quit":
            quit_server()
            return self.send_json({"ok": True})
        Handler.requests += 1
        if u.path == "/api/pick":                            # the Browse buttons, also on the first start
            kinds = {"folder": "Choose a folder", "folders": "Choose song folders, or a folder of songs",
                     "files": "Choose Rock Band CONs", "file": "Choose a program"}
            try:
                if b.get("kind") not in kinds:
                    raise ValueError("unknown kind")
                return self.send_json({"paths": gui2_add.pick(b["kind"], kinds[b["kind"]], str(b.get("start") or ""))})
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if u.path == "/api/install-tool":
            try:
                gui2_setup.install(b.get("tool"))
                return self.send_json({"ok": True})
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if u.path == "/api/update":
            do = {"check": self.updater.check, "update": self.updater.update, "later": self.updater.later,
                  "stop": self.updater.stop}.get(b.get("do"))
            try:
                if do is None:
                    raise ValueError("unknown action")
                do()
                return self.send_json(self.updater.status())
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if u.path == "/api/separation":
            do = {"start": self.sepset.begin, "stop": self.sepset.stop, "remove": self.sepset.remove,
                  "test": self.sepset.retest}.get(b.get("do"))
            try:
                if do is None:
                    raise ValueError("unknown action")
                do()
                return self.send_json(self.sepset.status())
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if u.path == "/api/setup":
            try:
                with SETUP_LOCK:
                    values = gui2_setup.check(b)
                    cfg.save(values)
                    if self.app is None:
                        start_app(cfg.get("working"))
                        gui2_setup.apply(self.app, values)      # over anything an older state file holds
                        restart = False
                    else:
                        restart = gui2_setup.apply(self.app, values)
                return self.send_json({"ok": True, "restart": restart})
            except (OSError, ValueError) as e:
                return self.send_json({"error": str(e)}, 400)
        if app is None:
            return self.send_json({"error": "choose your folder on the setup page first"}, 409)
        name = b.get("name", "")
        try:
            if u.path == "/api/verify":
                names = [n for n in list_songs(app.working) if not app.state.song(n).get("novideo_locked")
                         and not app.is_done(n)] \
                    if b.get("all") else [app.folder(name).name]
                bid = app.new_batch("verify", names) if len(names) > 1 else None
                ids = [j.id for j in (app.queue_check(n, bid) for n in names) if j]
                if bid:
                    app.batches[bid]["songs"] = [n for n in names if (app.working / n / "video.mp4").is_file()]
                self.send_json({"queued": ids})
            elif u.path == "/api/sync":
                if b.get("all"):
                    names = [r["name"] for r in (song_info(app, n) for n in list_songs(app.working))
                             if r["has_video"] and r["bucket"] == "needs" and not r.get("ear_note")]
                else:
                    names = [app.folder(name).name]
                bid = app.new_batch("sync", names) if len(names) > 1 else None
                ids = [j.id for j in (app.queue_sync(n, bid) for n in names) if j]
                self.send_json({"queued": ids})
            elif u.path == "/api/ear":
                app.folder(name)
                st = app.state.song(name)
                st["ear"] = bool(b.get("value"))
                if st["ear"]:
                    st.pop("ear_note", None)
                app.hist(name, "Ear: sounds good" if st["ear"] else "Ear tick removed")
                app.state.save()
                self.send_json({"ok": True})
            elif u.path == "/api/ear-note":
                f = app.folder(name)
                st = app.state.song(name)
                st["ear"] = False
                st["ear_note"] = {"reason": (b.get("reason") or "other")[:80], "text": (b.get("text") or "")[:300],
                                  "at": int(time.time()), "sig": video_sig(f)}
                app.hist(name, "Ear: sounds off", "done", st["ear_note"]["reason"])
                app.state.save()
                self.send_json({"ok": True})
            elif u.path == "/api/action":
                self.send_json(self._action(name, b))
            elif u.path == "/api/anchors":
                f = app.folder(name)
                rows = save_anchor_file(f, b.get("anchors") or [])
                self.send_json({"ok": True, "anchors": rows})
            elif u.path == "/api/vocal-dismiss":
                f = app.folder(name)
                with app.state.lock:
                    lst = app.state.song(f.name).setdefault("drum_dismissed" if b.get("src") == "drums"
                                                             else "vocal_dismissed", [])
                    lst.append(round(float(b.get("t")), 1))
                app.state.save()
                self.send_json({"ok": True})
            elif u.path == "/api/anchor-dismiss":
                f = app.folder(name)
                with app.state.lock:
                    lst = app.state.song(f.name).setdefault("anchor_dismissed", [])
                    lst.append(round(float(b.get("t")), 1))
                app.state.save()
                self.send_json({"ok": True})
            elif u.path == "/api/download":
                f = app.folder(name)
                url = (b.get("url") or "").strip()
                if url and not re.match(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", url):
                    raise ValueError("only YouTube links can be downloaded")
                meta = {"act": "download", "tkind": "download", "url": url or None,
                        "idx": int(b["idx"]) if not url else None}
                label = "Download pasted link" if url else f"Download result #{int(b['idx']) + 1}"
                j = Job("download", name, label, [], meta)
                meta["est"] = app.estimate("download", name)
                j.plan = [{"title": label, "tkind": "download", "status": "pending", "est": meta["est"]}]
                self.send_json({"queued": [app.jobs.add(j).id]})
            elif u.path == "/api/stop":
                self.send_json({"ok": app.jobs.stop(int(b.get("id", 0)))})
            elif u.path == "/api/add":
                self.send_json(app.adder.add([str(p) for p in b.get("paths") or []], b.get("sure") is True))
            elif u.path == "/api/add-stop":
                app.adder.stop = True
                self.send_json({"ok": True})
            elif u.path == "/api/drop-begin":
                self.send_json(app.adder.drop_begin([str(n) for n in b.get("names") or []], int(b.get("bytes") or 0)))
            elif u.path == "/api/drop-end":
                self.send_json(app.adder.drop_end(str(b.get("id")), b.get("cancel") is True))
            elif u.path == "/api/open-folder":
                f = app.folder(name) if name else app.working
                os.startfile(str(f)) if os.name == "nt" else subprocess.Popen(["xdg-open", str(f)])
                self.send_json({"ok": True})
            elif u.path == "/api/park":
                self.send_json({"ok": True, "file": app.park_video(name)})
            elif u.path == "/api/unpark":
                app.unpark_video(name, b.get("file"))
                app.queue_check(name)
                self.send_json({"ok": True})
            elif u.path == "/api/delete-leftovers":
                ok, err = app.delete_leftovers(name)
                self.send_json({"deleted": ok, "errors": err})
            elif u.path == "/api/settings":
                s = app.state.data["settings"]
                if "video_type" in b:
                    if b["video_type"] not in cfg.VIDEO_TYPES or len(b) != 1:
                        raise ValueError("choose a video type")
                    cfg.save(b)
                    app.apply_codec_setting()
                    return self.send_json({"ok": True})
                if (b.get("mix") in ("vocals", "full") or b.get("view") in ("current", "ab")
                        or isinstance(b.get("bg_previews"), bool)
                        or isinstance(b.get("auto_sync"), bool)
                        or isinstance(b.get("bg_prep"), bool)) and len(b) == 1:
                    s.update(b)                     # the preview switches only
                    app.state.save()
                    app.apply_codec_setting()
                    return self.send_json({"ok": True, "settings": s})
                raise ValueError("unknown setting")
            elif u.path == "/api/finish-plan":
                names = b.get("names") or [n for n in list_songs(app.working)
                                           if (app.working / n / "video.mp4").is_file() and not app.is_done(n)
                                           and not app.state.song(n).get("novideo_locked")]
                self.send_json({"rows": app.finish_plan(names)})
            elif u.path == "/api/con-reread":
                self.send_json({"queued": app.con_reread(str(b.get("file") or ""))})
            elif u.path == "/api/finish":
                self.send_json({"queued": [app.queue_finish(list(b.get("names") or []), b.get("trim"), b.get("strip"),
                                                            b.get("clean"), bool(b.get("confirmed_extra"))).id]})
            elif u.path == "/api/cleanup":
                self.send_json({"queued": [app.queue_cleanup(list(b.get("paths") or [])).id]})
            elif u.path == "/api/lock-novideo":
                names = list(b.get("names") or ([name] if name else []))
                done = app.lock_novideo(names, bool(b.get("lock", True)))
                self.send_json({"ok": True, "count": len(done)})
            elif u.path == "/api/search-count":
                todo, sk = app.search_candidates(bool(b.get("include_with_video")), bool(b.get("again")))
                self.send_json({"count": len(todo), "skipped_cached": sk})
            elif u.path == "/api/search-all":
                ids = app.queue_search_all(bool(b.get("include_with_video")), bool(b.get("again")))
                self.send_json({"queued": ids})
            elif u.path == "/api/job-next":
                self.send_json({"ok": app.jobs.do_next(int(b.get("id") or 0))})
            else:
                self.send_json({"error": "not found"}, 404)
        except (ValueError, KeyError) as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:                      # never drop the connection on a bug
            self.send_json({"error": f"GUI error: {e!r}"}, 500)

    def _action(self, name, b):
        app = self.app
        act = b.get("action")
        at = _float(b.get("at"))
        f = app.folder(name)
        if act in ("ab", "fullmix", "fullsong"):
            # the Vocals | Full mix switch applies to every preview; "fullmix" = an A/B clip in full-mix mode
            mix = "full" if act == "fullmix" else (b.get("mix") if b.get("mix") in ("vocals", "full") else app.mix())
            kind = "full" if act == "fullsong" else "clip"
            if kind == "full":
                at = None
            args = []
            if kind == "clip":
                args += ["--length", "25"]
                if at is not None:
                    args += ["--at", f"{at:g}"]
            has_backup = any(re.fullmatch(r"video\.(orig|originaltiming)\d*\.mp4", p.name) for p in f.iterdir())
            view = b.get("view") if b.get("view") in ("current", "ab") else app.view()
            compare = has_backup and view == "ab"
            if compare:
                args.append("--compare")
            if mix == "full":
                args.append("--full-mix")
            cache = clip_name(kind, at, mix, compare, preview_sig(f))
            if clip_ready(f / "sync_preview" / cache):
                # already built in this mode: no rebuild. A song that was moved out and back in lost its record
                made = app.state.song(name).setdefault("clips_made", [])
                if not any(c.get("file") == cache for c in made):
                    made.append({"file": cache, "kind": kind, "at": at, "mix": mix, "compare": compare,
                                 "sig": video_sig(f), "built": int((f / "sync_preview" / cache).stat().st_mtime)})
                    app.state.save()
                return {"queued": [], "cached": cache}
            label = ("Full-song preview" if kind == "full" else "Preview 25 s") + \
                (" · full mix" if mix == "full" else " · vocals") + (" · before/after" if compare else "")
            if at is not None:
                label += f" @ {int(at // 60)}:{int(at % 60):02d}"
            j = app.queue_tool(name, "preview", args, label, "fullsong" if kind == "full" else "ab",
                               "fullsong" if kind == "full" else "preview",
                               {"cache_file": cache, "mix": mix, "clip_kind": kind, "clip_at": at, "compare": compare})
        elif act == "anchor-clip":
            # 2.11.0: an 8 s loop at an exact delay, for setting an anchor by eye and ear
            f = app.folder(name)
            t, d = float(b.get("at")), float(b.get("delay_ms"))
            sid = zlib.crc32(json.dumps(video_sig(f)["video"]).encode()) % 100000000
            cache = f"p_anc_{round(t * 10)}_{'m' if d < 0 else ''}{abs(round(d))}_{sid}.mp4"
            if (f / "sync_preview" / cache).is_file():
                return {"queued": [], "cached": cache}
            j = app.queue_tool(name, "preview", ["--at", f"{t:.2f}", "--length", "8", "--offset", f"{d:.2f}", "--full-mix"],
                               f"Anchor preview {int(t // 60)}:{t % 60:04.1f} at {d:.0f} ms", act, "preview",
                               {"cache_file": cache, "clip_kind": "anchor", "clip_at": t, "mix": "anchor", "compare": False})
            return {"queued": [j.id], "file": cache}
        elif act == "anchor-prep":
            f = app.folder(name)
            if anchor_audio_ready(f):
                return {"queued": [], "ready": True}
            j = app._job("anchorprep", name, "Prepare audio for the anchor editor",
                         [ME, "--helper", "anchorprep", str(f)], act, "anchorprep", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "anchor-suggest":
            f = app.folder(name)
            j = app._job("anchorsuggest", name, "Find spots that need an anchor",
                         [ME, "--helper", "anchorsuggest", str(f)], act, "anchorsuggest", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "anchor-lyrics":             # 2.13.1: live lyrics (whole song, or the lines in a range)
            f = app.folder(name)
            rng = b.get("range")
            LYRICS.send({"folder": str(f), "video": str(anchor_source(f)), "anchors": b.get("anchors"),
                         "range": [float(rng[0]), float(rng[1])] if rng else None,
                         "mode": b.get("mode") if b.get("mode") in ("est", "ear") else None})
            return {"ok": True}
        elif act == "anchor-plan":               # 2.14.0: the after-repair preview's plan
            f = app.folder(name)
            PLANNER.send({"folder": str(f), "video": str(anchor_source(f)), "anchors": b.get("anchors") or []})
            return {"ok": True}
        elif act == "anchor-plan-stop":
            PLANNER.stop()
            return {"ok": True}
        elif act == "anchor-lyrics-warm":        # 2.20.0: load Whisper while Demucs separates
            LYRICS.send({"cmd": "warm"})
            return {"ok": True}
        elif act == "anchor-lyrics-stop":
            LYRICS.stop()
            return {"ok": True}
        elif act == "anchor-extra":
            f = app.folder(name)
            mode = "lyrics" if b.get("mode") == "lyrics" else "vocals"
            j = app._job("anchorextra", name, "Separate the vocals for the editor" if mode == "vocals"
                         else "Find the lyrics for the editor", [ME, "--helper", "anchorextra", str(f), mode], act,
                         "anchorextra", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "anchor-drums":                     # 2.16.0
            f = app.folder(name)
            j = app._job("drumpropose", name, "Propose anchors from drums",
                         [ME, "--helper", "vocalpropose", str(f), "drums"], act, "vocalpropose", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "anchor-vocals":
            f = app.folder(name)
            q = "best" if b.get("quality") == "best" else "fast"
            j = app._job("vocalpropose", name, "Propose anchors from vocals" + (" (best quality)" if q == "best" else ""),
                         [ME, "--helper", "vocalpropose", str(f), q], act, "vocalpropose", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "anchor-use":
            f = app.folder(name)
            ar = app.state.song(f.name).get("anchor_repair") or {}
            if not ar.get("repaired_file") or _file_sig(f / "video.repaired.mp4") != ar["repaired_file"]:
                raise ValueError("there is no unused anchor repair for this song any more: run Repair with anchors again")
            j = app._job("anchoruse", name, "Use the anchor repair anyway", [ME, "--helper", "anchoruse", str(f)], act,
                         "anchorrepair", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "anchor-repair":
            f = app.folder(name)
            if len(load_anchor_file(f)) < 1:
                raise ValueError("set at least one anchor first")
            if anchor_state(f)[1]:
                raise ValueError("these anchors were set on another video: check them again in the editor first")
            j = app._job("anchorrepair", name, "Repair with anchors", [ME, "--helper", "anchorrepair", str(f)], act,
                         "anchorrepair", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "hevc":
            f = app.folder(name)
            if not (f / "video.mp4").is_file():
                raise ValueError("this song has no video.mp4")
            vt = b.get("video_type") or cfg.video_type()
            if vt not in cfg.VIDEO_TYPES:
                raise ValueError("choose a video type")
            j = app._job("hevc", name, f"Convert to {cfg.VIDEO_TYPES[vt]}", [ME, "--helper", "hevc", str(f), vt], act, "hevc",
                         {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "convertvideo":
            f = app.folder(name)
            a = alt_video(f)
            if a is None:
                raise ValueError("this song has no video.webm / video.mov to convert (or already has video.mp4)")
            j = app._job("convert", name, f"Convert {a.name} to video.mp4", [ME, "--helper", "convertvideo", str(f)],
                         act, "convert", {"low_priority": True})
            return {"queued": [j.id]}
        elif act == "stripcover":
            f = app.folder(name)
            if not (f / "video.mp4").is_file():
                raise ValueError("this song has no video.mp4")
            j = app._job("cover", name, "Remove the cover image from video.mp4",
                         [ME, "--helper", "stripcover", str(f)], act, "cover", {})
            return {"queued": [j.id]}
        elif act == "forceapply":
            j = app.queue_tool(name, "apply", ["--force"], "Use the measured delay (apply --force)", act, "apply")
            return {"queued": [j.id]}
        elif act == "audacity":
            j = app.queue_tool(name, "audacity", [], "Open in Audacity", act, "audacity")
        elif act == "repair":
            j = app.queue_tool(name, "repair", [], "Repair", act, "repair")
        elif act == "repair-chords":
            j = app.queue_tool(name, "repair", ["--chords"], "Repair by chords", act, "chords")
        elif act == "fix":
            j = app.queue_tool(name, "fix", [], "Fix speed", act, "fix")
        elif act == "trim":
            j = app.queue_tool(name, "trim", [], "Trim", act, "trim")
        elif act == "undo":
            f = app.folder(name)
            tn = app.state.song(f.name).get("tune")
            if tn and tn.get("sig") == video_sig(f):          # 3.2.0: undo the fine-tune: the previous delay back
                j = app._job("untune", name, "Undo the fine-tune", [ME, "--helper", "setdelay", str(f), str(tn["prev_ms"])],
                             act, "restore")
            else:
                j = app.queue_tool(name, "restore", [], "Undo last change", act, "restore")
        elif act == "search":
            tmp = HERE / "tmp"
            tmp.mkdir(exist_ok=True)
            rp = tmp / f"search_{int(time.time() * 1000)}.json"
            # 3.10.6: the best results' resolution is looked up when they tie, but not soon after YouTube blocked this PC
            calm = time.time() - (app.state.data.get("yt_blocked_at") or 0) > YT_BLOCK_H * 3600
            j = app.queue_tool(name, "video-search", ["--limit", "8", "--fresh", "--report", str(rp)]
                               + (["--tie-heights"] if calm else []), "Search for videos", act, "search")
        else:
            raise ValueError(f"unknown action {act}")
        return {"queued": [j.id]}


SETUP_LOCK = threading.Lock()


def start_app(working):
    app = App(working)
    app.queue_missing_fps()          # fingerprint songs that don't have one for their current video
    Handler.app = app


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--helper":
        mode = sys.argv[2]
        if mode == "check":
            sys.exit(helper_check(sys.argv[3]))
        if mode == "fp":
            sys.exit(helper_fp(sys.argv[3]))
        if mode == "anchorprep":
            sys.exit(helper_anchorprep(sys.argv[3]))
        if mode == "anchorsuggest":
            sys.exit(helper_anchorsuggest(sys.argv[3]))
        if mode == "anchorrepair":
            sys.exit(helper_anchorrepair(sys.argv[3]))
        if mode == "vocalpropose":
            sys.exit(helper_vocalpropose(sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "fast"))
        if mode == "anchorextra":
            sys.exit(helper_anchorextra(sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "vocals"))
        if mode == "anchoruse":
            sys.exit(helper_anchoruse(sys.argv[3]))
        if mode == "setdelay":                     # 3.2.0: Undo of a fine-tune
            write_delay(Path(sys.argv[3]), float(sys.argv[4]))
            print(f"song.ini: video_start_time = {float(sys.argv[4]):.2f} (the delay before the fine-tune)")
            print(RESULT_TAG + json.dumps({"delay_ms": float(sys.argv[4])}))
            sys.exit(0)
        if mode == "hevc":
            sys.exit(helper_hevc(*sys.argv[3:5], auto="auto" in sys.argv[5:]))
        if mode == "convertvideo":
            sys.exit(helper_convertvideo(sys.argv[3]))
        if mode == "stripcover":
            sys.exit(helper_stripcover(sys.argv[3]))
        sys.exit(f"unknown helper {mode}")
    ap = argparse.ArgumentParser(description=f"{APP_NAME} GUI {GUI_VERSION}, localhost only")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--working", default=None, help="Working folder (default: the one chosen on the setup page)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--static", default=None, help="the page files folder (default: static)")
    a = ap.parse_args()
    if a.static:
        globals()["STATIC"] = Path(a.static) if Path(a.static).is_absolute() else HERE / a.static
    if not TOOL.is_file():
        sys.exit(f"yarg_sync.py not found next to this file ({TOOL})")
    Handler.updater = gui2_update.Updater(GUI_VERSION, a.port, hold_jobs)

    def release():
        LYRICS.stop()
        gpu_worker_quit()
    Handler.sepset = gui2_separation.Separation(release)
    working = a.working or cfg.get("working")
    if working:
        start_app(working)
    if os.name == "nt":
        ThreadingHTTPServer.allow_reuse_address = False      # Windows would let two servers share one port
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    except OSError:
        sys.exit(f"Port {a.port} is in use, probably by {APP_NAME} itself. Close the other window, or add --port 8767.")
    Handler.updater.start()
    Handler.sepset.start()
    url = f"http://127.0.0.1:{a.port}/"
    print(f"{BUILD}: {url}  " + (f"(Working folder: {working})" if Handler.app
                                 else "(first start: choose your folder on the page that opens)"))
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
