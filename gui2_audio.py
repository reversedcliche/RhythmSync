"""RhythmSync GUI 2.2.1 - which audio a song is synced against, and whether
its video still has an audio track.

1. Sync reference. yarg_sync.py measures against vocals.* (or song.* when
   vocals is blank/missing) and stops with "Could not find vocals.* or
   song.*" otherwise. When that would happen, the GUI picks the best stem
   that is there and passes it with --song:
       song.*, vocals.*, guitar.*, rhythm.*, bass.*, keys.*, drums.*,
       drums_1..3.*, any other stem, original.*
   (first one that is not blank). Normal songs get no --song at all, so
   they behave exactly as before.

2. Stripped or not. A song counts as stripped when its video.mp4 has no
   audio stream (ffprobe), not just because audio_stripped.txt is there.
   A marker next to a video that has audio is "stale" (e.g. the video was
   re-downloaded). Probes are cached by path + size + mtime.
"""
import subprocess
from pathlib import Path

AUDIO_EXTS = {".ogg", ".opus", ".mp3", ".wav", ".flac", ".m4a", ".aac", ".wma"}
SKIP = ("crowd", "preview", "video")
FALLBACK_ORDER = ["song", "vocals", "guitar", "rhythm", "bass", "keys", "drums", "drums_1", "drums_2", "drums_3"]
MARKER = "audio_stripped.txt"

_loud_cache = {}
_ref_cache = {}
_probe_cache = {}


def _audio_files(folder):
    out = []
    for p in sorted(Path(folder).iterdir()):
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".") \
                and not any(s in p.stem.lower() for s in SKIP):
            out.append(p)
    return out


def _key(p):
    s = p.stat()
    return (str(p), s.st_size, int(s.st_mtime))


def _not_blank(p):
    k = _key(p)
    if k not in _loud_cache:
        import yarg_sync as y
        try:
            _loud_cache[k] = y.loudest_window_db(p) > y.BLANK_DB
        except (SystemExit, Exception):
            _loud_cache[k] = False
    return _loud_cache[k]


def _tool_finds_audio(files):
    """Mirrors yarg_sync.find_audio: True when the tool can pick its own
    reference (so the GUI must not override it)."""
    vocals = [p for p in files if p.stem.lower() == "vocals"]
    song = [p for p in files if p.stem.lower() == "song"]
    if song:
        return True            # several song.* also stays the tool's call (it asks for --song)
    if len(vocals) > 1:
        return True
    if vocals:
        return _not_blank(vocals[0])
    return False


def fallback_ref(folder):
    """The stem to pass with --song, or None when the tool finds its own."""
    folder = Path(folder)
    try:
        files = _audio_files(folder)
    except OSError:
        return None
    k = tuple(_key(p) for p in files)
    if (str(folder), k) in _ref_cache:
        return _ref_cache[(str(folder), k)]
    ref = None
    if files and not _tool_finds_audio(files):
        by_stem = {}
        for p in files:
            by_stem.setdefault(p.stem.lower(), []).append(p)
        order = [s for s in FALLBACK_ORDER if s in by_stem]
        order += [s for s in sorted(by_stem) if s not in FALLBACK_ORDER and s != "original"]
        order += ["original"] if "original" in by_stem else []
        for s in order:
            p = by_stem[s][0]
            if _not_blank(p):
                ref = p
                break
    _ref_cache[(str(folder), k)] = ref
    return ref


def song_args(folder):
    ref = fallback_ref(folder)
    return ["--song", str(ref)] if ref else []


def has_audio(video):
    """True / False from ffprobe, None when it cannot tell."""
    video = Path(video)
    try:
        k = _key(video)
    except OSError:
        return None
    if k in _probe_cache:
        return _probe_cache[k]
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                            "-of", "csv=p=0", str(video)], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        r = bool(p.stdout.strip()) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        r = None
    if r is not None:
        _probe_cache[k] = r
    return r


def strip_state(folder):
    """{'stripped', 'stale_marker', 'marker'}. stripped = the video has no
    audio track (falls back to the marker when ffprobe cannot tell)."""
    folder = Path(folder)
    marker = (folder / MARKER).is_file()
    video = folder / "video.mp4"
    if not video.is_file():
        return {"stripped": marker, "stale_marker": False, "marker": marker}
    ha = has_audio(video)
    if ha is None:
        return {"stripped": marker, "stale_marker": False, "marker": marker}
    return {"stripped": not ha, "stale_marker": bool(marker and ha), "marker": marker}


def strip_video_audio(folder):
    """The same stream copy yarg_sync strip-audio does (picture copied, no
    re-encode), without its measurement. Writes the marker."""
    folder = Path(folder)
    video = folder / "video.mp4"
    tmp = folder / "video.stripped.tmp.mp4"
    orig = video.stat().st_size
    p = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-map", "0:V:0", "-c:v", "copy", "-an",
                        str(tmp)], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if p.returncode != 0 or not tmp.is_file():
        try:
            tmp.unlink()
        except OSError:
            pass
        raise RuntimeError("ffmpeg could not strip the audio: " + (p.stderr or "")[-200:])
    new = tmp.stat().st_size
    video.unlink()
    tmp.replace(video)
    (folder / MARKER).write_text(
        f"Audio removed by RhythmSync (Finish).\nOriginal video size: {orig} bytes; stripped size: {new} bytes; "
        f"saved: {orig - new} bytes.\nThe video is visual only. To restore the audio, re-download the video "
        "(the URL is in video_source.txt) and re-measure.\n", encoding="utf-8")
    return orig - new


def usable_audio(folder):
    """True when the tool can measure/preview this song: it finds song.*/vocals.*
    itself, or the GUI has a fallback stem for --song."""
    try:
        files = _audio_files(folder)
    except OSError:
        return False
    return bool(files) and (_tool_finds_audio(files) or fallback_ref(folder) is not None)
