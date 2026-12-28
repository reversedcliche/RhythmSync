#!/usr/bin/env python3
"""
yarg_sync.py -- sync a music video to a YARG song folder.

Commands (run from a song folder, or pass --folder / a library root):
    measure   Print the offset between song/vocals audio and video.mp4
    apply     Measure, then write video_start_time in song.ini
    audit     Walk a library, re-measure every folder, flag what needs work
    fix       Retime a speed-mismatched video so one delay works throughout (swaps in as video.mp4 by default, original as video.originaltiming*.mp4, new offset written to song.ini; --no-swap previews only)
    cleanup   Delete backup videos/ini files and audacity_preview/ after testing
    audacity  Open song/vocals + video audio in Audacity, delayed clip moved (not padded), top track left / bottom track right
    video-search    Search YouTube (yt-dlp), rank candidates, optionally download one
    bulk-video-search  Walk a library, search for folders with no video, download with per-folder approval
    albumart  Build a still background.jpg from the album cover (blurred cover + centred sharp cover, iTunes Search API), or turn an animated-art file or link of your own into a looping video.mp4 (--art-file / --art-url)
    bulk-albumart  Walk a library, apply album art for folders with no video or background, with per-folder approval
    trim      Cut extra intro/outro video, keeping at most 10 s before/after the song audio, then re-measure (swaps in as video.mp4 by default, original as video.orig*.mp4, new offset written to song.ini; --no-swap previews only)
    restore   Undo the last swap: latest video.orig*.mp4 or video.originaltiming*.mp4 back as video.mp4, song.ini.bak back as song.ini
    audit-review  Walk flagged folders and ask per folder: fix / apply / skip / mark reviewed (terminal only)

Measure cache: measure/apply/audacity/fix share a per-folder .yarg_sync.json,
validated by SHA-256 hashes of the song/vocals file and video.mp4, so a
later command reuses the offset instead of re-measuring. --remeasure forces
a fresh measurement; --no-cache skips the cache entirely. audit re-measures
by default, with --use-cache for a fast pass.

Delay convention (milliseconds, 2 decimal places, as written to song.ini):
    video_start_time = xxxx.xx
    positive -> the AUDIO must be delayed by that much
    negative -> the VIDEO must be delayed by that much

    Example: video_start_time = -5801.35 means delay the video by 5801.35 ms.

Ini handling, the important part:
    - Only the video_start_time line is ever changed. Comments, order and
      every other line in song.ini are preserved (the file is edited in
      place, line by line, not rewritten through a config parser).
    - A line with no value (``video_start_time =`` or ``video_start_time = ``)
      counts as BLANK, not as set. apply/audit --write-ini rewrite blank
      delays without needing --force.
    - A line with a numeric value counts as SET. It is NOT overwritten
      unless you pass --force (apply) or you explicitly run fix --write-ini.
    - A backup song.ini.bak is made before any actual change, never on a
      dry run, and never if nothing changes. It always holds the state
      just before the latest change (restore undoes one step); the very
      first version is also kept once as song.ini.original.

Audio file choice (in a song folder):
    - vocals.* if it has real audio, otherwise song.*. Only audio extensions
      are considered, so song.ini is never mistaken for an audio file.
    - "Blank" vocals is judged by the LOUDEST 1-second window, not overall
      RMS, so a quiet intro does not count as blank. Quieter than -60 dBFS
      in every 1-second window = blank.

Requires: ffmpeg on PATH, plus: pip install numpy scipy
For search/download also: yt-dlp on PATH (winget install yt-dlp, or pip install yt-dlp)
"""
import argparse
import copy
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy.signal import butter, correlate, find_peaks, sosfiltfilt

import yarg_config as cfg

SR = 16000
WINDOW_S = 20
DRIFT_THRESHOLD_S = 0.05   # offset change across 80% of the song = speed mismatch
FIX_DRIFT_THRESHOLD_S = 0.10  # below this, a middle offset is usually fine; fix still works with --force
ENV_SR = 200
N_POINTS = 7
INLIER_TOL_S = 0.15
MAX_SPEED_DIFF = 0.10
# Tempo estimation (1.16.4): a second, independent speed check. The
# 7-point offset fit only flags a speed mismatch when >=3 points agree
# on one line; a tempo difference smears the 20 s correlation windows,
# so on a repetitive song the points scatter and the check is skipped
# (Romantics - What I Like About You, Nov 2026: 1/7 agree, +20.7 s
# false offset, video actually ~3.4% faster). Estimating each side's
# tempo directly and comparing does not depend on the offset fit, so
# it catches the case the fit misses, and the tempo ratio gives the
# retime factor for fix directly. Calibrated Nov 2026: the estimator
# is accurate to ~0.3%, so the flag threshold is 1.0% (a 0.5% threshold
# false-positived on the repair-const fixture, a real 0.36% difference
# read as 0.69%). The flag is only needed for large differences anyway
# — small ones do not smear the windows enough to break the fit.
TEMPO_MIN_BPM = 50.0
TEMPO_MAX_BPM = 240.0
TEMPO_RATIO_TOL = 0.01       # flag when tempos differ by more than 1%
# 1.23.1: a flat cluster of >=3 measure points overrules a tempo-only slope
# when it spans this fraction of the song and the tempo slope would have
# moved the lag by more than FACTOR x INLIER_TOL_S across that span.
CLUSTER_OVER_TEMPO_MIN_SPAN_FRAC = 0.30
CLUSTER_OVER_TEMPO_FACTOR = 3.0
LINE_MIN_INLIERS = 4         # 1.24.3: robust line fit needs this many points on one line
LINE_MIN_SPAN_FRAC = 0.40    # ... spread over this fraction of the song
TEMPO_RATIO_MAX = 0.10       # beyond +/-10% it is not a simple speed difference
TEMPO_MIN_STRENGTH = 2.0     # min autocorrelation z-score to trust a tempo
VOCAL_BAND = (300, 3400)
AUDIO_EXTS = {".ogg", ".opus", ".mp3", ".wav", ".flac", ".m4a", ".aac", ".wma"}
BLANK_DB = -60
MIN_CONFIDENCE = 8
MIN_CONFIDENCE_VOCALS = 5

__version__ = "1.27.20"
INI_KEY = "video_start_time"
CACHE_NAME = ".yarg_sync.json"
REVIEWED_MARKER = "reviewed.txt"
AUDIO_STRIPPED_MARKER = "audio_stripped.txt"
# A folder with reviewed.txt is hand-checked: audit still measures it
# (unless --use-cache), but reports it as "reviewed" instead of its
# usual flagged status, so re-audits shrink to folders not yet dealt
# with. The file may contain a free-form note (why it was reviewed).
# different_version.txt is kept as a separate, more specific marker.


def die(msg):
    sys.exit(msg)


def check_ffmpeg():
    if not shutil.which("ffmpeg"):
        die("ffmpeg was not found on your PATH. Install it first (https://ffmpeg.org/download.html).")


def decode(path, sr=SR):
    cmd = ["ffmpeg", "-v", "error", "-i", str(path),
           "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0 or not p.stdout:
        die(f"ffmpeg could not read audio from {path}:\n{p.stderr.decode(errors='replace')}")
    x = np.frombuffer(p.stdout, dtype=np.float32).astype(np.float64)
    if len(x) == 0:
        return x
    x -= x.mean()
    s = x.std()
    if s > 0:
        x /= s
    return x


# 1.23.3: onset refinement of a coherent offset (see measure()).
ONSET_SR = 8000           # Hz for the onset envelopes
ONSET_HOP = 80            # 10 ms frames
ONSET_NFFT = 512
ONSET_WIN_S = 15.0        # window length
ONSET_STEP_S = 10.0       # window step
ONSET_SEARCH_S = 0.35     # the refinement may move the offset at most this far
ONSET_CTX_S = 3.0         # z of the local peak is judged against +/- this much lag
ONSET_MIN_Z = 4.0         # a window counts only when its peak stands out this much
ONSET_MIN_WINDOWS = 5     # ... and at least this many windows count
ONSET_AGREE_S = 0.03      # windows within this of the median agree
ONSET_AGREE_FRAC = 0.6    # ... and at least this fraction must agree
ONSET_SKIP_STEMS = ("crowd", "preview")
ONSET_MIN_SHIFT_S = 0.05  # only a refinement beyond the audit's 50 ms tolerance is applied


def _onset_env(x):
    """Log-band spectral flux (positive differences, 1 s mean removed),
    100 frames/s at ONSET_SR. Onsets, not loudness: sharp peaks that do
    not smear on sustained notes."""
    n_frames = 1 + max(0, (len(x) - ONSET_NFFT) // ONSET_HOP)
    if n_frames < 2:
        return np.zeros(0)
    idx = np.arange(ONSET_NFFT)[None, :] + ONSET_HOP * np.arange(n_frames)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * np.hanning(ONSET_NFFT), axis=1))
    freqs = np.fft.rfftfreq(ONSET_NFFT, 1.0 / ONSET_SR)
    edges = np.geomspace(60, 3800, 41)
    bands = np.stack([spec[:, (freqs >= lo) & (freqs < hi)].sum(1)
                      for lo, hi in zip(edges[:-1], edges[1:])], 1)
    lb = np.log1p(100.0 * bands / (bands.max() + 1e-12))
    f = np.maximum(np.diff(lb, axis=0, prepend=lb[:1]), 0).sum(1)
    k = int(ONSET_SR / ONSET_HOP)
    return np.maximum(f - np.convolve(f, np.ones(k) / k, mode="same"), 0)


def _onset_stems(song_path):
    """Every real audio stem in the song's folder (crowd/preview and
    video_* files excluded), for the summed onset reference."""
    folder = Path(song_path).parent
    out = []
    for p in sorted(folder.iterdir()):
        if (p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
                and p.stem.lower() not in ONSET_SKIP_STEMS
                and not p.stem.lower().startswith("video")):
            out.append(p)
    if Path(song_path) not in out and Path(song_path).is_file():
        out.append(Path(song_path))
    return out


def _onset_refine(song_path, video_path, offset_s, slope, song_len):
    """Median onset residual (s) around the measured line, or None.
    Returns (delta_s, n_windows, agree_frac)."""
    parts = []
    for p in _onset_stems(song_path):
        try:
            if stem_is_blank(p):
                continue
            parts.append(decode(p, sr=ONSET_SR))
        except SystemExit:
            continue
    if not parts:
        return None
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    fs = _onset_env(mix)
    fv = _onset_env(decode(video_path, sr=ONSET_SR))
    fps = ONSET_SR / ONSET_HOP
    W = int(ONSET_WIN_S * fps)
    C = int(ONSET_CTX_S * fps)
    S = int(ONSET_SEARCH_S * fps)
    res = []
    t = 0
    while t + W <= len(fs):
        tc = (t + W / 2) / fps
        pred = offset_s + (slope or 0.0) * (tc - song_len / 2)
        c = int(round(pred * fps))
        lo = t + c - C
        hi = t + c + C + W
        s = fs[t:t + W] - fs[t:t + W].mean()
        sn = np.linalg.norm(s)
        if lo >= 0 and hi <= len(fv) and sn > 1e-9:
            seg = fv[lo:hi]
            r = np.correlate(seg, s, mode="valid")
            cs = np.cumsum(np.concatenate([[0.0], seg]))
            cs2 = np.cumsum(np.concatenate([[0.0], seg * seg]))
            m = (cs[W:] - cs[:-W]) / W
            var = (cs2[W:] - cs2[:-W]) - W * m * m
            r = r / (np.sqrt(np.maximum(var, 1e-12)) * sn)
            loc = r[C - S:C + S + 1]
            if len(loc) == 2 * S + 1:
                j = int(np.argmax(loc))
                z = (loc[j] - np.median(r)) / (r.std() + 1e-12)
                if z >= ONSET_MIN_Z and 0 < j < len(loc) - 1:
                    a, b, cc = loc[j - 1], loc[j], loc[j + 1]
                    den = a - 2 * b + cc
                    frac = 0.5 * (a - cc) / den if den != 0 else 0.0
                    res.append((j - S + frac) / fps)
        t += int(ONSET_STEP_S * fps)
    if len(res) < ONSET_MIN_WINDOWS:
        return None
    med = float(np.median(res))
    agree = float(np.mean([abs(x - med) <= ONSET_AGREE_S for x in res]))
    if agree < ONSET_AGREE_FRAC:
        return None
    return med, len(res), agree


ACTIVE_DB = -50       # 1.27.8: a 1-second window louder than this has sound in it
ACTIVE_FRAC = 0.05    # 1.27.8: a stem needs sound in at least this share of its 1-second windows
_BLANK_CACHE = {}


def stem_is_blank(path):
    """1.27.8: True when a stem is blank: its loudest 1-second window is at or below BLANK_DB, OR fewer than
    ACTIVE_FRAC of its 1-second windows are louder than ACTIVE_DB. The second test catches placeholder stems that
    are a short blip and then silence (Gorillaz - The Happy Dictator: loudest window -55 dBFS, no window over
    -50 dBFS), which the loudest-window test alone took as real. Over the 425 vocals stems in the GUI's Working
    folder, real ones have sound in 27 % or more of their windows. Raw levels, as loudest_window_db."""
    p = Path(path)
    try:
        key = (str(p.resolve()), p.stat().st_size, p.stat().st_mtime)
    except OSError:
        return True
    if key in _BLANK_CACHE:
        return _BLANK_CACHE[key]
    cmd = ["ffmpeg", "-v", "error", "-i", str(p),
           "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    x = np.frombuffer(r.stdout, dtype=np.float32).astype(np.float64) if r.returncode == 0 else np.zeros(0)
    win = 8000
    if len(x) == 0:
        blank = True
    else:
        n = max(1, len(x) // win)
        segs = [x[i * win:(i + 1) * win] for i in range(n)] if len(x) >= win else [x]
        rms = np.array([np.sqrt(np.mean(s ** 2)) for s in segs])
        db = 20 * np.log10(np.maximum(rms, 1e-12))
        blank = bool(db.max() <= BLANK_DB or np.mean(db > ACTIVE_DB) < ACTIVE_FRAC)
    _BLANK_CACHE[key] = blank
    return blank


def loudest_window_db(path):
    """Max 1-second-window RMS in dBFS, on RAW samples (no normalisation).

    decode() normalises by std, which would make even a very quiet file
    look loud. For blank detection we must use the raw levels, so this
    decodes separately without mean/std scaling. -inf if empty/silent.
    """
    cmd = ["ffmpeg", "-v", "error", "-i", str(path),
           "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0 or not p.stdout:
        return float("-inf")
    x = np.frombuffer(p.stdout, dtype=np.float32).astype(np.float64)
    if len(x) == 0:
        return float("-inf")
    win = 8000
    best = 0.0
    for i in range(0, max(1, len(x) - win + 1), win):
        seg = x[i:i + win]
        if len(seg):
            best = max(best, float(np.sqrt(np.mean(seg ** 2))))
    if best <= 0:
        return float("-inf")
    return 20 * np.log10(best)


def bandpass(x):
    sos = butter(4, VOCAL_BAND, btype="bandpass", fs=SR, output="sos")
    y = sosfiltfilt(sos, x)
    s = y.std()
    if s > 0:
        y /= s
    return y


def best_lag(a, b, lag_lo=None, lag_hi=None):
    """Cross-correlate. Returns (lag_samples, z, z_local) where
    a[n+lag] ~ b[n], or None when the requested lag window holds no
    sample at all. z is scored against the whole correlation curve.
    z_local is the peak's prominence inside the searched window
    only — for an unrestricted search the window is the whole curve
    and the two agree. With lag_lo/lag_hi (in samples) the peak is
    searched only inside that window, but z is still scored against
    the whole curve, so a constrained peak is comparable with an
    unconstrained one. z_local is what the tracking search judges
    by: on a repetitive song a far-away chorus repeat can outscore
    the true match globally, so the true peak's z is suppressed even
    though it stands out clearly in its own neighbourhood."""
    corr = correlate(a, b, mode="full", method="fft")
    lo_idx = 0
    hi_idx = len(corr) - 1
    if lag_lo is not None:
        lo_idx = max(lo_idx, int(np.floor(lag_lo)) + (len(b) - 1))
    if lag_hi is not None:
        hi_idx = min(hi_idx, int(np.ceil(lag_hi)) + (len(b) - 1))
    if lo_idx > hi_idx:
        return None
    window = corr[lo_idx:hi_idx + 1]
    idx = lo_idx + int(np.argmax(window))
    z = float((corr[idx] - corr.mean()) / (corr.std() + 1e-12))
    z_local = float((corr[idx] - window.mean()) / (window.std() + 1e-12))
    delta = 0.0
    if lo_idx < idx < hi_idx and 0 < idx < len(corr) - 1:
        y0, y1, y2 = corr[idx - 1], corr[idx], corr[idx + 1]
        denom = y0 - 2 * y1 + y2
        if denom != 0:
            delta = 0.5 * (y0 - y2) / denom
    lag = idx - (len(b) - 1) + delta
    return lag, z, z_local


def loudest_center(song, frac, win_s=WINDOW_S, region=0.06):
    n = len(song)
    half = int(win_s * SR / 2)
    lo = max(int((frac - region) * n), half)
    hi = min(int((frac + region) * n), n - half)
    if hi <= lo:
        return n * frac / SR
    cs = np.concatenate(([0.0], np.cumsum(song ** 2)))
    centers = np.arange(lo, hi + 1)
    energy = cs[centers + half] - cs[centers - half]
    return centers[int(np.argmax(energy))] / SR


def envelope(x):
    block = SR // ENV_SR
    n = len(x) // block
    env = np.abs(x[: n * block]).reshape(n, block).mean(axis=1)
    env = np.sqrt(env)
    k = ENV_SR * 2
    env = env - np.convolve(env, np.ones(k) / k, mode="same")
    s = env.std()
    if s > 0:
        env /= s
    return env


def offset_at(video, song, center_s, sr, win_s=WINDOW_S, min_s=5,
              lag_lo=None, lag_hi=None):
    """Best offset (seconds) of the song chunk around center_s in the
    video, with a correlation score and the energy-weighted centre
    time, plus the peak's local prominence (see best_lag). With
    lag_lo/lag_hi (seconds of offset) the peak is searched only
    near those lags — the tracking search — instead of over the
    whole video."""
    half = int(win_s * sr / 2)
    c = int(center_s * sr)
    s0 = max(c - half, 0)
    s1 = min(c + half, len(song))
    chunk = song[s0:s1]
    if len(chunk) < min_s * sr or len(chunk) > len(video):
        return None
    if lag_lo is None and lag_hi is None:
        r = best_lag(video, chunk)
    else:
        r = best_lag(video, chunk,
                     None if lag_lo is None else s0 + lag_lo * sr,
                     None if lag_hi is None else s0 + lag_hi * sr)
    if r is None:
        return None
    lag, z, z_local = r
    w = chunk ** 2
    t_eff = (s0 + float(np.sum(np.arange(len(chunk)) * w) / (np.sum(w) + 1e-12))) / sr
    return (lag - s0) / sr, z, t_eff, z_local


def mmss(seconds):
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


# ---------------- song folder / ini ----------------

def find_audio(folder):
    """Return (path, vocals_mode, note). Prefers real vocals, else song."""
    folder = Path(folder)

    def group(name):
        return sorted(p for p in folder.glob(f"{name}.*")
                      if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
    vocals, song = group("vocals"), group("song")
    for name, files in (("vocals", vocals), ("song", song)):
        if len(files) > 1:
            names = ", ".join(p.name for p in files)
            die(f"Found more than one {name}.* audio file ({names}). "
                "Pass the one you want explicitly with --song.")
    if vocals:
        level = loudest_window_db(vocals[0])
        if not stem_is_blank(vocals[0]):
            return vocals[0], True, f"vocals, loudest window {level:.0f} dBFS"
        if song:
            shown = ("silent" if level == float("-inf") else f"{level:.0f} dBFS" if level <= BLANK_DB
                     else f"loudest window {level:.0f} dBFS but silent through the song")
            return song[0], False, f"{vocals[0].name} is blank ({shown}); using {song[0].name}"
        die(f"{vocals[0].name} is blank and there is no song.* audio file to use instead.")
    if song:
        return song[0], False, ""
    die('Could not find a "vocals.*" or "song.*" audio file in this folder. '
        "Pass one explicitly with --song.")


def find_drums(folder):
    """Return the drums stem path, or None. Prefers drums.*, else
    drums_1.* — the base drum when the drums are split by type. A
    blank drums stem (loudest window below BLANK_DB) counts as
    absent, just like a blank vocals stem does in find_audio."""
    folder = Path(folder)

    def group(name):
        return sorted(p for p in folder.glob(f"{name}.*")
                      if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
    for name in ("drums", "drums_1"):
        files = group(name)
        if len(files) > 1:
            names = ", ".join(p.name for p in files)
            die(f"Found more than one {name}.* audio file ({names}). "
                "Pass the one you want explicitly with --song.")
        if files:
            if not stem_is_blank(files[0]):
                return files[0]
            return None
    return None


def find_stems(folder):
    """Return the usable reference stems for a folder: the vocals
    stem (if real, not blank) plus the drums stem (if present).
    Empty when there are no stems (a full-mix song.* folder). Used
    by the repair dense measurement so it can measure against
    several stems at once; the standard 7-point measure still uses
    the single reference from find_audio."""
    folder = Path(folder)
    stems = []

    def group(name):
        return sorted(p for p in folder.glob(f"{name}.*")
                      if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
    vocals = group("vocals")
    if len(vocals) > 1:
        names = ", ".join(p.name for p in vocals)
        die(f"Found more than one vocals.* audio file ({names}). "
            "Pass the one you want explicitly with --song.")
    if vocals and not stem_is_blank(vocals[0]):
        stems.append(vocals[0])
    drums = find_drums(folder)
    if drums is not None:
        stems.append(drums)
    return stems


def preview_audio_inputs(folder, args, song):
    """Audio file(s) to lay over a preview clip. Returns a list of
    Paths (one = the usual single track; several = mix them with
    ffmpeg amix). --song wins outright (the file named, mixed or
    not). Otherwise, without --full-mix, the single measure
    reference (song) is used, as before. With --full-mix, every
    non-blank audio file in the folder is mixed — vocals, drums,
    guitar, rhythm, bass/keys, and song.* — skipping
    video_audio.* (the video's own track) and applying the drums
    rule (drums.* if present, else drums_1/2/3, never both).
    song.* is NOT the full mix: it is the leftover audio that
    does not fit an instrument stem, so it is mixed in with the
    stems like any other stem, not used instead of them. Blank
    stems are skipped, so a silent vocals track does not mute
    the mix. Dies when --full-mix finds nothing to mix."""
    folder = Path(folder)
    if getattr(args, "song", None):
        return [Path(args.song)]
    if not getattr(args, "full_mix", False):
        return [song]
    has_drums = any(p.is_file() and p.suffix.lower() in AUDIO_EXTS
                    for p in folder.glob("drums.*"))
    stems = []
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS:
            continue
        name = p.stem.lower()
        if name == "video_audio":
            continue
        if name in ("drums_1", "drums_2", "drums_3") and has_drums:
            continue
        if stem_is_blank(p):
            continue
        stems.append(p)
    if not stems:
        die("preview --full-mix found no audio to mix in this "
            "folder (no non-blank stem files).")
    return stems


def _estimate_tempo(x):
    """Estimate the tempo (BPM) of an audio array via envelope
    autocorrelation. Returns (bpm, strength) where strength is the
    z-score of the autocorrelation peak, or (None, 0.0) when no clear
    beat is found. The peak can land on the 2-beat period (half the
    true BPM) when the downbeat dominates, so callers must try octave
    candidates — see _tempo_ratio. The lag is parabolically
    interpolated (as in best_lag) because integer envelope samples
    alone cannot resolve a ~1% tempo difference at 160 BPM.
    A peak at the very edge of the searched lag range (the shortest
    or longest lag) is NOT a tempo: it means the strongest
    periodicity is at or beyond the range boundary, usually a fast
    subdivision the estimator locked onto (e.g. Weezer - Dope Nose
    read 240.0 BPM, exactly the cap, from a peak at the shortest
    lag). Edge peaks are rejected as unreliable."""
    env = envelope(x)
    lo = int(ENV_SR * 60.0 / TEMPO_MAX_BPM)   # shortest period (fastest tempo)
    hi = int(ENV_SR * 60.0 / TEMPO_MIN_BPM)   # longest period (slowest tempo)
    if len(env) <= hi + 10:
        return None, 0.0
    ac = correlate(env, env, mode="full", method="fft")
    mid = len(ac) // 2
    seg = ac[mid + lo: mid + hi + 1]
    if len(seg) == 0:
        return None, 0.0
    idx = int(np.argmax(seg))
    if idx == 0 or idx == len(seg) - 1:
        # Peak at the range edge: not a measurable tempo, just the
        # boundary the search stopped at. Treat as unreliable.
        return None, 0.0
    peak = float(seg[idx])
    z = float((peak - seg.mean()) / (seg.std() + 1e-12))
    lag = float(lo + idx)
    if 0 < idx < len(seg) - 1:
        y0, y1, y2 = seg[idx - 1], seg[idx], seg[idx + 1]
        denom = y0 - 2 * y1 + y2
        if denom != 0:
            lag += 0.5 * (y0 - y2) / denom
    if lag <= 0:
        return None, 0.0
    return 60.0 * ENV_SR / lag, z


def _tempo_ratio(song_x, video_x):
    """Compare the tempos of two audio arrays. Returns
    (ratio, song_bpm, video_bpm) where ratio = video_tempo / song_tempo,
    or (None, song_bpm, video_bpm) when either tempo cannot be estimated
    or the best octave pairing is outside the plausible +/-10% band.
    Octave candidates (bpm, bpm/2, bpm*2) are tried for each side and the
    pairing whose ratio is closest to 1.0 wins — the autocorrelation peak
    can sit on the 2-beat period, so the raw peak BPMs alone would read
    a 2x error as a huge speed difference."""
    sbpm, sstr = _estimate_tempo(song_x)
    vbpm, vstr = _estimate_tempo(video_x)
    if sbpm is None or vbpm is None:
        return None, sbpm, vbpm
    if sstr < TEMPO_MIN_STRENGTH or vstr < TEMPO_MIN_STRENGTH:
        return None, sbpm, vbpm
    best = None
    for s in (sbpm, sbpm / 2.0, sbpm * 2.0):
        for v in (vbpm, vbpm / 2.0, vbpm * 2.0):
            if s <= 0 or v <= 0:
                continue
            r = v / s
            if abs(r - 1.0) > TEMPO_RATIO_MAX:
                continue
            if best is None or abs(r - 1.0) < abs(best[0] - 1.0):
                best = (r, s, v)
    if best is None:
        return None, sbpm, vbpm
    return best[0], best[1], best[2]


def _drums_audio_for_tempo(song_path):
    """Return the decoded drums stem for the song's folder, or None.
    Best-effort fallback for the tempo check: when the song
    reference's tempo is unusable, the drums often give a cleaner
    tempo (they are rhythmic through the whole song, where vocals
    can be sparse, ad-libbed, or delivered differently live). Never
    dies — no drums, several, blank, or undecodable just means no
    fallback."""
    try:
        folder = Path(song_path).parent
        for name in ("drums", "drums_1"):
            files = sorted(p for p in folder.glob(f"{name}.*")
                           if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
            if len(files) == 1:
                if not stem_is_blank(files[0]):
                    return decode(files[0])
                return None
            if len(files) > 1:
                return None
    except Exception:
        return None
    return None


def measure(song_path, video_path):
    """Measure offset. Returns a dict with offset_ms, confidence, speed info."""
    check_ffmpeg()
    vocals_mode = Path(song_path).stem.lower() == "vocals"
    song = decode(song_path)
    video = decode(video_path)
    song_raw, video_raw = song, video  # saved before the vocals bandpass: the drift search (1.21.0) needs the raw audio
    song_len = len(song) / SR
    video_len = len(video) / SR
    # Tempo check on the RAW audio (before the vocals bandpass, which
    # removes the low end where the beat lives). Independent of the
    # offset fit below — see _tempo_ratio. The song reference
    # (vocals) is tried first; when its tempo is unusable (edge
    # peak, or too weak to trust) the ratio comes back None, and
    # the drums stem is tried instead — drums are rhythmic through
    # the whole song and often give a cleaner tempo than vocals
    # (live recordings, sparse vocals). The source is recorded so
    # the printed tempo line can say where it came from.
    tempo_ratio, tempo_song_bpm, tempo_video_bpm = _tempo_ratio(song, video)
    tempo_song_source = "vocals" if vocals_mode else "song"
    if tempo_ratio is None:
        drums_x = _drums_audio_for_tempo(song_path)
        if drums_x is not None:
            dratio, dbpm, dvbpm = _tempo_ratio(drums_x, video)
            if dratio is not None:
                tempo_ratio, tempo_song_bpm, tempo_video_bpm = dratio, dbpm, dvbpm
                tempo_song_source = "drums"
    if vocals_mode:
        song = bandpass(song)
        video = bandpass(video)
    lag, z_global, _z_local = best_lag(video, song)
    offset = lag / SR
    z_used = z_global

    fracs = np.linspace(0.10, 0.90, N_POINTS)
    centers = [loudest_center(song, f) for f in fracs] if vocals_mode else [song_len * f for f in fracs]
    song_env, video_env = envelope(song), envelope(video)
    pts = [r for r in (offset_at(video_env, song_env, c, ENV_SR) for c in centers) if r]

    speed_mismatch = False
    slope = icpt = pct = direction = None
    n_agree = 0
    point_offsets = []
    drift_search_used = False
    drift_support = 0
    drift_mean_z = None
    tempo_overruled = False
    if len(pts) >= 3:
        e = np.array([p[0] for p in pts])
        z = np.array([p[1] for p in pts])
        t = np.array([p[2] for p in pts])
        point_offsets = [(float(tt), float(ee)) for tt, ee in zip(t, e)]
        slopes = [(e[j] - e[i]) / (t[j] - t[i])
                  for i in range(len(t)) for j in range(i + 1, len(t))
                  if abs(t[j] - t[i]) > 0.05 * song_len]
        if slopes:
            slope = float(np.clip(np.median(slopes), -MAX_SPEED_DIFF, MAX_SPEED_DIFF))
            icpt = float(np.median(e - slope * t))
            inl = np.abs(e - (icpt + slope * t)) < INLIER_TOL_S
            n_agree = int(inl.sum())
            if n_agree >= 3:
                slope, icpt = [float(v) for v in np.polyfit(t[inl], e[inl], 1)]
                drift = abs(slope * song_len * 0.80)
                if drift > DRIFT_THRESHOLD_S:
                    speed_mismatch = True
                    offset = icpt + slope * (song_len / 2)
                    z_used = float(np.median(z[inl]))
                    pct = abs(slope) * 100
                    direction = "slower" if slope > 0 else "faster"
                elif abs(offset - float(np.median(e[inl]))) > INLIER_TOL_S:
                    # 1.24.3: the points agree on one flat level, but the
                    # whole-file best lag sits somewhere else (a repeated
                    # section matched across the song). The agreeing
                    # points win. KennyHoopla - estella//: six of seven
                    # windows at +2.035 s, global lag -56.147 s, and the
                    # tool reported -56,147 ms at confidence 54.
                    offset = float(np.median(e[inl]))
                    z_used = float(np.median(z[inl]))
        tempo_differs = (tempo_ratio is not None
                         and abs(tempo_ratio - 1.0) > TEMPO_RATIO_TOL)
        if n_agree < 3 and len(pts) >= LINE_MIN_INLIERS:
            # 1.24.3: robust line fit. The median pairwise slope above
            # is wrecked when two or three of the seven points are
            # repeats far away, and the cluster fallback below only
            # finds a FLAT level (three points within 150 ms) and never
            # flags a speed difference. A small steady speed difference
            # (0.2-0.3%) then went unflagged and the offset was taken
            # from one part of the song: The Fratellis (0.31%) and
            # Olivia Newton-John (0.17%) on DLC 2021 ended 0.3-0.6 s
            # off. So try every pair of points far enough apart as a
            # line and keep the one most points sit on; at least
            # LINE_MIN_INLIERS points spread over LINE_MIN_SPAN_FRAC of
            # the song must agree. A flat line gives the same result as
            # the cluster below, so only real drifts change anything.
            bestl = None
            for i in range(len(t)):
                for j in range(i + 1, len(t)):
                    if abs(t[j] - t[i]) < LINE_MIN_SPAN_FRAC * song_len:
                        continue
                    sl = (e[j] - e[i]) / (t[j] - t[i])
                    if abs(sl) > MAX_SPEED_DIFF:
                        continue
                    inl_l = np.abs(e - (e[i] + sl * (t - t[i]))) < INLIER_TOL_S
                    n_l = int(inl_l.sum())
                    if n_l < LINE_MIN_INLIERS:
                        continue
                    if float(t[inl_l].max() - t[inl_l].min()) < LINE_MIN_SPAN_FRAC * song_len:
                        continue
                    key = (n_l, float(np.median(z[inl_l])))
                    if bestl is None or key > bestl[0]:
                        bestl = (key, inl_l)
            if bestl is not None:
                inl = bestl[1]
                lslope, licpt = [float(v) for v in np.polyfit(t[inl], e[inl], 1)]
                span = float(t[inl].max() - t[inl].min())
                # Taken only when the line moves by more than the inlier
                # tolerance across its own points; less than that is
                # window noise around a flat level, which the cluster
                # fallback below handles exactly as before.
                if (abs(lslope * song_len * 0.80) > DRIFT_THRESHOLD_S
                        and abs(lslope) * span > INLIER_TOL_S):
                    slope, icpt = lslope, licpt
                    n_agree = int(inl.sum())
                    offset = icpt + slope * (song_len / 2)
                    z_used = float(np.median(z[inl]))
                    speed_mismatch = True
                    pct = abs(slope) * 100
                    direction = "slower" if slope > 0 else "faster"
        if n_agree < 3:
            # Cluster fallback (1.18.2): when the points scatter, the
            # median pairwise slope above is wrecked by the wild
            # points (most pairs are cross-cluster, so the median
            # lands on a huge slope and clips), and the reported
            # offset stays the global whole-file best lag — which a
            # repeated chorus can pull tens of seconds away from the
            # true alignment, as in Lady Gaga - Applause, where the
            # global lag read +51,466 ms while four of the seven
            # windows agreed at -3,390 ms. So when the fit is
            # incoherent, take the largest cluster of point offsets
            # within one inlier tolerance (ties go to the higher
            # median correlation) and fit the slope inside that
            # cluster instead. The global lag is only trusted when
            # no such cluster exists. Skipped when a tempo
            # difference was found: there the tempo ratio supplies
            # the slope (Romantics, live videos), and a cluster
            # must not override it.
            order = np.argsort(e)
            es = e[order]
            best = None
            for i in range(len(es)):
                j = i
                while j < len(es) and es[j] - es[i] <= INLIER_TOL_S:
                    j += 1
                idx = order[i:j]
                key = (len(idx), float(np.median(z[idx])))
                if best is None or key > best[0]:
                    best = (key, idx)
            accept = best is not None and best[0][0] >= 3
            if accept and tempo_differs:
                # 1.23.1: a tempo difference used to skip the cluster
                # entirely, so a false tempo read (Harmony Hall 0.9002x,
                # DragonForce 0.974x: beat-grid confusions) overrode
                # five points that agreed within 1 ms and audit
                # recommended a 10% retime. A real speed difference
                # cannot leave a flat cluster spread over much of the
                # song — the true lag would move by |slope| x span.
                # So the cluster wins only when it is spread widely
                # enough that the tempo slope would have moved the lag
                # well past the inlier tolerance across it. Short or
                # tight clusters (a repeated chorus) still defer to the
                # tempo ratio, as before (Romantics, live videos).
                cidx = best[1]
                cspan = float(t[cidx].max() - t[cidx].min())
                tslope = (1.0 / tempo_ratio) - 1.0
                accept = (cspan >= CLUSTER_OVER_TEMPO_MIN_SPAN_FRAC * song_len
                          and abs(tslope) * cspan > CLUSTER_OVER_TEMPO_FACTOR * INLIER_TOL_S)
                if accept:
                    tempo_overruled = True
            if accept:
                idx = best[1]
                try:
                    cslope, cicpt = [float(v) for v in np.polyfit(t[idx], e[idx], 1)]
                except Exception:
                    cslope, cicpt = 0.0, float(np.median(e[idx]))
                slope, icpt = cslope, cicpt
                n_agree = int(len(idx))
                offset = icpt + slope * (song_len / 2)
                z_used = float(np.median(z[idx]))
                # The cluster is evidence of a flat level, not a
                # tempo drift: a real speed difference spreads the
                # points far wider than one inlier tolerance over
                # the song, so it could never form a cluster like
                # this. The cluster's own small fitted slope (a
                # few hundred ms of drift, e.g. Semisonic's first
                # level drifting -3.34 to -3.44 s) is measurement
                # noise within the window, so speed_mismatch is
                # deliberately NOT set here — setting it would also
                # trip the different-version flag on multi-pad
                # songs, whose duration gap the version check
                # cannot explain. A real tempo difference is
                # caught by the tempo path below instead.
            if n_agree < 3 and not tempo_differs:
                # Drift search (1.21.0): the cluster above only
                # finds a FLAT level. When the points scatter with
                # no cluster at all, the alignment may still be a
                # steady drift the per-window best matches cannot
                # see (repeats win every window). The drift search
                # fits a line through the top raw peaks instead.
                # It only runs when no tempo difference was found
                # (the tempo path already supplies the slope then)
                # and it never overrides a cluster level. A flat
                # line is not a drift, so _drift_search returns
                # None for those and this changes nothing.
                found = _drift_search(song_raw, video_raw, song_len, video_len)
                if found is not None:
                    dslope, dicpt, dsupport, dmean_z = found
                    slope, icpt = dslope, dicpt
                    offset = icpt + slope * (song_len / 2)
                    z_used = dmean_z
                    drift_search_used = True
                    drift_support = dsupport
                    drift_mean_z = dmean_z
                    drift_ms = abs(slope * song_len * 0.80) * 1000
                    # 1.24.4: the drift search accepts peaks within
                    # DRIFT_TOL_S (0.5 s) of its line, so a line that
                    # moves less than that over the WHOLE song is not a
                    # measured drift; it is a flat level. covet -
                    # lovespell: drift search 0.06% (0.15 s), the video
                    # was flat at -1.38 s, and 'fix' retimed it into a
                    # real 0.05% drift the other way.
                    if abs(slope * song_len) < DRIFT_TOL_S:
                        slope, icpt = 0.0, offset
                        drift_ms = 0.0
                    if drift_ms > DRIFT_THRESHOLD_S * 1000:
                        speed_mismatch = True
                        pct = abs(slope) * 100
                        direction = "slower" if slope > 0 else "faster"
    drift_ms = None
    if slope is not None:
        drift_ms = abs(slope * song_len * 0.80) * 1000
    # Tempo comparison (1.16.4): when the offset points scatter, the fit
    # above never runs its speed check (it needs >=3 agreeing points),
    # so a real tempo difference goes unflagged and the global best lag
    # is reported as a confident offset. A tempo difference is a
    # CONSTANT speed factor, so when the fit is incoherent the tempo
    # ratio supplies the slope fix needs directly. When the fit IS
    # coherent (>=3 agreeing points) its slope stands — it comes from
    # the actual alignment — and the tempo is only a cross-check.
    tempo_slope_used = False
    offset_unreliable = False
    if tempo_ratio is not None and abs(tempo_ratio - 1.0) > TEMPO_RATIO_TOL:
        if n_agree < 3:
            tempo_slope = (1.0 / tempo_ratio) - 1.0
            speed_mismatch = True
            slope = float(tempo_slope)
            icpt = None  # no reliable intercept from scattered points
            pct = abs(tempo_slope) * 100
            direction = "faster" if tempo_slope < 0 else "slower"
            drift_ms = abs(tempo_slope * song_len * 0.80) * 1000
            tempo_slope_used = True
            offset_unreliable = True
    elif n_agree < 3 and len(pts) >= 3 and not drift_search_used:
        # No tempo difference found, but the points still scatter: the
        # alignment itself is incoherent, so the offset is not a single
        # trustworthy number (repetitive audio, or a different version).
        offset_unreliable = True
    # 1.23.3: onset refinement. The envelope correlation above is
    # smooth, so on sustained material (legato vocals, pads) its peak
    # can sit tens to hundreds of ms off the true alignment while every
    # window still "agrees": Radiohead - Creep measured +77 ms on the
    # vocals, while the drums (-99 ms), the guitar onsets and the full
    # mix onsets all put it at -100 ms. So once the offset is coherent,
    # it is refined against onsets (spectral flux) of ALL the folder's
    # stems summed, window by window, within +/-0.35 s of the measured
    # line; the median residual is applied only when enough windows
    # are sharp and agree. It can only nudge the offset, never move it
    # to another alignment.
    onset_refine_ms = None
    onset_windows = 0
    onset_agree = None
    onset_applied = False
    if not offset_unreliable:
        try:
            ref = _onset_refine(song_path, video_path, offset,
                                slope if speed_mismatch and slope is not None else 0.0, song_len)
        except Exception:
            ref = None
        if ref is not None:
            delta, onset_windows, onset_agree = ref
            onset_refine_ms = delta * 1000.0
            # Only a clear disagreement is acted on. Within the audit's
            # own 50 ms tolerance the envelope and onset estimates
            # differ by feature, not by error: on 2 libraries, shifts of
            # 15-40 ms were confirmed by the drums stem 7 times and
            # contradicted 4 times, while every shift over 50 ms
            # (Creep 181, Black Sabbath 66, Garbage 57) was confirmed.
            if abs(delta) > ONSET_MIN_SHIFT_S:
                offset += delta
                onset_applied = True
                if icpt is not None:
                    icpt += delta
    result = {
        "song": str(song_path), "video": str(video_path),
        "vocals_mode": vocals_mode, "song_len": song_len, "video_len": video_len,
        "offset_ms": offset * 1000, "confidence": z_used,
        "speed_mismatch": speed_mismatch, "slope": slope, "intercept": icpt,
        "speed_pct": pct, "speed_direction": direction,
        "n_agree": n_agree, "n_points": len(pts), "drift_ms": drift_ms,
        "point_offsets": point_offsets,
        "tempo_song_bpm": tempo_song_bpm, "tempo_video_bpm": tempo_video_bpm,
        "tempo_ratio": tempo_ratio, "tempo_slope_used": tempo_slope_used,
        "tempo_song_source": tempo_song_source,
        "offset_unreliable": offset_unreliable,
        "tempo_overruled": tempo_overruled,
        "drift_search_used": drift_search_used,
        "drift_support": drift_support,
        "drift_mean_z": drift_mean_z,
        "onset_refine_ms": onset_refine_ms,
        "onset_windows": onset_windows,
        "onset_agree": onset_agree,
        "onset_applied": onset_applied,
    }
    result["version_reason"] = version_reason_for(result)
    result["version_mismatch"] = result["version_reason"] is not None
    return result


# ---------------- dense measurement (warp / cut / pad / repair) --------
# The 7-point measure above fits one straight line, which is enough
# for fix (one constant speed factor). A wandering tempo or a
# different arrangement does not follow one line, so these commands
# sample the offset densely instead: overlapping 20 s windows
# stepped every 10 s, each giving an offset and a correlation score.
# Only windows that match well are trusted; the shape of the trusted
# offset curve decides what to do — a smooth curve gets warped, a
# sudden jump gets cut (video has extra material) or padded (video
# is missing material), and a curve with no clear shape is refused.
DENSE_STEP_S = 10.0
TRACK_HALF_S = 2.0       # continuity tracking (1.19.0): when measuring
                         # densely, a window first tries the lag near
                         # the previous window's offset, within this
                         # half-width. The true alignment moves slowly
                         # (a warp of 5% moves 0.5 s per 10 s step),
                         # while a repeated chorus jumps tens of
                         # seconds — so a window that can be matched
                         # near the track is the true match, and a
                         # far-away repeat is not even considered.
                         # Wider than any plausible per-step drift,
                         # far narrower than any repeat distance.
TRACK_MIN_Z_LOCAL = 2.25  # a tracked peak is accepted on its LOCAL
                         # prominence, not its global score: on a
                         # repetitive song a far-away chorus repeat
                         # can outscore the true match globally, so
                         # the true peak's global z is suppressed
                         # even though it stands out in its own
                         # neighbourhood. Calibrated on I Will Wait
                         # (live): true tracked peaks score 2.31–
                         # 3.83 locally, windows with no match near
                         # the track score 1.63–2.12. The margin is
                         # thin by construction — a window whose
                         # true peak scores below this falls back
                         # to the full-range best, and the outlier
                         # guards downstream are the safety net.
DENSE_MIN_TRUSTED = 3
SECOND_OPINION_MARGIN_Z = 1.0  # (1.19.1) a raw-audio best must beat
    # the raw-audio support for the envelope's level by this much (in
    # z) to overturn a kept run's level. The envelope and the raw
    # audio both have chorus repeats that outscore the true match at
    # single windows, so one window never overturns a level on its
    # own; the margin, the majority rule and the cluster rule in
    # _second_opinion_correct are what make an overturn stable
    # across machines — the Bizarre Love Triangle case flipped
    # between a warp and a pad on tiny numerical differences
    # before this existed.
SECOND_OPINION_TOL_S = 1.0  # (1.19.1) the lag tolerance the second
    # opinion works in. A run is one level, and levels are split
    # at STEP_THRESHOLD_S, so peaks within a second of each other
    # belong to the same level even when it drifts a little or the
    # peak scatters. The 0.15 s inlier tolerance is too tight
    # here: a warping run's true peaks spread wider than that and
    # fragment into small clusters, letting a flat repeat win.
SECOND_OPINION_MIN_ALT_SIZE = 4  # (1.19.1) a level the second
    # opinion overturns to must be a raw-audio peak at this many
    # windows in the run's span. A repeat is strong at one or two;
    # the true level is there throughout the span.
SECOND_OPINION_MIN_ALT_Z = 8.0  # (1.19.1) the winning cluster's
    # mean raw z must clear this: the raw audio has to be
    # emphatic about the alternative, not just marginally better.
DRIFT_TOP_N = 6        # (1.21.0) top raw peaks kept per window in the drift search
DRIFT_MIN_Z = 4.0      # (1.21.0) a raw peak must clear this to be a drift candidate
DRIFT_TOL_S = 0.5      # (1.21.0) a peak within this of the fitted line counts as supporting it
DRIFT_MIN_SEP_S = 30.0  # (1.21.0) seed pairs must be this far apart in song time
DRIFT_MIN_SUPPORT = 5  # (1.21.0) need at least this many windows supporting the line
DRIFT_MIN_SUPPORT_FRAC = 0.4  # (1.21.0) ...and at least this fraction of the windows
DRIFT_MIN_MEAN_Z = 5.0  # (1.21.0) supporting peaks' mean z must clear this
DENSE_MIN_RUN = 3        # a run needs this many points to count as a sustained offset level;
                         # two points agreeing is not enough — a 2-point run once invented
                         # a spurious 11.7 s pad from a folder whose dense curve was incoherent
STEP_THRESHOLD_S = 1.0   # a jump between adjacent trusted points bigger than this is a step
WARP_MAX_SLOPE = 0.05    # per-segment speed factor is bounded to about +/-5%
# 1.23.5: repair --live (opt-in) for live performances. A live take
# drifts continuously (the band speeds up and slows down by several
# percent), its audio is a room/phone recording, and the envelope
# measure confirms only a few scattered windows, which the level rules
# then treat as outliers. Live mode replaces the dense measurement with
# an onset (spectral-flux) tracker over all the folder's stems: anchor
# on the window with the clearest match anywhere in a wide lag range,
# then walk outwards in BOTH directions, predicting each window from
# the running offset plus the local slope and searching only
# +/-LIVE_TRACK_HALF_S around the prediction. Windows without a clear
# peak are skipped (the warp interpolates across them). The warp bound
# is widened to LIVE_WARP_MAX_SLOPE. Studio videos never take this path.
LIVE_MODE = {"on": False}
LIVE_WARP_MAX_SLOPE = 0.15
LIVE_TRACK_HALF_S = 0.8      # search half-width around the predicted offset
LIVE_TRACK_CTX_S = 4.0       # peak prominence is judged against +/- this much lag
LIVE_TRACK_MIN_Z = 3.0       # a window's peak must stand out this much to count
LIVE_ANCHOR_RANGE_S = 60.0   # anchor search: +/- this, plus the song/video length gap
LIVE_WIN_S = 10.0
LIVE_SLOPE_ALPHA = 0.3       # weight of the newest local slope in the prediction


def _warp_max():
    return LIVE_WARP_MAX_SLOPE if (LIVE_MODE["on"] or CHORDS_MODE["on"]) else WARP_MAX_SLOPE


def _live_ncc(fs, fv, t, lag_lo, lag_hi, w):
    """Normalised correlation of fs[t:t+w] against fv at lags
    lag_lo..lag_hi (frames). Returns (lags, r) or (None, None)."""
    s = fs[t:t + w] - fs[t:t + w].mean()
    sn = np.linalg.norm(s)
    lo, hi = t + lag_lo, t + lag_hi + w
    if sn < 1e-9 or lo < 0 or hi > len(fv):
        lo2, hi2 = max(lo, 0), min(hi, len(fv))
        if sn < 1e-9 or hi2 - lo2 < w + 2:
            return None, None
        lag_lo, lo = lag_lo + (lo2 - lo), lo2
        hi = hi2
    seg = fv[lo:hi]
    r = np.correlate(seg, s, mode="valid")
    cs = np.cumsum(np.concatenate([[0.0], seg]))
    cs2 = np.cumsum(np.concatenate([[0.0], seg * seg]))
    m = (cs[w:] - cs[:-w]) / w
    var = (cs2[w:] - cs2[:-w]) - w * m * m
    r = r / (np.sqrt(np.maximum(var, 1e-12)) * sn)
    return np.arange(lag_lo, lag_lo + len(r)), r


def _live_onset_dense(song_paths, video_path, step_s=DENSE_STEP_S):
    """Dense measurement for repair --live (see LIVE_MODE)."""
    first = Path(song_paths[0]) if song_paths else None
    parts = []
    for p in _onset_stems(first):
        try:
            if stem_is_blank(p):
                continue
            parts.append(decode(p, sr=ONSET_SR))
        except SystemExit:
            continue
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    fs = _onset_env(mix)
    fv = _onset_env(decode(video_path, sr=ONSET_SR))
    fps = ONSET_SR / ONSET_HOP
    song_len, video_len = len(mix) / ONSET_SR, len(fv) / fps
    W = int(LIVE_WIN_S * fps)
    C, H = int(LIVE_TRACK_CTX_S * fps), int(LIVE_TRACK_HALF_S * fps)
    centres = [c for c in np.arange(LIVE_WIN_S / 2, song_len - LIVE_WIN_S / 2 + 1e-9, step_s / 2)]

    def window(c):
        return int(round((c - LIVE_WIN_S / 2) * fps))

    # Anchor: the clearest match over a wide lag range.
    rng = int((LIVE_ANCHOR_RANGE_S + abs(song_len - video_len)) * fps)
    best = None
    for k, c in enumerate(centres):
        lg, r = _live_ncc(fs, fv, window(c), -rng, rng, W)
        if lg is None:
            continue
        i = int(np.argmax(r))
        z = (r[i] - np.median(r)) / (r.std() + 1e-12)
        if best is None or z > best[0]:
            best = (z, k, lg[i] / fps)
    points = []
    if best is not None:
        z0, k0, o0 = best
        points.append((float(centres[k0]), float(o0), float(z0)))
        for direction in (+1, -1):
            k, t_prev, off, slope = k0, centres[k0], o0, 0.0
            while True:
                k += direction
                if k < 0 or k >= len(centres):
                    break
                c = centres[k]
                pred = off + slope * (c - t_prev)
                pc = int(round(pred * fps))
                lg, r = _live_ncc(fs, fv, window(c), pc - C, pc + C, W)
                if lg is None or len(r) < 2 * C:
                    continue
                mid = int(np.argmin(np.abs(lg - pc)))
                loc = r[max(0, mid - H):mid + H + 1]
                j = int(np.argmax(loc))
                z = (loc[j] - np.median(r)) / (r.std() + 1e-12)
                if z < LIVE_TRACK_MIN_Z:
                    continue
                o_new = lg[max(0, mid - H) + j] / fps
                slope = (1 - LIVE_SLOPE_ALPHA) * slope + LIVE_SLOPE_ALPHA * ((o_new - off) / (c - t_prev))
                slope = max(-LIVE_WARP_MAX_SLOPE, min(LIVE_WARP_MAX_SLOPE, slope))
                t_prev, off = c, o_new
                points.append((float(c), float(o_new), float(z)))
    points.sort(key=lambda p: p[0])
    return {
        "song": str(first), "video": str(video_path),
        "stems": [str(p) for p in song_paths],
        "vocals_mode": False, "drums_mode": False,
        "song_len": song_len, "video_len": video_len,
        "offset_ms": (points[len(points) // 2][1] * 1000.0) if points else 0.0,
        "confidence": best[0] if best else 0.0,
        "threshold": LIVE_TRACK_MIN_Z, "points": points, "trusted": points, "kept": points,
        "second_opinion_levels": [], "_envs": None,
    }


# 1.23.7: chord alignment (repair --chords, audit --chords). The other
# matchers compare loudness envelopes or note onsets, which change
# completely between two PERFORMANCES of a song (different drummer,
# mix, room, crowd): TV mimes to another take, re-recordings, steady
# live takes. Harmony survives a different take, so this aligns
# chroma (12 pitch classes, 4 frames/s) with dynamic time warping and
# reads the offset curve off the warping path. Tested on 9 such
# videos: a clean, usable line on 7 (Jackson 5 6.5% fast, Molly
# Hatchet 6.2% slow, Wheatus 2020's 5 s jump, flat lines confirming
# Crocodile Rock live, Mountain, Let's Dance, Pixies' drift); it
# wanders only on rearranged or unsteady live shows. It is coarse
# (0.25 s), so it decides the SHAPE of the repair; the final ini value
# still comes from the standard measure when that is coherent.
CHORDS_MODE = {"on": False}
CHORD_SR = 8000
CHORD_HOP = 2000          # 0.25 s frames
CHORD_NFFT = 4096
CHORD_STEP_PENALTY = 1.5  # cost weight of a non-diagonal DTW step
CHORD_WIN_S = 10.0        # dense points: one per 10 s of song
CHORD_TRUST_FRAC = 0.65   # a point is trusted when its local cost is under this fraction of the random-pair cost
CHORD_SCORE_THRESHOLD = 3.0


def _chroma_frames(x):
    n = 1 + max(0, (len(x) - CHORD_NFFT) // CHORD_HOP)
    if n < 2:
        return np.zeros((0, 12))
    idx = np.arange(CHORD_NFFT)[None, :] + CHORD_HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * np.hanning(CHORD_NFFT), axis=1))
    freqs = np.fft.rfftfreq(CHORD_NFFT, 1.0 / CHORD_SR)
    ok = (freqs > 80) & (freqs < 3000)
    pc = np.round(12 * np.log2(freqs[ok] / 440.0)).astype(int) % 12
    c = np.zeros((n, 12))
    sub = spec[:, ok]
    for k in range(12):
        c[:, k] = sub[:, pc == k].sum(1)
    c = np.log1p(c)
    c -= c.mean(1, keepdims=True)
    c /= np.linalg.norm(c, axis=1, keepdims=True) + 1e-9
    return c


_CHORD_KEY = {"k": 0}
_LAST_CHECK = {"v": None, "detail": None}   # 1.27.16: the last onset check's windows, for the GUI's chords animation
CHORD_KEY_MARGIN = 1.15   # a transposition must beat no-transposition by this factor


def _chord_key_shift(cs, cv):
    """Semitone rotation (-5..+6) of the video's chroma that best matches
    the song's overall pitch-class profile, or 0 when none clearly beats
    the untransposed match. Signed so +1 means the video is one semitone
    LOWER than the chart."""
    # Score each rotation by how well 20 s stretches of the song (one
    # every 20 s) find a match anywhere in the video; a whole-song
    # pitch-class average is not enough (it picked a tritone for Jolene).
    fps = CHORD_SR / CHORD_HOP
    L = int(20 * fps)
    if len(cs) <= L or len(cv) <= L:
        return 0
    csn = _seg_norm(cs)
    scores = {}
    for k in range(-5, 7):
        cvk = _seg_norm(np.roll(cv, k, axis=1))
        vals = []
        for s0 in range(0, len(csn) - L, L):
            seg = csn[s0:s0 + L]
            sims = np.zeros(len(cvk) - L)
            for q in range(0, L, 4):
                sims += cvk[q:q + len(sims)] @ seg[q]
            vals.append(float(sims.max()) / (L / 4))
        scores[k] = float(np.mean(vals)) if vals else 0.0
    best = max(scores, key=scores.get)
    if best == 0 or scores[best] <= 0 or scores[best] < CHORD_KEY_MARGIN * max(scores[0], 1e-9):
        return 0
    return best


def _chord_path(song_paths, video_path):
    """DTW of the summed stems' chroma against the video's chroma, open
    at both ends of the video. Returns (song_to_video frame map,
    cost matrix, random-pair cost, song_len, video_len)."""
    first = Path(song_paths[0])
    parts = []
    for p in _onset_stems(first):
        try:
            if stem_is_blank(p):
                continue
            parts.append(decode(p, sr=CHORD_SR))
        except SystemExit:
            continue
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    v = decode(video_path, sr=CHORD_SR)
    cs, cv = _chroma_frames(mix), _chroma_frames(v)
    k = _chord_key_shift(cs, cv)
    _CHORD_KEY["k"] = k                      # 1.27.16: for the GUI's chords animation only
    if k:
        # 1.24.8: a live or TV performance in another key (Dolly Parton's
        # 1988 "Jolene" is a semitone off the chart). Rotate the video's
        # pitch classes so the harmonies line up again.
        print(f"  Chord mode: the video is in a different key ({k:+d} semitone"
              f"{'s' if abs(k) != 1 else ''}); comparing harmonies transposed.")
        cv = np.roll(cv, k, axis=1)
    C = 1.0 - cs @ cv.T
    n, m = C.shape
    D = np.full((n + 1, m + 1), np.inf)
    D[0, :] = 0.0
    B = np.zeros((n + 1, m + 1), dtype=np.int8)
    for i in range(1, n + 1):
        row = C[i - 1]
        Dp, Dc = D[i - 1], D[i]
        for j in range(1, m + 1):
            a, b, c = Dp[j - 1], Dp[j], Dc[j - 1]
            if a <= b and a <= c:
                Dc[j], B[i, j] = a + row[j - 1], 0
            elif b <= c:
                Dc[j], B[i, j] = b + row[j - 1] * CHORD_STEP_PENALTY, 1
            else:
                Dc[j], B[i, j] = c + row[j - 1] * CHORD_STEP_PENALTY, 2
    i, j = n, int(np.argmin(D[n, 1:])) + 1
    mp = {}
    while i > 0 and j > 0:
        mp[i - 1] = j - 1
        s = B[i, j]
        if s == 0:
            i, j = i - 1, j - 1
        elif s == 1:
            i -= 1
        else:
            j -= 1
    return mp, C, float(np.mean(C)), len(mix) / CHORD_SR, len(v) / CHORD_SR


def _chord_points(song_paths, video_path):
    mp, C, rand, song_len, video_len = _chord_path(song_paths, video_path)
    fps = CHORD_SR / CHORD_HOP
    w = int(CHORD_WIN_S * fps)
    pts = []
    for t0 in range(0, C.shape[0] - w + 1, w):
        frames = [k for k in range(t0, t0 + w) if k in mp]
        if len(frames) < w // 2:
            continue
        offs = [(mp[k] - k) / fps for k in frames]
        cost = float(np.mean([C[k, mp[k]] for k in frames]))
        score = 10.0 * (1.0 - cost / max(rand, 1e-9))
        pts.append(((t0 + w / 2) / fps, float(np.median(offs)), score, cost < CHORD_TRUST_FRAC * rand))
    return pts, song_len, video_len, rand


CHORD_RUN_MAX_STEP_S = 0.5  # neighbouring points belong to one run when their offsets differ by at most
CHORD_RUN_MAX_RATE = 0.12   # ... STEP + RATE x the time between them (a 12% drift, or a skipped window, stays one run)
CHORD_RUN_MIN_POINTS = 3     # shorter runs are treated as noise
CHORD_MIN_COVERAGE = 0.3     # kept runs must span this fraction of the song


def _chord_runs(pts):
    """Split the trusted chord points into runs of smooth offset
    (neighbours within CHORD_RUN_MAX_STEP_S) and keep the runs with at
    least CHORD_RUN_MIN_POINTS points: a performance's real structure
    (one line, or levels separated by edits) survives, the wandering
    ends where the performances part ways are dropped."""
    good = [(t, o, z) for (t, o, z, ok) in pts if ok]
    runs = []
    for p in good:
        last = runs[-1][-1] if runs else None
        if last and abs(p[1] - last[1]) <= CHORD_RUN_MAX_STEP_S + CHORD_RUN_MAX_RATE * (p[0] - last[0]):
            runs[-1].append(p)
        else:
            runs.append([p])
    return [r for r in runs if len(r) >= CHORD_RUN_MIN_POINTS]


def _chord_dense(song_paths, video_path, step_s=DENSE_STEP_S):
    """Dense measurement for repair --chords (see CHORDS_MODE)."""
    pts, song_len, video_len, _rand = _chord_points(song_paths, video_path)
    runs = _chord_runs(pts)
    trusted = [(t, o, max(z, CHORD_SCORE_THRESHOLD)) for r in runs for (t, o, z) in r]
    points = [(t, o, z) for (t, o, z, _ok) in pts]
    if ANIM:                                 # 1.27.16: the harmony match, for the GUI's chords animation only
        tset = {round(t, 3) for r in runs for (t, _o, _z) in r}
        _anim("chords", stage="match", key=_CHORD_KEY["k"], song_len=song_len, video_len=video_len,
              pts=[[round(t, 2), round(o, 3), round(z, 2), round(t, 3) in tset] for (t, o, z, _ok) in pts][:300])
    return {
        "song": str(song_paths[0]), "video": str(video_path),
        "stems": [str(p) for p in song_paths],
        "vocals_mode": False, "drums_mode": False,
        "song_len": song_len, "video_len": video_len,
        "offset_ms": (trusted[len(trusted) // 2][1] * 1000.0) if trusted else 0.0,
        "confidence": float(np.mean([p[2] for p in trusted])) if trusted else 0.0,
        "threshold": CHORD_SCORE_THRESHOLD, "points": points, "trusted": trusted, "kept": trusted,
        "second_opinion_levels": [], "_envs": None,
    }


def chord_summary(song_paths, video_path):
    """One-line verdict of the chord alignment, for audit --chords."""
    pts, song_len, _vl, _rand = _chord_points(song_paths, video_path)
    runs = _chord_runs(pts)
    if not runs:
        return "chords: no clear match"
    cov = sum(r[-1][0] - r[0][0] + CHORD_WIN_S for r in runs) / max(song_len, 1e-9)
    span = f"{mmss(runs[0][0][0])}-{mmss(runs[-1][-1][0])}"
    if cov < CHORD_MIN_COVERAGE:
        return f"chords: wanders (clear structure over only {cov * 100:.0f}% of the song) -- likely a rearranged or unsteady live take"
    descr = []
    for r in runs:
        t = np.array([p[0] for p in r])
        o = np.array([p[1] for p in r])
        slope = float(np.polyfit(t, o, 1)[0]) if len(r) >= 2 else 0.0
        if abs(slope) * (t[-1] - t[0]) < 0.5:
            descr.append(f"flat at {np.median(o):+.2f} s ({mmss(t[0])}-{mmss(t[-1])})")
        else:
            descr.append(f"video {abs(slope) * 100:.1f}% {'slower' if slope > 0 else 'faster'} "
                         f"({mmss(t[0])}-{mmss(t[-1])})")
    if len(runs) == 1:
        tail = "" if descr[0].startswith("flat") else " -> one retime (repair --chords)"
        return f"chords: {descr[0]}, {cov * 100:.0f}% of song{tail}"
    return (f"chords: {len(runs)} sections with {len(runs) - 1} jump(s): " + "; ".join(descr) +
            f" ({cov * 100:.0f}% of song) -> repair --chords")


# 1.24.0: audit --verify. An independent whole-song check of the delay
# that is ACTUALLY in song.ini (the re-measure in audit can agree with
# its own mistake, as with Drown's 98 s offset). It sums every stem,
# compares note-onset envelopes (spectral flux, 10 ms) of the song and
# the video in 15 s windows every 5 s, and for each window asks where
# the best match sits within +/-1 s of the ini delay. It reports how
# many clearly matched windows land within 60 ms, the typical miss,
# and the drift of the misses over the song, plus a verdict. This is
# the same check used by hand on four libraries (2026-11-22/23).
VERIFY_WIN_S = 15.0
VERIFY_STEP_S = 5.0
VERIFY_CTX_S = 20.0       # prominence is judged against +/- this much lag
VERIFY_LOCAL_S = 1.0      # the window's own best match is taken within +/- this of the ini delay
VERIFY_MIN_PROM = 4.0     # a window counts only when its local peak stands out this much
VERIFY_LAND_MS = 60.0     # a counted window "lands" within this of the ini delay


def verify_delay(folder, offset_ms, video=None):
    """Independent check of a delay. Returns a dict: windows (landed,
    counted), miss_ms (median |miss| of landed windows), drift_ms
    (line fit of the landed misses over the song), verdict."""
    folder = Path(folder)
    video = Path(video) if video else folder / "video.mp4"
    stems = [p for p in _onset_stems(folder / "song.ini") if p.suffix.lower() in AUDIO_EXTS]
    parts = []
    for p in stems:
        try:
            if stem_is_blank(p):
                continue
            parts.append(decode(p, sr=ONSET_SR))
        except SystemExit:
            continue
    if not parts:
        return {"verdict": "no audio"}
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    fs = _onset_env(mix)
    fv = _onset_env(decode(video, sr=ONSET_SR))
    fps = ONSET_SR / ONSET_HOP
    W, C, H = int(VERIFY_WIN_S * fps), int(VERIFY_CTX_S * fps), int(VERIFY_LOCAL_S * fps)
    base = int(round(offset_ms / 1000.0 * fps))
    landed, counted, all_miss, detail = [], 0, [], []
    t = 0
    while t + W <= len(fs):
        lg, r = _live_ncc(fs, fv, t, base - C, base + C, W)
        if lg is not None and len(r) > 2 * H + 2:
            mid = int(np.argmin(np.abs(lg - base)))
            lo = max(0, mid - H)
            loc = r[lo:mid + H + 1]
            if len(loc) >= 3:
                j = int(np.argmax(loc))
                prom = (loc[j] - np.median(r)) / (r.std() + 1e-12)
                frac = 0.0
                if 0 < j < len(loc) - 1:
                    a, b, cc = loc[j - 1], loc[j], loc[j + 1]
                    den = a - 2 * b + cc
                    frac = 0.5 * (a - cc) / den if den != 0 else 0.0
                miss_ms = ((lg[lo + j] + frac) - base) * 1000.0 / fps
                if prom >= VERIFY_MIN_PROM:
                    counted += 1
                    all_miss.append(miss_ms)
                    detail.append(((t + W / 2) / fps, miss_ms, abs(miss_ms) <= VERIFY_LAND_MS))
                    if abs(miss_ms) <= VERIFY_LAND_MS:
                        landed.append(((t + W / 2) / fps, miss_ms))
        t += int(VERIFY_STEP_S * fps)
    n = len(landed)
    med = float(np.median([abs(m) for _t, m in landed])) if landed else None
    drift = None
    if n >= 3:
        tt = np.array([x[0] for x in landed])
        mm = np.array([x[1] for x in landed])
        drift = float(np.polyfit(tt, mm, 1)[0] * (len(mix) / ONSET_SR))
    frac_l = n / counted if counted else 0.0
    if counted < 5:
        verdict = "Unverified"
    elif frac_l >= 0.9 and (med or 0) <= 10:
        verdict = "Excellent"
    elif frac_l >= 0.85 and (med or 0) <= 50:
        verdict = "Good"
    elif frac_l >= 0.7:
        verdict = "Fair"
    else:
        verdict = "Poor"
    try:
        beat = beat_ambiguity(folder, detail)
    except Exception:
        beat = None
    _LAST_CHECK["detail"] = detail           # 1.27.16: for the GUI's chords animation only (result unchanged)
    return {"windows": (n, counted), "miss_ms": med, "drift_ms": drift, "verdict": verdict,
            "all_miss_ms": all_miss, "beat": beat}

# 1.27.1: a verify miss that is a whole number of beats is "beat-ambiguous": when the video's audio is a
# different mix, the onset match can lock onto the neighbouring beat although the video is right. The
# verdict is NOT changed by this; it is reported beside it.
BEAT_AMBIG_TOL_MS = 60.0
BEAT_AMBIG_MAX_BEATS = 2


def _vlq(b, i):
    v = 0
    while True:
        c = b[i]
        i += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            return v, i


def song_tempo_map(folder):
    """[(seconds, seconds_per_beat), ...] from notes.mid (all tracks' tempo events) or notes.chart;
    None when neither can be read."""
    folder = Path(folder)
    mid = folder / "notes.mid"
    try:
        if mid.is_file():
            b = mid.read_bytes()
            if b[:4] != b"MThd":
                return None
            ntrk = int.from_bytes(b[10:12], "big")
            div = int.from_bytes(b[12:14], "big")
            if div & 0x8000 or div == 0:
                return None
            ev = []
            i = 14
            for _ in range(ntrk):
                if b[i:i + 4] != b"MTrk":
                    break
                ln = int.from_bytes(b[i + 4:i + 8], "big")
                j, end, tick, run = i + 8, i + 8 + ln, 0, None
                while j < end:
                    dt, j = _vlq(b, j)
                    tick += dt
                    st = b[j]
                    if st == 0xFF:
                        typ = b[j + 1]
                        n, j = _vlq(b, j + 2)
                        if typ == 0x51 and n == 3:
                            ev.append((tick, int.from_bytes(b[j:j + 3], "big") / 1e6))
                        j += n
                    elif st in (0xF0, 0xF7):
                        n, j = _vlq(b, j + 1)
                        j += n
                    else:
                        if st & 0x80:
                            run = st
                            j += 1
                        hi = (run or 0) & 0xF0
                        j += 1 if hi in (0xC0, 0xD0) else 2
                i = end
            res = div
        else:
            ch = folder / "notes.chart"
            if not ch.is_file():
                return None
            txt = ch.read_text(encoding="utf-8-sig", errors="replace")
            m = re.search(r"Resolution\s*=\s*(\d+)", txt)
            res = int(m.group(1)) if m else 192
            sync = re.search(r"\[SyncTrack\]\s*\{(.*?)\}", txt, re.S)
            ev = [(int(a), 60000.0 / int(bpm)) for a, bpm in
                  re.findall(r"(\d+)\s*=\s*B\s+(\d+)", sync.group(1) if sync else "") if int(bpm) > 0]
    except (OSError, IndexError, ValueError):
        return None
    if not ev:
        ev = [(0, 0.5)]
    ev.sort()
    if ev[0][0] != 0:
        ev.insert(0, (0, 0.5))
    out, sec, last_tick, spb = [], 0.0, 0, ev[0][1]
    for tick, s in ev:
        sec += (tick - last_tick) / res * spb
        last_tick, spb = tick, s
        if out and abs(out[-1][0] - sec) < 1e-9:
            out[-1] = (sec, s)
        else:
            out.append((sec, s))
    return out


def beat_ambiguity(folder, rows):
    """rows: [(song_time_s, miss_ms, landed), ...] of verify's counted windows. Returns a dict with how
    many of the missed windows are within BEAT_AMBIG_TOL_MS of 1..BEAT_AMBIG_MAX_BEATS beats, and a
    one-line summary; None when the song's tempo map cannot be read."""
    tm = song_tempo_map(folder)
    if not tm:
        return None
    missed = [(float(t_), float(m)) for t_, m, ok in rows if not ok]
    beats, nb = {}, 0
    for t_, m in missed:
        spb = tm[0][1]
        for s0, s in tm:
            if s0 <= t_:
                spb = s
            else:
                break
        bms = spb * 1000.0
        k = int(round(abs(m) / bms)) if bms > 0 else 0
        if 1 <= k <= BEAT_AMBIG_MAX_BEATS and abs(abs(m) - k * bms) <= BEAT_AMBIG_TOL_MS:
            nb += 1
            beats[k] = beats.get(k, 0) + 1
    landed = sum(1 for r in rows if r[2])
    counted = len(rows)
    summary = None
    if missed:
        ks = sorted(beats)
        span = "" if not ks else (f"{ks[0]} beat" if ks == [1] else f"{ks[0]}-{ks[-1]} beats" if len(ks) > 1
                                  else f"{ks[0]} beats")
        summary = (f"{landed}/{counted} land; {nb} of the other {len(missed)} are exactly {span} off"
                   if nb else f"{landed}/{counted} land; none of the other {len(missed)} is a whole beat off")
    return {"beat_ambiguous": nb, "missed": len(missed), "by_beats": {str(k): v for k, v in beats.items()},
            "landed_or_beat": landed + nb, "counted": counted, "summary": summary}


CHORD_INI_REFINE_MIN_WINDOWS = 8   # 1.24.3: onset windows needed to refine a chords-repair ini
CHORD_INI_REFINE_AGREE_MS = 60.0   # ... and at least half of them within this of their median


def _onset_ini_refine(folder, offset_ms, video=None):
    """1.24.3: refine a delay with the note-onset windows of verify_delay.
    repair --chords builds its pieces from 0.25 s chroma frames, so the
    ini it writes can sit 100+ ms off the beat (Time Warp: every onset
    window agreed at about -110 ms). Returns the refined delay, or None
    when the windows do not agree well enough to move it."""
    try:
        v = verify_delay(folder, offset_ms, video)
    except (Exception, SystemExit):
        return None
    m = v.get("all_miss_ms") or []
    if len(m) < CHORD_INI_REFINE_MIN_WINDOWS:
        return None
    med = float(np.median(m))
    if sum(abs(x - med) <= CHORD_INI_REFINE_AGREE_MS for x in m) * 2 < len(m):
        return None
    return offset_ms + med


MERGE_SLOPE_TOL = 0.002  # adjacent intervals merge into one piece when their slopes are this close
VERIFY_TOL_S = 0.15      # a repaired video is verified when its trusted offsets are flat within this
# Dense windows score lower than the 7-point measure's thresholds
# (8 / 5): within-window drift smears the correlation peak, so a
# retimed video that the 7-point measure trusts at 8 can score 5-7
# densely. The noise floor for a 20 s window is ~4.7 (white noise
# and a reversed song both score 3.7-4.7), so 5 / 3 still clears
# it — and the classification's agreement checks (outlier removal,
# sustained runs, verification) are the real safety net, not the
# raw score alone.
DENSE_MIN_CONFIDENCE = 5.0
DENSE_MIN_CONFIDENCE_VOCALS = 3.0
# Drums use the same lower threshold as vocals: a stem matches only
# part of the video's full-mix audio, so its correlation scores sit
# below a full-mix-vs-full-mix match, just like vocals do.
DENSE_MIN_CONFIDENCE_DRUMS = 3.0


def _raw_peaks(video, song, center_s, sr, min_z, min_sep_s=0.5, top_n=20):
    """Local peaks of the raw-audio correlation at one window, as
    [(offset_s, z)] sorted by z descending, capped at top_n. The
    single best lag is a chorus repeat as often as the truth on a
    repetitive song, but the true level is a strong peak at many
    consecutive windows while a repeat is strong at only one or
    two — so the second opinion works from the peaks, not the
    best. Peaks closer than min_sep_s are side lobes of one
    match, not separate candidates."""
    half = int(WINDOW_S * sr / 2)
    c = int(center_s * sr)
    s0 = max(c - half, 0)
    s1 = min(c + half, len(song))
    chunk = song[s0:s1]
    if len(chunk) < 5 * sr or len(chunk) > len(video):
        return []
    corr = correlate(video, chunk, mode="full", method="fft")
    z = (corr - corr.mean()) / (corr.std() + 1e-12)
    idx, _props = find_peaks(z, height=min_z,
                             distance=max(1, int(min_sep_s * sr)))
    out = []
    for i in idx:
        delta = 0.0
        if 0 < i < len(corr) - 1:
            y0, y1, y2 = corr[i - 1], corr[i], corr[i + 1]
            denom = y0 - 2 * y1 + y2
            if denom != 0:
                delta = 0.5 * (y0 - y2) / denom
        lag = i - (len(chunk) - 1) + delta
        out.append(((lag - s0) / sr, float(z[i])))
    out.sort(key=lambda p: -p[1])
    return out[:top_n]


def _drift_search(song_raw, video_raw, song_len, video_len):
    """Multi-peak drift search (1.21.0): find a steady tempo drift
    when the per-window best matches are chorus repeats.

    The standard measure and the dense measurement each keep only
    the single best match per window, and on a repetitive song
    that best match is usually a repeat — a different verse or
    chorus that scores as well as the truth. In Tracy Bonham -
    Mother Mother the true alignment is a steady drift (the video
    runs ~3.4% slower, offset sliding from about -5.5 s to 0 s),
    but the best peak is a repeat at 13 of 18 windows, so the
    7-point measure agrees on 1 of 7 and the dense curve is
    incoherent. The true drift line IS in the raw peaks, though:
    at every window there is a peak on it with z 5-15, it is just
    never the winner. So instead of taking one peak per window,
    this keeps the top few peaks per window and looks for a
    straight line (offset = intercept + slope * t) through one
    peak per window. The true drift is a line; the repeats are
    scattered, so the line that passes near a peak in the most
    windows wins. Returns (slope, intercept, n_support, mean_z)
    or None when no line is well supported. A line is only
    accepted when it is a real tempo difference (its drift over
    the song exceeds DRIFT_THRESHOLD_S) — a flat line is just a
    level, and the cluster fallback already handles those.
    """
    centres = [float(c) for c in np.arange(DENSE_STEP_S, song_len - 5, DENSE_STEP_S)]
    if len(centres) < DRIFT_MIN_SUPPORT:
        return None
    per_centre = []
    for c in centres:
        peaks = _raw_peaks(video_raw, song_raw, c, SR, DRIFT_MIN_Z, top_n=DRIFT_TOP_N)
        per_centre.append(peaks)
    n = len(centres)

    def _support(slope, icpt):
        """Windows with a peak within DRIFT_TOL_S of the line, as
        [(centre, offset, z)] using each window's closest peak."""
        out = []
        for k in range(n):
            if not per_centre[k]:
                continue
            pred = icpt + slope * centres[k]
            pk = min(per_centre[k], key=lambda p: abs(p[0] - pred))
            if abs(pk[0] - pred) <= DRIFT_TOL_S:
                out.append((centres[k], pk[0], pk[1]))
        return out

    best = None  # ((n_support, mean_z), slope, intercept, support)
    for i in range(n):
        if not per_centre[i]:
            continue
        for j in range(i + 1, n):
            if centres[j] - centres[i] < DRIFT_MIN_SEP_S:
                continue
            if not per_centre[j]:
                continue
            dt = centres[j] - centres[i]
            for (o1, _z1) in per_centre[i]:
                for (o2, _z2) in per_centre[j]:
                    slope = (o2 - o1) / dt
                    if abs(slope) > MAX_SPEED_DIFF:
                        continue
                    icpt = o1 - slope * centres[i]
                    support = _support(slope, icpt)
                    if len(support) < DRIFT_MIN_SUPPORT:
                        continue
                    mean_z = float(np.mean([s[2] for s in support]))
                    key = (len(support), mean_z)
                    if best is None or key > best[0]:
                        best = (key, slope, icpt, support)
    if best is None:
        return None
    # Refine: least-squares line through the supporting peaks, then
    # re-count support with the refined line (the seed pair's line
    # is only as accurate as its two peaks).
    (_key, slope, icpt, support) = best
    t = np.array([s[0] for s in support])
    e = np.array([s[1] for s in support])
    try:
        rslope, ricpt = [float(v) for v in np.polyfit(t, e, 1)]
    except Exception:
        rslope, ricpt = slope, icpt
    if abs(rslope) > MAX_SPEED_DIFF:
        return None
    support = _support(rslope, ricpt)
    if len(support) < max(DRIFT_MIN_SUPPORT, int(np.ceil(DRIFT_MIN_SUPPORT_FRAC * n))):
        return None
    mean_z = float(np.mean([s[2] for s in support]))
    if mean_z < DRIFT_MIN_MEAN_Z:
        return None
    # A flat line is a level, not a drift — the cluster fallback
    # owns those. Only a real tempo difference counts here.
    if abs(rslope * song_len * 0.80) <= DRIFT_THRESHOLD_S:
        return None
    return (rslope, ricpt, len(support), mean_z)


def _second_opinion_correct(points, centres_used, kept, song_raw, video_raw,
                            song_len, video_len, threshold, step_s):
    """Cross-check a kept run's level against the raw audio (vocals
    mode only; called from dense_measure after the first _kept
    pass). Returns (new points list, introduced levels).

    The band-passed envelope is what the dense measurement plans
    from, but on a repetitive song it can lock onto a repeated
    phrase: the envelope only sees rhythm and energy, which repeat
    identically, while the raw waveform still carries the pitch and
    timbre that tell one chorus from the next. In Bizarre Love
    Triangle the envelope's post-step level is +9.5 s (a chorus
    repeat) while the raw audio puts it at +25.4 s at five
    consecutive windows. The envelope level is therefore not
    trusted blindly — but only for a short run of two or three
    points. A run of two or three windows agreeing is weak
    evidence (two is below the sustained threshold, and three
    is only just at it — in Sugar Ray - Every Morning a
    three-point run at +6.5 s turned out to be a chorus repeat
    while the raw audio put the true level at +19.6 s), and
    those are the only cases the second opinion touches: a
    longer run is already well supported by the envelope, and a
    single point is too weak to arbitrate at all.
    For a two-point run, the raw correlation peaks are collected
    across the run's span and clustered by lag. The run is
    overturned only when another cluster is supported at more
    windows than its own level, at at least four windows, with a
    mean raw z of at least 8. Those bars are deliberately high:
    the raw audio has repeats of its own, and a marginal win
    would just swap one repeat for another (the first version of
    this did exactly that on I Will Wait and the Romantics tempo
    case). The run's own level is not judged by its raw z — a
    repeat can score moderately at a window or two, so what
    matters is that the alternative is supported at more windows
    and emphatically, not that the run's own level is weak.
    The winning cluster's peaks replace the envelope's points at
    those centres, so the corrected level arrives as a sustained
    run — which is what lets the budget exemption in
    _kept_dense_points see it as a real level. The introduced
    levels are returned so _kept knows which levels the raw audio
    vouched for (a terminal run at any other level gets no
    exemption). Points are replaced by nominal centre, so an
    overturned window speaks with the raw result instead of the
    envelope's."""
    if not kept:
        return points, []
    centre_of = {}
    teff_of = {}
    for i, p in enumerate(points):
        centre_of[id(p)] = centres_used[i]
        teff_of.setdefault(centres_used[i], p[0])
    runs = _split_dense_runs(kept)
    run_centres = []
    for r in runs:
        cs = sorted(centre_of[id(p)] for p in r if id(p) in centre_of)
        run_centres.append(cs)
    # Coverage bound (see _kept_dense_points): the video's
    # content ends at video_len mapped through the last
    # sustained kept run's level. A span that runs past it
    # collects raw peaks from a region where the video has
    # nothing to match, and a sustained repeat there can
    # outscore the true level — in Ain't It Fun the -92 s
    # repeat past the video's end overturned the real -27.4 s
    # two-point run once the tail runs were dropped and the
    # span ran to the song's end. With no sustained run there
    # is no anchor, and the bound is skipped.
    sustained_levels = [_run_level(r) for r in runs
                        if len(r) >= DENSE_MIN_RUN]
    coverage_end = None
    if sustained_levels:
        coverage_end = video_len - sustained_levels[-1]
    replacements = {}
    introduced = []
    for ri, run in enumerate(runs):
        if not run or not run_centres[ri]:
            continue
        if len(run) not in (2, 3):
            continue
        run_level = _run_level(run)
        span_start = run_centres[ri][0]
        # The span runs to the song's end (not song_len - step):
        # a run at the end of a short song only spans a few
        # centres, and stopping a step short can leave the
        # alternative cluster one centre below the size bar —
        # in Sugar Ray - Every Morning the false three-point
        # run at 170-190 s only spans 170/180/190 with the old
        # bound, while the true level also peaks at 200 s. A
        # centre at or before song_len still yields a valid raw
        # window (at least half of it is song audio).
        span_end = song_len
        if coverage_end is not None:
            span_end = min(span_end, coverage_end)
        if ri + 1 < len(runs) and run_centres[ri + 1]:
            span_end = min(span_end, run_centres[ri + 1][0] - step_s)
        span = []
        c = span_start
        while c <= span_end + 1e-9 and len(span) < 8:
            span.append(c)
            c += step_s
        all_peaks = []
        for c in span:
            for (o, z) in _raw_peaks(video_raw, song_raw, c, SR, threshold):
                all_peaks.append((o, z, c))
        if not all_peaks:
            continue
        # Support for the run's own level: windows where a raw
        # peak sits within tolerance of it.
        own_centres = {c for (o, _z, c) in all_peaks
                       if abs(o - run_level) <= SECOND_OPINION_TOL_S}
        own_size = len(own_centres)
        # Cluster the remaining peaks by lag; a cluster's size is
        # the number of distinct centres it appears at.
        rest = [(o, z, c) for (o, z, c) in all_peaks
                if abs(o - run_level) > SECOND_OPINION_TOL_S]
        clusters = []
        used = [False] * len(rest)
        for i, (o, z, c) in enumerate(rest):
            if used[i]:
                continue
            members = [(o, z, c)]
            used[i] = True
            for j in range(i + 1, len(rest)):
                if used[j]:
                    continue
                (o2, z2, c2) = rest[j]
                if (abs(o2 - o) <= SECOND_OPINION_TOL_S
                        and all(m[2] != c2 for m in members)):
                    members.append((o2, z2, c2))
                    used[j] = True
            clusters.append(members)
        best_alt = None
        best_alt_score = None
        for members in clusters:
            centres = {m[2] for m in members}
            sc = (len(centres),
                  sum(m[1] for m in members) / len(members))
            if best_alt_score is None or sc > best_alt_score:
                best_alt = (members, sc)
                best_alt_score = sc
        if best_alt is None:
            continue
        alt_members, (alt_size, alt_z) = best_alt
        if alt_size < SECOND_OPINION_MIN_ALT_SIZE:
            continue
        if alt_z < SECOND_OPINION_MIN_ALT_Z:
            continue
        if alt_size <= own_size:
            continue
        alt_level = sorted(m[0] for m in alt_members)[len(alt_members) // 2]
        introduced.append(float(alt_level))
        for (o, z, c) in alt_members:
            replacements[c] = (float(teff_of.get(c, c)), float(o), float(z))
    if not replacements:
        return points, introduced
    out = []
    replaced = set()
    for i, p in enumerate(points):
        c = centres_used[i]
        if c in replacements and c not in replaced:
            out.append(replacements[c])
            replaced.add(c)
        elif c in replacements:
            continue
        else:
            out.append(p)
    for c, pt in replacements.items():
        if c not in replaced:
            out.append(pt)
    return sorted(out, key=lambda p: p[0]), introduced


def _raw_step_check(song_raw, video_raw, song_len, video_len, base_level, base_end_t, step_s):
    """Find a step the envelope missed entirely, from the raw audio (1.22.0).

    The envelope can miss a step outright on a repetitive song: it
    locks onto a loud repeated phrase instead of the true post-step
    level, so the post-step windows scatter across repeats and no
    second run survives _kept_dense_points. In Imagine Dragons -
    Believer the envelope sees one flat level (-3.78 s) and calls
    it a warp, while the raw audio puts the post-cut level at
    +6.27 s at every window after the cut. The second opinion
    cannot help there: it only arbitrates runs that already exist,
    and the envelope produces no run for the post-step region.
    This samples the raw peaks across the song, clusters them by
    lag, and looks for a sustained level that differs from the
    base level by a plausible step amount. The budget is the
    discriminator: a repeat sits tens of seconds away (the
    Believer chorus repeats at -118.98 s and -57.54 s, shifts of
    115 s and 54 s), while a real cut or pad fits the gap budget
    (10.05 s against a 19.61 s budget). Returns (new_level,
    [(centre, z), ...]) for the dense centres after base_end_t at
    which the new level appears in the raw peaks, or None when no
    such level is found. The caller synthesises dense points at
    the new level for those centres, so the existing
    _kept/analyse_curve machinery sees two runs and plans the
    cut or pad; _refine_step then finds the exact transition
    time from the envelope probes."""
    centres = [float(c) for c in np.arange(step_s, song_len - 5, step_s)]
    if len(centres) < SECOND_OPINION_MIN_ALT_SIZE:
        return None
    budget = abs(song_len - video_len) + max(2.0, 0.05 * song_len)
    per_centre = []
    for c in centres:
        peaks = _raw_peaks(video_raw, song_raw, c, SR, DRIFT_MIN_Z, top_n=DRIFT_TOP_N)
        per_centre.append((c, peaks))
    # Cluster all peaks by lag (within the second-opinion tolerance).
    clusters = []
    for c, peaks in per_centre:
        for (o, z) in peaks:
            placed = False
            for cl in clusters:
                lv = sorted(m[0] for m in cl)[len(cl) // 2]
                if abs(o - lv) <= SECOND_OPINION_TOL_S:
                    cl.append((o, z, c))
                    placed = True
                    break
            if not placed:
                clusters.append([(o, z, c)])
    best = None
    best_score = None
    for cl in clusters:
        centres_set = {m[2] for m in cl}
        if len(centres_set) < SECOND_OPINION_MIN_ALT_SIZE:
            continue
        mean_z = sum(m[1] for m in cl) / len(cl)
        if mean_z < SECOND_OPINION_MIN_ALT_Z:
            continue
        lv = sorted(m[0] for m in cl)[len(cl) // 2]
        delta = lv - base_level
        if abs(delta) <= STEP_THRESHOLD_S:
            continue
        if abs(delta) > budget:
            continue
        sc = (len(centres_set), mean_z)
        if best_score is None or sc > best_score:
            best = (lv, cl)
            best_score = sc
    if best is None:
        return None
    lv, best_cl = best
    # Only the post-step span counts: centres after the base run's
    # end, where the new level is the true alignment rather than a
    # repeat that happens to share the lag. The new level must be
    # present at enough of those centres to form a sustained run.
    post = []
    for c in sorted({m[2] for m in best_cl}):
        if c <= base_end_t:
            continue
        zs = [m[1] for m in best_cl if m[2] == c]
        post.append((c, max(zs) if zs else SECOND_OPINION_MIN_ALT_Z))
    if len(post) < DENSE_MIN_RUN:
        return None
    return (float(lv), post)


def dense_measure(song_path, video_path, step_s=DENSE_STEP_S):
    if CHORDS_MODE["on"]:  # 1.23.7: repair --chords
        return _chord_dense([song_path], video_path, step_s)
    if LIVE_MODE["on"]:  # 1.23.5: repair --live
        return _live_onset_dense([song_path], video_path, step_s)
    """Sample the offset densely. Returns a dict with the song/video
    lengths, the global offset/confidence (as in measure), and
    `points`: [(t, offset_s, z)] for every window, plus `trusted`:
    the points whose correlation score clears the threshold."""
    check_ffmpeg()
    vocals_mode = Path(song_path).stem.lower() == "vocals"
    drums_mode = Path(song_path).stem.lower() in ("drums", "drums_1")
    song = decode(song_path)
    video = decode(video_path)
    song_len = len(song) / SR
    video_len = len(video) / SR
    song_raw, video_raw = song, video
    if vocals_mode:
        song = bandpass(song)
        video = bandpass(video)
    # Drums are deliberately NOT band-passed: the kick's low end
    # and the hi-hat's top sit outside the vocals band, and the raw
    # drum transients are already sharp enough to localise well.
    lag, z_global, _z_local = best_lag(video, song)
    if vocals_mode:
        threshold = DENSE_MIN_CONFIDENCE_VOCALS
    elif drums_mode:
        threshold = DENSE_MIN_CONFIDENCE_DRUMS
    else:
        threshold = DENSE_MIN_CONFIDENCE
    centers = [float(t) for t in np.arange(step_s, song_len - step_s + 1, step_s)]
    if len(centers) < DENSE_MIN_TRUSTED:
        centers = [song_len * f for f in (0.25, 0.50, 0.75)]
    song_env, video_env = envelope(song), envelope(video)
    per_centre = []
    for c in centers:
        r = offset_at(video_env, song_env, c, ENV_SR)
        per_centre.append((c, r))
    points = [(float(r[2]), float(r[0]), float(r[1]))
              for (_c, r) in per_centre if r]
    centres_used = [c for (c, r) in per_centre if r]
    # Continuity tracking (1.19.0). The full-range measurement plus
    # the outlier guards (_kept_dense_points: sandwich + budget)
    # decide the levels — that is the known-good 1.18.2 behaviour,
    # and the tracker must never override a confirmed level: a step
    # moves the true level several seconds, and near the old level
    # there is always some secondary peak for a constrained search
    # to lock onto instead (a pad's post-step windows hold a peak
    # 0.2 s from the old level at z 5-7, and it persists). So the
    # tracker only fills gaps: windows whose full-range point was
    # dropped as an outlier, or is missing, get a constrained
    # search near the previous window's offset — the true match
    # there is weak globally, because a far-away repeat outscores
    # it, so the fill is judged on local prominence (rt[3]), not
    # the global score. Windows before the first confirmed point
    # are left alone (nothing to anchor to), and if there is no
    # confirmed run at all there is no fill pass: the folder
    # refuses exactly as it did in 1.18.2. `points` keeps the
    # full-range results for diagnosis; `trusted` is the confirmed
    # levels plus fills, which is what the repair plans and
    # verifies against.
    trusted_full = [p for p in points if p[2] >= threshold]
    kept = _kept_dense_points(trusted_full, song_len, video_len)
    second_opinion_levels = []
    if vocals_mode:
        # Second opinion (1.19.1): the band-passed envelope can lock
        # onto a repeated phrase, so each kept run's level is
        # cross-checked against the raw audio before the tracker
        # commits to it. The corrected points go through _kept
        # again, so an overturned level still has to survive the
        # sandwich and budget guards as a sustained run — and the
        # levels the raw audio vouched for are the only ones the
        # terminal-run budget exemption will ever apply to.
        points, second_opinion_levels = _second_opinion_correct(
            points, centres_used, kept, song_raw, video_raw,
            song_len, video_len, threshold, step_s)
        trusted_full = [p for p in points if p[2] >= threshold]
        kept = _kept_dense_points(trusted_full, song_len, video_len,
                                  second_opinion_levels)
    if vocals_mode and kept:
        # Raw step check (1.22.0): the envelope can miss a step
        # entirely when the song repeats, leaving a single kept
        # run where the raw audio shows two levels. Only then —
        # a single run, so the envelope found no step to plan —
        # sample the raw audio for a second sustained level and,
        # when one is found, synthesise dense points at that level
        # for the post-step centres so _kept and analyse_curve
        # see two runs and plan the cut or pad. The synthesised
        # points carry the raw peak's z, as the second opinion's
        # replacements do; they only affect the plan, and the
        # verification re-measures the real repaired video.
        runs_now = _split_dense_runs(kept)
        if len(runs_now) == 1:
            base_run = runs_now[0]
            found = _raw_step_check(song_raw, video_raw, song_len, video_len,
                                    _run_level(base_run), base_run[-1][0], step_s)
            if found is not None:
                new_level, post = found
                # The fill pass below indexes points by centres_used,
                # so the synthesised points carry their centre with
                # them; both lists are re-sorted together by time.
                paired = list(zip(points, centres_used))
                for (c, z) in post:
                    paired.append(((float(c), float(new_level), float(z)), float(c)))
                paired.sort(key=lambda pc: pc[0][0])
                points = [p for (p, _c) in paired]
                centres_used = [c for (_p, c) in paired]
                trusted_full = [p for p in points if p[2] >= threshold]
                kept = _kept_dense_points(trusted_full, song_len, video_len,
                                          second_opinion_levels)
    trusted = list(kept)
    if len(kept) >= DENSE_MIN_TRUSTED:
        kept_ids = {id(p) for p in kept}
        # Fills only where a confirmed run already anchors them:
        # inside a kept run's span (a window whose full-range
        # point was dropped as an outlier, like a chorus repeat
        # landing inside a true run) or after the last kept run
        # (extending the track into the tail, where the full-range
        # best is a one-off repeat). A window BETWEEN two kept
        # runs is a step region: filling it near the old level
        # would bridge the gap with false points and drag the
        # step time after the real switch — the pad fixture's
        # straddle window did exactly that (step 69.8 s read as
        # 74.7 s). The step refinement reads the gap itself.
        spans = [(r[0][0], r[-1][0]) for r in _split_dense_runs(kept)]
        last_end = spans[-1][1] if spans else None
        prev = None
        filled = []
        for i, p in enumerate(points):
            if id(p) in kept_ids:
                prev = p[1]
                continue
            if prev is None:
                continue
            t = p[0]
            inside = any(lo <= t <= hi for (lo, hi) in spans)
            if not inside and not (last_end is not None and t > last_end):
                continue
            rt = offset_at(video_env, song_env, centres_used[i], ENV_SR,
                           lag_lo=prev - TRACK_HALF_S,
                           lag_hi=prev + TRACK_HALF_S)
            if rt and rt[3] >= TRACK_MIN_Z_LOCAL:
                filled.append((float(rt[2]), float(rt[0]), float(rt[1])))
                prev = float(rt[0])
        trusted = sorted(kept + filled, key=lambda p: p[0])
    return {
        "song": str(song_path), "video": str(video_path),
        "stems": [str(song_path)],
        "vocals_mode": vocals_mode, "drums_mode": drums_mode,
        "song_len": song_len, "video_len": video_len,
        "offset_ms": lag / SR * 1000, "confidence": z_global,
        "threshold": threshold, "points": points, "trusted": trusted,
        "kept": kept,
        "second_opinion_levels": second_opinion_levels,
        # The envelopes are kept for step refinement (analyse_curve);
        # they are numpy arrays, never serialised or cached.
        "_envs": (video_env, song_env),
    }


def dense_measure_stems(song_paths, video_path, step_s=DENSE_STEP_S):
    if CHORDS_MODE["on"]:  # 1.23.7: repair --chords
        return _chord_dense(list(song_paths), video_path, step_s)
    if LIVE_MODE["on"]:  # 1.23.5: repair --live
        return _live_onset_dense(list(song_paths), video_path, step_s)
    """Measure densely against several reference stems (e.g. vocals
    + drums) and combine per window by confidence. The windows sit
    at the same nominal centres for each stem, so each window's
    winner is the stem whose correlation score is highest there; a
    window where the vocals are absent can still be trusted from
    the drums, and vice versa. Returns a dense dict like
    dense_measure, with the global offset, threshold and envelopes
    taken from the stem with the most trusted points (ties go to
    the first stem listed, i.e. vocals).

    Points are grouped by their NOMINAL window centre, not by the
    effective time offset_at reports: the effective time is
    energy-weighted, so the same window's point lands a second or
    two apart for different stems, and grouping by it would leave
    two near-simultaneous points whose tiny offset difference
    looks like an impossibly steep tempo change."""
    results = [dense_measure(p, video_path, step_s) for p in song_paths]
    song_len = results[0]["song_len"]
    centers = [float(t) for t in np.arange(step_s, song_len - step_s + 1, step_s)]
    if len(centers) < DENSE_MIN_TRUSTED:
        centers = [song_len * f for f in (0.25, 0.50, 0.75)]
    best = {}  # nominal centre -> (point, threshold of the stem that won it)
    for res in results:
        for (t, off, z) in res["points"]:
            nc = min(centers, key=lambda c: abs(c - t))
            if nc not in best or z > best[nc][0][2]:
                best[nc] = ((t, off, z), res["threshold"])
    points = [best[nc][0] for nc in sorted(best)]
    # Merged tracking (1.19.0): each stem already tracked its own
    # curve, but a stem can track a false one — the drums lock onto
    # their own repeating loop — and outscore the true stem in a
    # window. So the merge tracks too: prefer a candidate near the
    # previous merged offset, and only fall back to the highest-
    # scoring candidate overall when nothing is near the track (a
    # real step, or the seed window). The track is seeded by the
    # primary stem (vocals when present, the stem with the most
    # trusted points): seeding on a secondary stem would let its
    # false curve poison the whole merge, so windows before the
    # primary's first trusted point are skipped — the plan extends
    # the first run back to the start anyway.
    # Primary is the vocals stem when one is present, not the
    # stem with the most trusted points: a drums stem can rack up
    # more trusted windows precisely by matching its own
    # repeating loop (in Sugar Ray - Every Morning the drums
    # trust 19/19 windows, the vocals 17/19, yet the drums'
    # post-step level is a chorus repeat and the vocals' is the
    # true one). Vocals carry pitch and timbre that tell one
    # chorus from the next; drums mostly carry rhythm, which
    # repeats. Among stems of the same kind the most trusted
    # still wins.
    primary_idx = max(range(len(results)),
                      key=lambda i: (results[i]["vocals_mode"],
                                     len(results[i]["trusted"])))
    # The pool is each stem's tracked points (kept levels plus
    # continuity fills) together with its raw threshold-passing
    # points. A stem's own outlier guards may have dropped a run
    # the other stem confirms — the merge, and the _kept pass
    # downstream, are the places that sort the candidates out —
    # so the merge must see the raw candidates too, as it did
    # before 1.19.0. Without them the merge inherits one stem's
    # drops wholesale (the Romantics drums/vocals split, where
    # each stem alone keeps only part of the drifting run).
    # Each candidate is tagged with whether it is a kept point
    # (a level its stem's own full-range measurement confirmed)
    # or a fill/raw point (speculative): a confirmed level far
    # from the track beats a speculative near match.
    cands = {}
    for si, res in enumerate(results):
        kept_ids = {id(p) for p in res["kept"]}
        seen = set()
        pool_pts = list(res["trusted"])
        pool_pts += [p for p in res["points"] if p[2] >= res["threshold"]]
        for p in pool_pts:
            if id(p) in seen:
                continue
            seen.add(id(p))
            (t, off, z) = p
            nc = min(centers, key=lambda c: abs(c - t))
            cands.setdefault(nc, []).append(
                ((t, off, z), res["threshold"], si, id(p) in kept_ids))
    trusted = []
    prev = None
    seeded = False
    for nc in sorted(cands):
        pool = cands[nc]
        # Candidates are already accepted by their stem's own
        # tracking (tracked peaks on local prominence, full-range
        # ones on the global score), so the merge does not re-check
        # the score here — a tracked point's global z can sit below
        # its stem's threshold even when the match is real, because
        # a far-away repeat outscores it globally.
        if not seeded:
            pool = [ct for ct in pool if ct[2] == primary_idx]
            if not pool:
                continue
            pick = max(pool, key=lambda ct: ct[0][2])
            seeded = True
        else:
            near = [ct for ct in pool
                    if abs(ct[0][1] - prev) <= TRACK_HALF_S]
            prim_near_kept = [ct for ct in near
                              if ct[3] and ct[2] == primary_idx]
            prim_far_kept = [ct for ct in pool
                             if abs(ct[0][1] - prev) > TRACK_HALF_S
                             and ct[3] and ct[2] == primary_idx]
            if prim_far_kept and not prim_near_kept:
                # The primary stem's confirmed level moved, and
                # nothing near the track confirms the old one: the
                # near candidates here are fills or repeats (a
                # secondary stem's drifting tail riding the old
                # level past a real step), while the far candidate
                # is a level the primary's own full-range
                # measurement confirmed. Take the step.
                pick = max(prim_far_kept, key=lambda ct: ct[0][2])
            elif near:
                # Prefer a confirmed near level (primary stem
                # first), then any near candidate.
                near_kept = [ct for ct in near if ct[3]]
                if prim_near_kept:
                    pick = max(prim_near_kept, key=lambda ct: ct[0][2])
                elif near_kept:
                    pick = max(near_kept, key=lambda ct: ct[0][2])
                else:
                    prim = [ct for ct in near if ct[2] == primary_idx]
                    pick = max(prim if prim else near, key=lambda ct: ct[0][2])
            else:
                pick = max(pool, key=lambda ct: ct[0][2])
        trusted.append(pick[0])
        # 1.23.2: only a near pick or a confirmed (kept) level moves
        # the track. When nothing is near and the best candidate is
        # a speculative raw point, it is still recorded (the _kept
        # guards downstream judge it), but the track stays where it
        # was. Before, one such pick (Godsmack's drums matching
        # their own loop 86 s away at ~1:40) became the new track,
        # every later vocals fill near the real level (12.0-12.3 s)
        # then looked "far" and lost, and the last quarter of the
        # song was never planned. A real step is still followed: a
        # kept far level moves the track here, and the primary
        # stem's far-kept rule above takes it first.
        if prev is None or abs(pick[0][1] - prev) <= TRACK_HALF_S or pick[3]:
            prev = pick[0][1]
    primary = max(results, key=lambda r: len(r["trusted"]))
    return {
        "song": primary["song"], "video": primary["video"],
        "stems": [str(p) for p in song_paths],
        "vocals_mode": primary["vocals_mode"], "drums_mode": primary["drums_mode"],
        "song_len": primary["song_len"], "video_len": primary["video_len"],
        "offset_ms": primary["offset_ms"], "confidence": primary["confidence"],
        "threshold": primary["threshold"], "points": points, "trusted": trusted,
        "second_opinion_levels": [lv for r in results
                                  for lv in r.get("second_opinion_levels", [])],
        "_envs": primary["_envs"],
    }


def _fit_line(pts):
    """Least-squares line through [(t, offset)] -> (slope, intercept)."""
    t = np.array([p[0] for p in pts])
    o = np.array([p[1] for p in pts])
    if len(pts) < 2:
        return 0.0, float(o[0]) if len(o) else 0.0
    slope, icpt = np.polyfit(t, o, 1)
    return float(slope), float(icpt)


def _line_max_resid(pts, slope, icpt):
    return max((abs(p[1] - (icpt + slope * p[0])) for p in pts), default=0.0)


def _step_midpoint_crossing(t_lo, t_hi, before_level, after_level, trusted):
    """Step time from the dense trusted points between two runs: find
    where their offsets cross the midpoint between the two levels,
    and step back half the level change. The switch region spans
    the missing (or extra) gap, so the crossing sits half a gap
    after the step itself. Only points whose offset lies between
    the levels (plus a small tolerance) are used — a spurious point
    far outside them, like a repeated phrase at -50 s, is ignored.
    Falls back to the bracket midpoint when no crossing is found
    (too few transitional points, or none straddling the midpoint)."""
    mid_level = (before_level + after_level) / 2.0
    delta = after_level - before_level
    if trusted:
        lo = min(before_level, after_level) - 0.5
        hi = max(before_level, after_level) + 0.5
        pts = sorted((t, o) for (t, o, _z) in trusted
                     if t_lo <= t <= t_hi and lo <= o <= hi)
        # The crossing is only meaningful when there is at least
        # one transitional point inside the bracket; with only the
        # two boundary points the interpolation lands half a gap
        # before the bracket midpoint, which is worse than the
        # bracket midpoint itself.
        if not any(t_lo < t < t_hi for t, _o in pts):
            return (t_lo + t_hi) / 2.0
        for (t0, o0), (t1, o1) in zip(pts, pts[1:]):
            if o0 == mid_level:
                return t0 - abs(delta) / 2.0
            if (o0 - mid_level) * (o1 - mid_level) < 0:
                t_cross = t0 + (t1 - t0) * (mid_level - o0) / (o1 - o0)
                return t_cross - abs(delta) / 2.0
    return (t_lo + t_hi) / 2.0


def _refine_step(song_env, video_env, t_lo, t_hi, before_level, after_level, threshold, trusted=None):
    """Find where the offset switches between two levels, by sliding
    a 5 s window across the bracket and watching which level each
    probe matches. Probes start a little before the bracket (the
    last before-point's window already straddles the step, so a
    probe centred at the bracket's start cannot match cleanly).
    A probe only counts when its offset is near one of the two
    levels (within 0.5 s) — a match far from both is a spurious
    repeated-phrase match, not a switch, and is ignored. The step
    time is the END of the last before-chunk (its centre + half the
    window), not the midpoint of the switch region — for a pad step
    the switch region spans the whole missing gap, so its midpoint
    would land in the middle of the gap, seconds late. The switch
    is the split point that best separates the probes into
    before-then-after. The probes only settle the question when
    both sides are actually heard and the switch is tight: fewer
    than two probes on either side, or a gap over 5 s between the
    last before-probe and the first after-probe, means the probes
    went deaf in the switch region (a quiet bridge or sparse
    vocals there) and the split they pick is where the probes
    stop, not where the content switches — so fall back to the
    dense transitional points' midpoint crossing (or the bracket
    midpoint when there is none). Returns the step song time."""
    win_s = 5.0
    mid_level = (before_level + after_level) / 2.0
    going_up = after_level > before_level
    start = max(0.0, t_lo - 5.0)
    probes = []  # (centre, is_after)
    t = start
    while t <= t_hi + 1e-9:
        r = offset_at(video_env, song_env, t, ENV_SR, win_s=win_s)
        if r and r[1] >= threshold:
            off = float(r[0])
            # Near one of the levels, or a spurious match: ignore
            # offsets far from both.
            if abs(off - before_level) <= 0.5:
                probes.append((t, False))
            elif abs(off - after_level) <= 0.5:
                probes.append((t, True))
        t += 0.5
    if not probes:
        return _step_midpoint_crossing(t_lo, t_hi, before_level, after_level, trusted)
    before_probes = [c for c, a in probes if not a]
    after_probes = [c for c, a in probes if a]
    if len(before_probes) < 2 or len(after_probes) < 2:
        return _step_midpoint_crossing(t_lo, t_hi, before_level, after_level, trusted)
    if after_probes[0] - before_probes[-1] > 5.0:
        return _step_midpoint_crossing(t_lo, t_hi, before_level, after_level, trusted)
    # Best split: the index k maximising (#before in probes[:k] +
    # #after in probes[k:]).
    n = len(probes)
    best_k, best_score = 0, -1
    for k in range(n + 1):
        score = sum(1 for _, a in probes[:k] if not a) + sum(1 for _, a in probes[k:] if a)
        if score > best_score:
            best_k, best_score = k, score
    if best_k == 0:
        return t_lo
    if best_k == n:
        return t_hi
    return probes[best_k - 1][0] + win_s / 2.0


def _short_run_fits_budget(prev_run, run, song_len, video_len):
    """True when a short run's jump from the previous run could be
    a real step. The jump is the gap (pad) or extra video (cut); a
    real gap cannot be larger than the total amount of video that
    is missing or extra (song_len - video_len), plus a tolerance
    for speed drift and measurement noise. A spurious jump — a
    repeated phrase matching tens of seconds away — is far larger
    than the whole duration difference, so it cannot be a real gap
    and the run is dropped as before. This is what lets a genuine
    short run through (a second gap near the end, where only two
    windows fall after it; a third gap at the very end, where only
    one window does) while keeping the Martina protection: there
    the -73 s jump dwarfs the 6 s the video is short, so it still
    does not fit."""
    if not prev_run or not run:
        return False
    prev_level = sum(p[1] for p in prev_run) / len(prev_run)
    level = sum(p[1] for p in run) / len(run)
    jump = abs(level - prev_level)
    missing = abs(song_len - video_len)
    tol = max(2.0, 0.05 * song_len)
    return jump <= missing + tol


def _run_level(run):
    """Median offset of a run's points."""
    offs = sorted(p[1] for p in run)
    return offs[len(offs) // 2]


def _split_dense_runs(pts):
    """Split trusted dense points into runs at jumps over STEP_THRESHOLD_S."""
    runs = [[pts[0]]]
    for a, b in zip(pts, pts[1:]):
        if abs(b[1] - a[1]) > STEP_THRESHOLD_S:
            runs.append([b])
        else:
            runs[-1].append(b)
    return runs


def _sandwich_dropped_runs(runs):
    """Drop a run sandwiched between two runs at (nearly) the same
    level. A repeated phrase can match a whole stretch of windows
    tens of seconds away — a chorus matching the previous chorus —
    and a stretch that long passes DENSE_MIN_RUN, so it looks like
    a real level. But a real level does not return to where it
    started a minute later: the runs either side of the island sit
    at the same offset, while the island is far away from both.
    Only large jumps count (over 5 s): a small island just above
    the step threshold could be a genuine brief edit pair, and
    those are left alone. Repeats until no more island is found,
    so two islands in a row are both dropped."""
    runs = list(runs)
    while len(runs) >= 3:
        dropped = False
        for i in range(1, len(runs) - 1):
            prev_level = _run_level(runs[i - 1])
            mid_level = _run_level(runs[i])
            next_level = _run_level(runs[i + 1])
            jump_in = abs(mid_level - prev_level)
            jump_out = abs(next_level - mid_level)
            neigh = abs(next_level - prev_level)
            # Only when the frame is solid: both flanking runs are
            # established levels (three or more windows each), and
            # the island is shorter than both. A long run framed by
            # two single false points — the Semisonic intro, where
            # a 12-window first level sits between two one-off
            # repeats 10 s apart — is a real level, not an island,
            # and dropping it would lose the whole first section.
            if (len(runs[i - 1]) >= DENSE_MIN_RUN
                    and len(runs[i + 1]) >= DENSE_MIN_RUN
                    and len(runs[i]) < len(runs[i - 1])
                    and len(runs[i]) < len(runs[i + 1])
                    and jump_in > 5.0 and jump_out > 5.0
                    and neigh <= max(2.0, 0.25 * min(jump_in, jump_out))):
                del runs[i]
                dropped = True
                break
        if not dropped:
            break
    return runs


def _kept_dense_points(trusted, song_len, video_len, second_opinion_levels=None):
    """Trusted dense points with false-match runs removed, shared
    by analyse_curve and _dense_spread so the plan and the spread
    see the same measurement. Two guards, applied in order:

    (1) Sandwich: a run between two runs at nearly the same level
    is a repeated-phrase island (see _sandwich_dropped_runs).
    (2) Budget: a run whose jump from the last kept run is larger
    than the whole duration difference (plus tolerance) cannot be
    a real step — a real gap or extra section that big would show
    up in the song/video lengths. Until 1.18.1 this budget test
    only applied to short runs, so a long false island (four or
    more windows agreeing on the wrong chorus) sailed through
    and invented a huge pad or cut. Now it applies to runs of
    any length. A step that only fits because it is later
    compensated by an opposite step (a pad then a cut of the
    same size) is treated the same way: the tool cannot tell
    that pair from a false island, and such a pair is a
    different edit, not a sync repair. One exception (1.19.1):
    the LAST sustained run is exempt from the budget, but only
    when its level is one the raw-audio second opinion introduced
    (second_opinion_levels). Its jump can be compensated by
    content beyond the matched portion — a missing ending or an
    extra outro — which the duration difference cannot see:
    Bizarre Love Triangle steps +25.4 s although the song and
    video are the same length, because the video is missing the
    song's last ~25 s, and the +25.4 s level is one the raw audio
    vouched for. A terminal run at any other level is still a
    repeat until proven otherwise — the Romantics tempo case
    ends on a sustained repeat at -89 s that the budget rightly
    drops. The exemption needs a sustained run (a short terminal
    run keeps the old budget rule) and no sustained run after it,
    so an interior island is still caught by the sandwich rule
    and the budget.

    Short runs keep their old rules on top of the budget: a
    two-point run is kept when its jump fits the budget, and a
    single point only when it is the trailing run and fits."""
    pts = list(trusted)
    if len(pts) < DENSE_MIN_TRUSTED:
        return pts
    for _ in range(2):
        runs = _split_dense_runs(pts)
        if len(runs) == 1:
            break
        sandwiched = _sandwich_dropped_runs(runs)
        if len(sandwiched) < len(runs):
            pts = [p for r in sandwiched for p in r]
            if len(pts) < DENSE_MIN_TRUSTED:
                return pts
            continue
        kept = []
        last_kept = None
        last_sustained = max(
            (i for i, r in enumerate(runs) if len(r) >= DENSE_MIN_RUN),
            default=None)
        first_sustained = min(
            (i for i, r in enumerate(runs) if len(r) >= DENSE_MIN_RUN),
            default=None)
        # Coverage: the video's content ends at a definite
        # song-time (its length, mapped through the alignment).
        # A run that starts past that point can only be a repeat
        # — the video has nothing there to match — so it is
        # dropped, however strongly it scores. This stops a
        # short-edit video (Ain't It Fun: 228 s video, 309 s
        # song) from inventing huge pads for the song's tail,
        # where the duration budget is too inflated by the
        # length difference to catch them. The anchor is the
        # last sustained run's level, the most reliable
        # alignment; a run that starts within coverage is kept
        # even if it runs past it. With no sustained run there
        # is no anchor, and the check is skipped. The check is
        # a keep-condition inside the walk (not a filter on the
        # runs list), so a run dropped for coverage does not
        # promote an earlier run to "trailing".
        coverage_end = None
        if last_sustained is not None:
            coverage_end = video_len - _run_level(runs[last_sustained])
        for i, r in enumerate(runs):
            # A one-point trailing run is exempt from the
            # coverage drop: it is judged by the trailing rule
            # below, which needs the budget and a big jump. The
            # coverage anchor is the last sustained level, which
            # predates a real trailing step, so a hard drop would
            # discard a real trailing level — in Semisonic the
            # third pad's level (-45.0 s, one window at 264.5 s)
            # sits past the coverage computed from the -13.8 s
            # level, and the trailing rule is what keeps it.
            if (coverage_end is not None and r[0][0] > coverage_end
                    and not (len(r) == 1 and r is runs[-1])):
                continue
            if len(r) >= DENSE_MIN_RUN:
                vouched = (
                    second_opinion_levels is not None
                    and i == last_sustained
                    and any(abs(_run_level(r) - lv) <= SECOND_OPINION_TOL_S
                            for lv in second_opinion_levels))
                if (last_kept is None or vouched
                        or _short_run_fits_budget(
                            last_kept, r, song_len, video_len)):
                    kept.append(r)
                    last_kept = r
            elif (len(r) >= 2 and last_kept is not None
                  and _short_run_fits_budget(last_kept, r, song_len,
                                             video_len)):
                kept.append(r)
                last_kept = r
            elif (len(r) >= 2 and last_kept is None
                  and first_sustained is not None
                  and i < first_sustained
                  and _short_run_fits_budget(r, runs[first_sustained],
                                             song_len, video_len)):
                # A short run at the very start has no previous
                # kept run to measure its jump from, so anchor it
                # to the first sustained run instead: the opening
                # level is real when it sits within the duration
                # budget of the main level (a short intro offset,
                # as in Ain't It Fun, where the first ~30 s sit
                # at +0.3 s before the song settles at -8.9 s).
                # A false opening repeat far from the main level
                # still fails the budget and is dropped, as before.
                kept.append(r)
                last_kept = r
            elif (len(r) == 1 and r is runs[-1] and last_kept is not None
                  and _short_run_fits_budget(last_kept, r, song_len,
                                             video_len)):
                # A lone trailing point is weak evidence: one noisy
                # window — a broad peak in a quiet outro can sit a
                # second or two off the true curve — would invent a
                # small pad at the very end. Only a big local jump
                # (a real gap, not measurement noise) earns a step
                # from a single window. A real small trailing step
                # is missed instead: the tail stays that far off
                # rather than gaining a false stall.
                if abs(r[0][1] - last_kept[-1][1]) > 5.0:
                    kept.append(r)
                    last_kept = r
        if len(kept) == len(runs):
            break
        pts = [p for r in kept for p in r]
        if len(pts) < DENSE_MIN_TRUSTED:
            return pts
    return pts


def _correct_transitional_points(plan_runs, steps):
    """A run's trailing points can lean toward the next run's level:
    their 20 s windows already reach across the coming step, so the
    offset is a blend, not the run's level. Left in, they bend the
    run's line fit and the piecewise retime into a kink the song
    does not have — a flat run with a drop at its end is read as a
    tempo change, and the repaired video drifts after the pad.
    Correct those points onto the run's clean trend (fit from the
    points away from the step end), so the times stay put — the run
    spans and step brackets do not move — but the offsets stop
    pulling the fit. Step sizes are then recomputed from the clean
    fits at each step's refined time."""
    for i in range(len(plan_runs) - 1):
        run, nxt = plan_runs[i], plan_runs[i + 1]
        pts = run["points"]
        if len(pts) <= DENSE_MIN_RUN:
            continue
        end_t = pts[-1][0]
        core = [p for p in pts if p[0] <= end_t - WINDOW_S]
        if len(core) < 2:
            continue
        core_sorted = sorted(p[1] for p in core)
        level = core_sorted[len(core_sorted) // 2]
        next_sorted = sorted(p[1] for p in nxt["points"])
        next_level = next_sorted[len(next_sorted) // 2]
        trans = []
        for p in pts:
            if p[0] <= end_t - WINDOW_S:
                continue
            o = p[1]
            if (min(level, next_level) < o < max(level, next_level)
                    and abs(o - level) > 0.1):
                trans.append(p)
        if not trans:
            continue
        keep = [p for p in pts if p not in trans]
        if len(keep) < 2:
            continue
        slope, icpt = _fit_line(keep)
        run["points"] = [(t, icpt + slope * t, z) if (t, o, z) in trans
                         else (t, o, z) for (t, o, z) in pts]
        slope, icpt = _fit_line(run["points"])
        run["slope"], run["intercept"] = slope, icpt
    # Step sizes from the clean fits, at each step's refined time.
    for s in steps:
        t = s["t"]
        before = after = None
        for j in range(len(plan_runs) - 1):
            if plan_runs[j]["points"][-1][0] <= t <= plan_runs[j + 1]["points"][0][0]:
                before, after = plan_runs[j], plan_runs[j + 1]
                break
        if before is None or after is None:
            continue
        delta = _offset_at_run(after, t) - _offset_at_run(before, t)
        if abs(delta) < 0.05:
            continue
        s["delta"] = float(delta)
        s["kind"] = "cut" if delta > 0 else "pad"


def analyse_curve(dense, force=False):
    """Classify a dense measurement into an edit plan.

    Returns a dict with `kind` ("constant", "warp", "steps",
    "mixed", or "refuse"), `runs` (song-time intervals with a line
    fit each), `steps` (refined jumps with kind "cut" or "pad"),
    and `refuse_reason` when kind is "refuse". A step's sign
    decides cut vs pad: the offset is video_time - song_time, so
    extra video material makes the offset jump UP (cut that video
    out), and missing video material makes it jump DOWN (pad the
    gap so the rest lines up). With force=True, a jump too fast for
    a tempo drift becomes a step (cut/pad) instead of a refusal —
    the warning for that is printed here, since this is where the
    call is made; too few trusted windows still refuses even with
    force, and says to try fix instead."""
    trusted = list(dense["trusted"])
    song_len = dense["song_len"]
    plan = {"kind": "refuse", "runs": [], "steps": [], "refuse_reason": None}
    if len(trusted) < DENSE_MIN_TRUSTED:
        # Two ways to get here: the windows never matched (too few
        # points at all), or they matched but were dropped as
        # outliers — the dense measurement's own outlier guards
        # already discarded them, so there is no curve to repair.
        # Say which, since the fix differs (a bad match wants a
        # different video; dropped outliers want 'fix' instead).
        if len(dense["points"]) >= DENSE_MIN_TRUSTED:
            plan["refuse_reason"] = ("too few trusted windows left after dropping outliers; "
                                     "the video and song do not correspond closely enough to repair. "
                                     "Try 'fix' instead — a single retime from the standard measurement "
                                     "may still work")
        else:
            plan["refuse_reason"] = (f"only {len(trusted)} of {len(dense['points'])} dense windows "
                                     f"matched well enough to trust (need {DENSE_MIN_TRUSTED}); "
                                     f"the video and song do not correspond closely enough to repair. "
                                     f"Try 'fix' instead — a single retime from the standard measurement "
                                     f"may still work")
        return plan
    # Split at jumps between adjacent trusted points. A run shorter
    # than DENSE_MIN_RUN is an outlier, not a sustained level: drop
    # it and re-split, so a couple of windows that happen to agree
    # cannot invent a step (and a pad or cut) on their own. But a
    # short run of two points is kept when its jump from the
    # previous kept run fits the gap budget — a real level that is
    # just brief, e.g. a second gap near the end of the song where
    # only two windows fall after it. The same applies to a
    # single-point run, but only when it is the last (trailing) run:
    # a short final level at the very end of the song can have just
    # one window after it, and a lone point in the middle is far
    # more likely to be a false match than a level. Long runs get
    # the same treatment now (see _kept_dense_points): a repeated
    # phrase can hold a false level for many windows, so length
    # alone does not make a run real.
    pts = _kept_dense_points(trusted, song_len, dense["video_len"],
                             dense.get("second_opinion_levels"))
    if len(pts) < DENSE_MIN_TRUSTED:
        plan["refuse_reason"] = ("too few trusted windows left after dropping outliers; "
                                 "the video and song do not correspond closely enough to repair. "
                                 "Try 'fix' instead — a single retime from the standard measurement "
                                 "may still work")
        return plan
    # 1.23.2: a separate level (run) made only of speculative points
    # — continuity fills accepted on local prominence, none of which
    # clears the global threshold — cannot create a step on its own.
    # Such a run is dropped and the curve is bridged across it from
    # the confirmed runs on either side (a warp when the bridge is a
    # plausible drift, as on a live video). Before, two weak fills
    # on Godsmack (global z 1.2 and 2.7) dipped 1.4 s and planned a
    # pad then a cut around 1:49-2:13 where the band was only
    # drifting. A run with at least one point over the threshold is
    # kept exactly as before.
    _runs0 = _split_dense_runs(pts)
    if len(_runs0) > 1:
        _strong = [r for r in _runs0 if max(p[2] for p in r) >= dense["threshold"]]
        if _strong and len(_strong) < len(_runs0):
            pts = [p for r in _strong for p in r]
    runs = _split_dense_runs(pts)
    # Every run must be usable: a run needs at least DENSE_MIN_RUN
    # points for a slope (a shorter run is not a sustained level and
    # was dropped above); a single point's offset is taken as flat.
    # A run whose points do not fit a line is a curve, not a jump —
    # that is warp territory, handled per interval below.
    plan_runs = []
    for run in runs:
        slope, icpt = _fit_line(run)
        plan_runs.append({"points": run, "slope": slope, "intercept": icpt})
    # Steps live between runs. Refine each one's song time with the
    # sliding probe (using the dense envelopes already in the
    # measurement), and take its size from the runs' levels there.
    steps = []
    for i in range(len(plan_runs) - 1):
        before, after = plan_runs[i], plan_runs[i + 1]
        t_lo = before["points"][-1][0]
        t_hi = after["points"][0][0]
        # Levels from the runs' line fits at the boundary.
        t_mid = (t_lo + t_hi) / 2.0
        before_level = before["intercept"] + before["slope"] * t_mid
        after_level = after["intercept"] + after["slope"] * t_mid
        delta = after_level - before_level
        if abs(delta) <= STEP_THRESHOLD_S:
            continue
        t_step = t_mid
        envs = dense.get("_envs")
        if envs is not None:
            # _envs is (video_env, song_env); _refine_step takes
            # (song_env, video_env).
            t_step = _refine_step(envs[1], envs[0], t_lo, t_hi,
                                  before_level, after_level, dense["threshold"],
                                  trusted)
        steps.append({"t": float(t_step), "delta": float(delta),
                      "kind": "cut" if delta > 0 else "pad"})
    plan["steps"] = steps
    plan["runs"] = plan_runs
    # Whole-curve line fit: if one line fits everything, this is a
    # plain constant speed difference (fix territory).
    slope, icpt = _fit_line(trusted)
    if not steps and _line_max_resid(trusted, slope, icpt) <= INLIER_TOL_S:
        plan["kind"] = "constant"
        plan["slope"] = slope
        plan["intercept"] = icpt
        return plan
    # Per-interval slopes must stay within the warp bound, or the
    # curve is not a plausible tempo drift. This is checked over the
    # points the plan is actually built from (pts, after the
    # outlier drop), so a jump to or from a dropped outlier cannot
    # refuse a plan that does not use it. The slope is judged
    # between points two apart (~20 s baseline), not adjacent
    # pairs: a single noisy window can sit ~0.5 s off the true
    # alignment — the envelope peaks are broad, so the argmax
    # wanders — and one steep adjacent pair would refuse an
    # otherwise good warp, while a real sustained tempo change
    # still shows up over the longer baseline. Steps (over 1 s
    # jumps) are still judged on the raw values, so the longer
    # baseline cannot hide a cut.
    forced_bounds = []
    for i in range(len(pts) - 2):
        a, b = pts[i], pts[i + 2]
        if abs(b[1] - a[1]) > STEP_THRESHOLD_S:
            continue  # already handled as a step above
        if abs(b[1] - a[1]) / max(b[0] - a[0], 1e-9) > _warp_max():
            # A change bigger than the warp bound over ~20 s is a
            # step the splitter missed (the points are far apart in
            # time); without --force it is a refusal rather than
            # warping at an implausible speed. With --force it
            # becomes a step (cut/pad) instead, split at the
            # steeper of the two adjacent pairs inside the window.
            if not force:
                plan["kind"] = "refuse"
                plan["refuse_reason"] = (f"the offset changes by {(b[1] - a[1]) * 1000:.0f} ms over "
                                         f"{b[0] - a[0]:.0f} s near {b[0]:.0f} s — too fast for a tempo drift; "
                                         f"the video and song do not line up well enough to repair")
                return plan
            j = i + 1
            if abs(pts[i + 2][1] - pts[i + 1][1]) < abs(pts[i + 1][1] - pts[i][1]):
                j = i
            forced_bounds.append((pts[j][0], pts[j + 1][0]))
            print(f"  --force: the offset changes by {(b[1] - a[1]) * 1000:.0f} ms over "
                  f"{b[0] - a[0]:.0f} s near {b[0]:.0f} s — too fast for a tempo drift, so it is "
                  f"being treated as an edit point (cut/pad). This may be wrong if the match "
                  f"is a false one; check the result.")
    if forced_bounds:
        # Re-split the runs at the forced boundaries and rebuild the
        # steps, so each too-fast jump becomes a cut/pad step. A
        # forced step is recorded even when its level difference is
        # below the step threshold (that is what makes it a step);
        # a forced step smaller than the piece granularity (0.05 s)
        # is not a real edit and is skipped.
        runs = [[pts[0]]]
        for a, b in zip(pts, pts[1:]):
            if abs(b[1] - a[1]) > STEP_THRESHOLD_S or (a[0], b[0]) in forced_bounds:
                runs.append([b])
            else:
                runs[-1].append(b)
        plan_runs = []
        for run in runs:
            slope, icpt = _fit_line(run)
            plan_runs.append({"points": run, "slope": slope, "intercept": icpt})
        steps = []
        for i in range(len(plan_runs) - 1):
            before, after = plan_runs[i], plan_runs[i + 1]
            t_lo = before["points"][-1][0]
            t_hi = after["points"][0][0]
            t_mid = (t_lo + t_hi) / 2.0
            before_level = before["intercept"] + before["slope"] * t_mid
            after_level = after["intercept"] + after["slope"] * t_mid
            delta = after_level - before_level
            is_forced = (t_lo, t_hi) in forced_bounds
            if abs(delta) <= STEP_THRESHOLD_S and not is_forced:
                continue
            if abs(delta) < 0.05:
                continue
            t_step = t_mid
            envs = dense.get("_envs")
            if envs is not None:
                t_step = _refine_step(envs[1], envs[0], t_lo, t_hi,
                                      before_level, after_level, dense["threshold"],
                                      trusted)
            steps.append({"t": float(t_step), "delta": float(delta),
                          "kind": "cut" if delta > 0 else "pad"})
        plan["steps"] = steps
        plan["runs"] = plan_runs
    _correct_transitional_points(plan["runs"], plan["steps"])
    plan["kind"] = "mixed" if steps else "warp"
    return plan


def _offset_at_run(run, t):
    """Offset at song time t inside one run: linear interpolation
    between the run's trusted points, or an extrapolation outside
    them. Outside, the run's whole-curve line fit is a poor guide
    when the curve bends — on a live song it can sit ~1 s off the
    nearest point, which bends the lead-in/outro pieces and the
    Audacity initial level. So extrapolate from the nearest point
    with the median slope of the nearest three point-to-point
    segments instead (the median shrugs off one noisy end point)."""
    pts = run["points"]
    if pts[0][0] < t < pts[-1][0]:
        for (t0, o0, _), (t1, o1, _) in zip(pts, pts[1:]):
            if t0 <= t <= t1:
                if t1 == t0:
                    return o0
                return o0 + (o1 - o0) * (t - t0) / (t1 - t0)
    if t <= pts[0][0]:
        anchor = pts[0]
        segs = [(pts[i + 1][1] - pts[i][1]) / max(pts[i + 1][0] - pts[i][0], 1e-9)
                for i in range(min(3, len(pts) - 1))]
    else:
        anchor = pts[-1]
        segs = [(pts[i][1] - pts[i - 1][1]) / max(pts[i][0] - pts[i - 1][0], 1e-9)
                for i in range(max(1, len(pts) - 3), len(pts))]
    slope = sorted(segs)[len(segs) // 2] if segs else run["slope"]
    wm = ANCHOR_WARP_MAX if run.get("anchored") else _warp_max()   # 1.27.3: anchored runs keep their speed
    slope = max(-wm, min(wm, slope))
    return anchor[1] + slope * (t - anchor[0])


def plan_pieces(plan, dense):
    """Turn a classified plan into an assembly list: content pieces
    (song interval + video interval + retime slope) and pad pieces
    (song interval + freeze/black), in song-time order, covering
    [0, song_len]. A cut step needs no piece — the extra video is
    simply never included. A pad step becomes a pad piece over the
    gap. The first/last pieces are extended to 0 / song_len; where
    the video does not cover the song (it starts late or runs out
    early) a pad piece fills the difference."""
    song_len, video_len = dense["song_len"], dense["video_len"]
    # A constant speed difference is one retime of the whole video
    # (exactly what fix does), not a set of per-interval pieces.
    if plan["kind"] == "constant":
        return [{"kind": "content", "t0": 0.0, "t1": song_len,
                 "slope": plan["slope"], "v0": 0.0, "v1": video_len}]
    runs, steps = plan["runs"], plan["steps"]
    # 1.23.2: runs that no step separates are one curve. analyse_curve
    # splits runs at any >1 s jump between neighbouring points, but
    # only records a step when the runs' line fits differ by >1 s at
    # the boundary, so a slow drift with a gap in the middle (a live
    # video) leaves two runs and no step. Each segment between steps
    # was then built from the single run owning its midpoint and
    # extrapolated over the other run: Godsmack's 12.0-12.3 s tail
    # was ignored and the plan ran a straight line to 11.45 s. Join
    # such runs so the pieces follow every confirmed point.
    if len(runs) > 1:
        joined = [runs[0]]
        for run in runs[1:]:
            lo = joined[-1]["points"][-1][0]
            hi = run["points"][0][0]
            if any(lo <= s["t"] <= hi for s in steps):
                joined.append(run)
            else:
                pts_j = list(joined[-1]["points"]) + list(run["points"])
                sl, ic = _fit_line(pts_j)
                joined[-1] = {"points": pts_j, "slope": sl, "intercept": ic, "anchored": joined[-1].get("anchored")}
        runs = joined
    # Segment boundaries in song time. Each step contributes its
    # time; a pad step also contributes the end of its gap.
    bounds = [0.0]
    pad_spans = []
    for s in steps:
        bounds.append(s["t"])
        if s["kind"] == "pad":
            bounds.append(s["t"] + abs(s["delta"]))
            pad_spans.append((s["t"], s["t"] + abs(s["delta"])))
    bounds.append(song_len)
    bounds = sorted(set(bounds))
    # Which run owns a song time (runs are in order, separated by steps).
    def run_for(t):
        # The run whose trusted span contains t, else the nearest run.
        for i, run in enumerate(runs):
            pts = run["points"]
            if pts[0][0] <= t <= pts[-1][0]:
                return run
        # Outside every span: before the first run / after the last.
        if t < runs[0]["points"][0][0]:
            return runs[0]
        return runs[-1]
    pieces = []
    for a, b in zip(bounds, bounds[1:]):
        if b - a < 0.05:
            continue
        if any(pa <= a + 1e-9 and b <= pb + 1e-9 for pa, pb in pad_spans):
            pieces.append({"kind": "pad", "t0": a, "t1": b})
            continue
        run = run_for((a + b) / 2.0)
        # Subdivide at the run's trusted points inside [a, b], then
        # merge adjacent intervals with near-equal slopes.
        cuts = [a] + [p[0] for p in run["points"] if a < p[0] < b] + [b]
        intervals = []
        for x, y in zip(cuts, cuts[1:]):
            if y - x < 0.05:
                continue
            slope = (_offset_at_run(run, y) - _offset_at_run(run, x)) / (y - x)
            intervals.append([x, y, slope])
        if not intervals:
            slope = run["slope"]
            intervals = [[a, b, slope]]
        # Smooth the slopes (3-point moving average) so measurement
        # noise does not fragment the video into tiny pieces.
        if len(intervals) >= 3 and not plan.get("anchors"):   # 1.27.3: anchored slopes are exact already
            ss = [iv[2] for iv in intervals]
            sm = [ss[0]] + [(ss[i - 1] + ss[i] + ss[i + 1]) / 3.0 for i in range(1, len(ss) - 1)] + [ss[-1]]
            for iv, s in zip(intervals, sm):
                iv[2] = s
        merged = [intervals[0]]
        anc_t = plan.get("anchors") or []
        for iv in intervals[1:]:
            at_anchor = any(abs(iv[0] - a) < 1e-3 for a in anc_t)   # 1.27.2: keep anchors exact
            if abs(iv[2] - merged[-1][2]) <= MERGE_SLOPE_TOL and not at_anchor:
                merged[-1][1] = iv[1]
                # Recompute the merged slope from its endpoints so
                # the video interval stays exact.
                merged[-1][2] = (_offset_at_run(run, merged[-1][1]) - _offset_at_run(run, merged[-1][0])) / (merged[-1][1] - merged[-1][0])
            else:
                merged.append(list(iv))
        for x, y, slope in merged:
            # 1.23.1: the 3-point smoothing above is only for choosing
            # where to merge. The encoded slope must come from the
            # piece's own end points, or its song-time length
            # ((v1 - v0) / (1 + slope)) is off and the error adds up
            # along the video (11 ms on one Alice Cooper piece).
            slope = (_offset_at_run(run, y) - _offset_at_run(run, x)) / (y - x)
            wm = ANCHOR_WARP_MAX if plan.get("anchors") else _warp_max()
            slope = max(-wm, min(wm, slope))
            pieces.append({"kind": "content", "t0": x, "t1": y, "slope": slope,
                           "v0": x + _offset_at_run(run, x),
                           "v1": y + _offset_at_run(run, y)})
    # Start/end coverage (the video starting late or running out
    # early) is handled by _assemble, which sees the pieces' video
    # bounds and pads the difference; lead-in/outro video beyond
    # the song is simply not included.
    return pieces


STREAM_LEN_TOL_S = 0.5  # 1.23.1: max picture/audio length difference in a built video
REPAIR_INI_AGREE_MS = 50.0  # 1.23.2: after a repair swap, the standard re-measure must
                            # agree with the dense verification median within this
                            # (the audit "ok" tolerance), or the dense median is written


def _stream_durations(video):
    """(video stream seconds, audio stream seconds) via ffprobe, either
    None when it cannot be read."""
    out = {"video": None, "audio": None}
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
             "-of", "json", str(video)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        for s in (json.loads(probe.stdout or "{}").get("streams") or []):
            kind = s.get("codec_type")
            if kind in out and out[kind] is None and s.get("duration") not in (None, "N/A"):
                out[kind] = float(s["duration"])
    except Exception:
        pass
    return out["video"], out["audio"]


def _probe_video_info(video):
    """(fps, audio sample rate, duration) for a video, via ffprobe."""
    fps, rate, dur = 30.0, 44100, None
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0",
             "-show_entries", "stream=r_frame_rate",
             "-show_entries", "format=duration", "-of", "json", str(video)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        data = json.loads(probe.stdout or "{}")
        streams = data.get("streams") or []
        if streams:
            num, den = streams[0].get("r_frame_rate", "30/1").split("/")
            if float(den):
                fps = float(num) / float(den)
        dur = float((data.get("format") or {}).get("duration") or 0) or None
    except Exception:
        pass
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=sample_rate", "-of", "csv=p=0", str(video)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        rate = int((probe.stdout or "44100").strip().splitlines()[0])
    except Exception:
        pass
    return fps, rate, dur


# 1.25.0 / 1.26.0: every re-encode of a song video (repair / fix / cut / pad pieces, retime, animated
# art) uses a compact codec. 1.26.0 default AV1 (SVT-AV1 CRF 32, preset 6, CPU; the same picture quality
# as x265 CRF 24, about 10 % smaller and faster to encode); --codec h265 = x265 CRF 24 (1.25.0);
# --codec h264 = H.264 CRF 18 (before 1.25.0). Also YARG_SYNC_VIDEO_CODEC. A keyframe at least every
# 3 s. A source of 360p or less stays H.264 (AV1 / H.265 do not make those smaller). Previews stay H.264
# (browsers). Stream copies (trim, concat, strip-audio) keep whatever codec the video has.
# The video type chosen in the settings decides when nothing else is given.
VIDEO_CODEC = (os.environ.get("YARG_SYNC_VIDEO_CODEC") or cfg.video_type()).strip().lower()
_VENC_HEIGHT = {}


def _piece_ext():
    """Repair pieces and pads carry PCM audio: .mov holds that with H.264 / H.265, but not AV1;
    .mp4 holds AV1 with PCM (ffmpeg 7+)."""
    return ".mp4" if VIDEO_CODEC == "av1" else ".mov"


def _venc(video=None):
    use265 = VIDEO_CODEC in ("h265", "hevc", "x265", "av1")
    if use265 and video is not None:
        key = str(video)
        if key not in _VENC_HEIGHT:
            try:
                _VENC_HEIGHT[key] = int(str(_video_size(video)).split("x")[1])
            except Exception:
                _VENC_HEIGHT[key] = None
        h = _VENC_HEIGHT[key]
        if h is not None and h <= 360:
            use265 = False
    if use265 and VIDEO_CODEC == "av1":
        return ["-c:v", "libsvtav1", "-preset", "6", "-crf", "32", "-g", "90", "-pix_fmt", "yuv420p"]
    if use265:
        return ["-c:v", "libx265", "-crf", "24", "-preset", "medium",
                "-x265-params", "log-level=error:keyint=90:min-keyint=30", "-tag:v", "hvc1", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-crf", "18", "-preset", "medium"]


# 1.27.14: progress for the GUI's animations, only when the GUI asks for it (YARG_ANIM=1): extra "ANIM:{json}" lines;
# nothing else changes (the same commands, files and messages), and with YARG_ANIM unset nothing is printed at all
ANIM = os.environ.get("YARG_ANIM") == "1"
_ANIM_ENC = {"base": 0.0, "span": 0.0}


def _anim(kind, **kw):
    if ANIM:
        print("ANIM:" + json.dumps(dict(kw, kind=kind), default=float), flush=True)


def _ff_run(cmd, dur=None):
    """subprocess.run(cmd, capture_output=True, ...) as before; with YARG_ANIM=1 and a known length, ffmpeg also
    reports its progress (-progress, read here; the encode itself is unchanged)."""
    if not ANIM or not dur:
        return subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, stdin=subprocess.DEVNULL,
                                encoding="utf-8", errors="replace")
        last = 0.0
        for line in proc.stdout:
            if line.startswith("out_time_us="):
                try:
                    k = min(1.0, max(0.0, int(line.split("=", 1)[1]) / 1e6 / float(dur)))
                except ValueError:
                    continue
                if k - last >= 0.04:
                    last = k
                    _anim("encode", frac=round(_ANIM_ENC["base"] + _ANIM_ENC["span"] * k, 4))
        proc.wait()
        err.seek(0)
        msg = err.read()
    return subprocess.CompletedProcess(cmd, proc.returncode, "", msg)


def _nframes(seconds, fps):
    """1.27.3: the exact frame count of a piece (its length is already on the frame grid, see _grid)."""
    return max(1, int(round(float(seconds) * float(fps))))


def _encode_piece(video, v0, v1, slope, out, fps, rate,
                  fade_in=None, fade_out=None, blend=False):
    """Cut [v0, v1] from the video and retime it by slope (0 = as-is),
    encoded uniformly so the pieces concat cleanly. `fade_in` /
    `fade_out` are (cover_path, fade_seconds) tuples, or None: when
    given, the piece crossfades with the cover over the first
    (fade_in) and/or last (fade_out) seconds — the video is in motion
    during the fade, instead of freezing on a still at the pad
    boundary. The piece duration is unchanged; the fade lives inside
    it, so nothing is duplicated and the total length is preserved.
    The pad next to it is then just the cover hold (see _encode_pad)."""
    setpts = 1.0 / (1.0 + slope)
    atempo = 1.0 + slope
    if not (0.5 <= atempo <= 2.0):
        die(f"Speed change {atempo:.3f}x is outside the safe atempo range; refusing.")
    dur = (v1 - v0) / (1.0 + slope)  # song-time duration of the piece
    size = _video_size(video)
    w, h = size.split("x")
    if fade_in is None and fade_out is None:
        cmd = ["ffmpeg", "-v", "error", "-y",
               "-ss", f"{max(v0, 0.0):.3f}", "-to", f"{max(v1, 0.0):.3f}", "-i", str(video),
               # 1.27.13: slow motion inside a slow-motion gap blends neighbouring frames instead of repeating them
               "-vf", f"setpts=PTS*{setpts:.6f}" + (f",minterpolate=fps={fps:.6f}:mi_mode=blend" if blend else ""),
               "-af", f"atempo={atempo:.6f}",
               # 1.23.1: cap the output at the piece's song-time
               # length. With a near-zero input -ss (a first piece
               # starting at v0 ~0.03 s, before the first video
               # timestamp), ffmpeg 9.1 ignored the input -to for the
               # video stream and encoded the WHOLE video into the
               # piece while the audio stopped correctly (Alice
               # Cooper: a 280 s video became 421 s). The verification
               # only measures audio, so the broken video was swapped
               # in. The fade path below already had -t.
               "-t", f"{dur:.6f}", "-frames:v", str(_nframes(dur, fps)),
               "-r", f"{fps:.3f}", *_venc(video),
               "-c:a", "pcm_s16le", "-ar", str(rate),
               "-movflags", "+faststart", str(out)]
        p = _ff_run(cmd, dur)
        if p.returncode != 0:
            die(f"ffmpeg piece encode failed:\n{p.stderr}")
        return
    # Fades: the retimed video crossfades with the cover at the
    # start and/or end. Each fade uses its own looped cover input
    # (a filter input can only be consumed once, so one cover file
    # cannot feed both xfades without a split).
    inputs = ["-ss", f"{max(v0, 0.0):.3f}", "-to", f"{max(v1, 0.0):.3f}", "-i", str(video)]
    filt_parts = [f"[0:V]setpts=PTS*{setpts:.6f},fps={fps:.3f},format=yuv420p,setsar=1,settb=AVTB[v]"]
    n_in = 1
    if fade_in is not None:
        inputs += ["-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(fade_in[0])]
        filt_parts.append(f"[{n_in}:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
                          f"crop={w}:{h},format=yuv420p,setsar=1,settb=AVTB[c_in]")
        n_in += 1
    if fade_out is not None:
        inputs += ["-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(fade_out[0])]
        filt_parts.append(f"[{n_in}:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
                          f"crop={w}:{h},format=yuv420p,setsar=1,settb=AVTB[c_out]")
        n_in += 1
    cur = "[v]"
    if fade_in is not None:
        f = max(float(fade_in[1]), 0.0)
        filt_parts.append(f"[c_in]{cur}xfade=transition=fade:duration={f:.3f}:offset=0[x1]")
        cur = "[x1]"
    if fade_out is not None:
        f = max(float(fade_out[1]), 0.0)
        filt_parts.append(f"{cur}[c_out]xfade=transition=fade:duration={f:.3f}:offset={max(dur - f, 0.0):.3f}[x2]")
        cur = "[x2]"
    filt_parts.append(f"{cur}format=yuv420p[out]")
    filt = ";".join(filt_parts)
    cmd = ["ffmpeg", "-v", "error", "-y"] + inputs + [
        "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
        "-filter_complex", filt,
        "-map", "[out]", "-map", "0:a",
        "-af", f"atempo={atempo:.6f}",
        "-t", f"{dur:.6f}", "-frames:v", str(_nframes(dur, fps)), "-r", f"{fps:.3f}",
        *_venc(video),
        "-c:a", "pcm_s16le", "-ar", str(rate),
        "-movflags", "+faststart", "-shortest", str(out)]
    p = _ff_run(cmd, dur)
    if p.returncode != 0:
        die(f"ffmpeg piece encode failed:\n{p.stderr}")
def _pad_frame(video, t, out):
    """Extract one frame at video time t to a PNG. Returns False
    (and leaves no file) when t is None or the extract fails, so
    the caller can fall back to black for that end."""
    if t is None:
        return False
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-ss", f"{max(t, 0.0):.3f}", "-i", str(video),
           "-frames:v", "1", str(out)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return p.returncode == 0 and Path(out).is_file()


def _pad_black_frame(out, size, fps):
    """A one-frame black PNG of the video's size, for pad ends with
    no surrounding video. Reused if it already exists."""
    if Path(out).is_file():
        return
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", f"color=c=black:s={size}:r={fps:.3f}:d=1",
           "-frames:v", "1", str(out)]
    subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)


def _encode_pad(video, v_frame, duration, out, fps, rate, mode, cover=None, frame_end=None,
                fade_in_moving=False, fade_out_moving=False):
    """A pad piece: `duration` seconds of the frame at video time
    v_frame held still (freeze), or black. In cover mode the pad
    fades from the frame at v_frame (None = black, for a pad at the
    very start) to the album cover, holds it, then fades to the
    frame at frame_end (None = black, for a pad at the very end) —
    so the concat join lands on the same still on both sides and
    reads as a seamless fade into the moving video. Silent audio,
    so the piece's length is exact and it concats with the rest.
    Cover mode falls back to freeze for pads under 1.5 s (too short
    for an interlude to read) or when the cover is missing.
    When a fade is marked moving (fade_in_moving / fade_out_moving),
    the neighbouring content piece crossfades with the cover over
    that fade instead — the video is in motion during the fade, not
    frozen on a still — so the pad clip skips that side's fade and
    starts/ends on pure cover. The pad clip is always `duration`
    seconds; the moving fades live inside the content pieces."""
    tmpdir = Path(out).parent
    frame = tmpdir / f"pad_frame_{os.getpid()}.png"
    black_png = tmpdir / f"pad_black_{os.getpid()}.png"
    start_png = tmpdir / f"pad_start_{os.getpid()}.png"
    end_png = tmpdir / f"pad_end_{os.getpid()}.png"
    # The frame a freeze fallback holds: the surrounding frame when
    # there is one, else the other end's frame, else the first frame.
    freeze_frame = v_frame if v_frame is not None else (frame_end if frame_end is not None else 0.0)
    if mode == "cover" and ((cover is None or not Path(cover).is_file()) or duration < 1.5):
        if duration < 1.5 and cover is not None and Path(cover).is_file():
            print(f"  pad {duration:.1f} s is too short for a cover interlude; freezing instead.")
        mode = "freeze"
        v_frame = freeze_frame
    try:
        if mode == "cover":
            fade = min(1.0, duration / 3.0)
            # The cover hold is what is left of the pad once the
            # fades that live inside this clip are taken out. A
            # moving fade lives in the neighbouring content piece,
            # not here, so it takes nothing from the hold.
            hold = duration
            if not fade_in_moving:
                hold -= fade
            if not fade_out_moving:
                hold -= fade
            if hold < 0.05:
                # Too short for the fades that belong in this clip.
                mode = "freeze"
                v_frame = freeze_frame
            else:
                size = _video_size(video)
                w, h = size.split("x")
                _pad_black_frame(black_png, size, fps)
                # Start/end stills, only for the sides whose fade
                # lives in this clip. A frame that fails to extract
                # falls back to black for that end.
                if not fade_in_moving:
                    if not _pad_frame(video, v_frame, start_png):
                        start_png = black_png
                if not fade_out_moving:
                    if not _pad_frame(video, frame_end, end_png):
                        end_png = black_png
                if fade_in_moving and fade_out_moving:
                    # Both fades live in the neighbours: the pad is
                    # just the cover, held for the whole duration.
                    # Scaled to the video size like the other cover
                    # paths, so the concat pieces all match.
                    cmd = ["ffmpeg", "-v", "error", "-y",
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(cover),
                           "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                           "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=yuv420p",
                           "-t", f"{duration:.6f}", "-frames:v", str(_nframes(duration, fps)), "-r", f"{fps:.3f}",
                           *_venc(video),
                           "-c:a", "pcm_s16le", "-ar", str(rate),
                           "-movflags", "+faststart", "-shortest", str(out)]
                    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    if p.returncode != 0:
                        die(f"ffmpeg pad encode failed:\n{p.stderr}")
                    return
                if fade_in_moving:
                    # Fade-out only: pure cover, then fade to the end still.
                    filt = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=yuv420p,setsar=1[c];"
                            f"[1:v]format=yuv420p,setsar=1[e];"
                            f"[c][e]xfade=transition=fade:duration={fade:.3f}:offset={duration - fade:.3f}[out]")
                    cmd = ["ffmpeg", "-v", "error", "-y",
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(cover),
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(end_png),
                           "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                           "-filter_complex", filt,
                           "-map", "[out]", "-map", "2:a",
                           "-t", f"{duration:.6f}", "-frames:v", str(_nframes(duration, fps)), "-r", f"{fps:.3f}",
                           *_venc(video),
                           "-c:a", "pcm_s16le", "-ar", str(rate),
                           "-movflags", "+faststart", "-shortest", str(out)]
                    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    if p.returncode != 0:
                        die(f"ffmpeg pad encode failed:\n{p.stderr}")
                    return
                if fade_out_moving:
                    # Fade-in only: fade from the start still to the cover, then hold it.
                    filt = (f"[0:v]format=yuv420p,setsar=1[s];"
                            f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=yuv420p,setsar=1[c];"
                            f"[s][c]xfade=transition=fade:duration={fade:.3f}:offset=0[out]")
                    cmd = ["ffmpeg", "-v", "error", "-y",
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(start_png),
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(cover),
                           "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                           "-filter_complex", filt,
                           "-map", "[out]", "-map", "2:a",
                           "-t", f"{duration:.6f}", "-frames:v", str(_nframes(duration, fps)), "-r", f"{fps:.3f}",
                           *_venc(video),
                           "-c:a", "pcm_s16le", "-ar", str(rate),
                           "-movflags", "+faststart", "-shortest", str(out)]
                    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    if p.returncode != 0:
                        die(f"ffmpeg pad encode failed:\n{p.stderr}")
                    return
                # Neither fade is moving: the original two-xfade clip.
                if start_png.is_file() and end_png.is_file():
                    filt = (f"[0:v]format=yuv420p,setsar=1[s];"
                            f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=yuv420p,setsar=1[c];"
                            f"[2:v]format=yuv420p,setsar=1[e];"
                            f"[s][c]xfade=transition=fade:duration={fade:.3f}:offset=0[x1];"
                            f"[x1][e]xfade=transition=fade:duration={fade:.3f}:offset={duration - fade:.3f}[x2];"
                            f"[x2]format=yuv420p[out]")
                    cmd = ["ffmpeg", "-v", "error", "-y",
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(start_png),
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(cover),
                           "-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(end_png),
                           "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                           "-filter_complex", filt,
                           "-map", "[out]", "-map", "3:a",
                           "-t", f"{duration:.6f}", "-frames:v", str(_nframes(duration, fps)), "-r", f"{fps:.3f}",
                           *_venc(video),
                           "-c:a", "pcm_s16le", "-ar", str(rate),
                           "-movflags", "+faststart", "-shortest", str(out)]
                    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    if p.returncode != 0:
                        die(f"ffmpeg pad encode failed:\n{p.stderr}")
                    return
                # A still is missing (the black frame itself failed);
                # fall through to freeze.
                mode = "freeze"
                v_frame = freeze_frame
        if v_frame is None:
            # A pad with no previous content (a start pad, or a pad
            # that is the first piece) in freeze/black mode: hold
            # the frame the pad fades to — the first frame of the
            # content that follows — as the old code did. (None only
            # means "black" inside the cover branch above.)
            v_frame = freeze_frame
        cmd = ["ffmpeg", "-v", "error", "-y",
               "-ss", f"{max(v_frame, 0.0):.3f}", "-i", str(video),
               "-frames:v", "1", str(frame)]
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0 or not frame.is_file():
            mode = "black"
        if mode == "black":
            cmd = ["ffmpeg", "-v", "error", "-y",
                   "-f", "lavfi", "-i", f"color=c=black:s={_video_size(video)}:r={fps:.3f}:d={duration:.3f}",
                   "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                   "-t", f"{duration:.6f}", "-frames:v", str(_nframes(duration, fps)),
                   *_venc(video),
                   "-c:a", "pcm_s16le", "-ar", str(rate),
                   "-movflags", "+faststart", "-shortest", str(out)]
        else:
            cmd = ["ffmpeg", "-v", "error", "-y",
                   "-loop", "1", "-i", str(frame),
                   "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                   "-t", f"{duration:.6f}", "-frames:v", str(_nframes(duration, fps)), "-r", f"{fps:.3f}",
                   *_venc(video),
                   "-c:a", "pcm_s16le", "-ar", str(rate),
                   "-movflags", "+faststart", "-shortest", str(out)]
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            die(f"ffmpeg pad encode failed:\n{p.stderr}")
    finally:
        for f in (frame, black_png, start_png, end_png):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
def _video_size(video):
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", str(video)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        w, h = (probe.stdout or "640,480").strip().split(",")
        return f"{int(w)}x{int(h)}"
    except Exception:
        return "640x480"


def _concat_escape(path):
    """Escape a file path for the concat demuxer's single-quoted
    file names: a literal apostrophe in the path (e.g. a folder
    named "I Don't Care") would end the quoted string early and
    make ffmpeg try to open the truncated path. '\\'' is how the
    demuxer's parser expects a literal apostrophe inside one."""
    return path.replace("'", "'\\''")


def _concat_pieces(piece_files, out):
    lst = Path(out).parent / f"concat_{os.getpid()}.txt"
    try:
        lst.write_text("".join(
            f"file '{_concat_escape(f)}'\n" for f in piece_files),
            encoding="utf-8")
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
               "-i", str(lst), "-c:v", "copy",
               # 1.23.1: the pieces carry PCM audio (no AAC priming,
               # sample-exact lengths); the one AAC encode happens here,
               # so the join adds no per-piece audio delay.
               "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            die(f"ffmpeg concat failed:\\n{p.stderr}")
    finally:
        try:
            lst.unlink(missing_ok=True)
        except OSError:
            pass


ANCHOR_DISSOLVE_S = 0.4    # 1.27.7: length of the dissolve that replaces a hard cut inside one camera shot
ANCHOR_CUT_NEAR_S = 0.15   # a camera cut this close to the edit hides it: keep the hard cut


def _mark_slowmo(pieces, spans):
    """1.27.13: content pieces inside a slow-motion gap (see ANCHOR_SLOW_MIN_SPEED) slowed by more than
    ANCHOR_SLOW_BLEND are encoded with blended frames instead of repeated ones."""
    for pc in pieces:
        if pc.get("kind") == "content" and pc.get("slope", 0.0) < ANCHOR_SLOW_BLEND and any(
                a - 0.01 <= pc["t0"] and pc["t1"] <= b + 0.01 for a, b, _s in spans or []):
            pc["blend"] = True
    return pieces


def _add_dissolves(video, pieces, video_len):
    """1.27.7: where two content pieces meet at a cut (video jumps forward) and the video has no camera cut at
    either side of the jump, replace the hard cut with a short dissolve: piece A gives up its last half, piece B
    its first half, and a dissolve piece of the same total length crossfades A running on into B running in.
    Song timing is unchanged (the anchors sit at least 1 s from an edit). Found with CSNY - Helpless (live)."""
    out = []
    h = ANCHOR_DISSOLVE_S / 2
    for pc in pieces:
        if out and out[-1]["kind"] == "content" and pc["kind"] == "content":
            a, b = out[-1], pc
            gap = b["v0"] - a["v1"]
            ok = (gap > 0.1 and a["t1"] - a["t0"] > 1.0 and b["t1"] - b["t0"] > 1.0
                  and a["v1"] + ANCHOR_DISSOLVE_S * (1 + a["slope"]) < video_len - 0.1
                  and b["v0"] - ANCHOR_DISSOLVE_S * (1 + b["slope"]) > 0.1)
            if ok:
                try:
                    near = (_shot_changes(video, a["v1"] - ANCHOR_CUT_NEAR_S, a["v1"] + ANCHOR_CUT_NEAR_S,
                                          ANCHOR_EDIT_SCENE)
                            or _shot_changes(video, b["v0"] - ANCHOR_CUT_NEAR_S, b["v0"] + ANCHOR_CUT_NEAR_S,
                                             ANCHOR_EDIT_SCENE))
                except Exception:
                    near = True
                if not near:
                    a = dict(a, t1=a["t1"] - h, v1=a["v1"] - h * (1 + a["slope"]))
                    b = dict(b, t0=b["t0"] + h, v0=b["v0"] + h * (1 + b["slope"]))
                    out[-1] = a
                    out.append({"kind": "dissolve", "t0": a["t1"], "t1": b["t0"],
                                "va": a["v1"], "sa": a["slope"],
                                "vb": b["v0"] - ANCHOR_DISSOLVE_S * (1 + b["slope"]), "sb": b["slope"]})
                    print(f"  dissolve {ANCHOR_DISSOLVE_S:.1f} s at {mmss(a['t1'] + h)} instead of a hard cut "
                          f"(no camera cut there to hide it)")
                    pc = b
        out.append(pc)
    return out


def _encode_dissolve(video, pc, dur, out, fps, rate):
    """A dissolve piece: the video running on from va crossfades into the video running in to vb."""
    sa, sb = pc["sa"], pc["sb"]
    filt = (f"[0:V]trim=duration={dur * (1 + sa):.6f},setpts=(PTS-STARTPTS)/{1 + sa:.6f},fps={fps:.3f},"
            f"format=yuv420p,setsar=1,settb=AVTB[a];"
            f"[1:V]trim=duration={dur * (1 + sb):.6f},setpts=(PTS-STARTPTS)/{1 + sb:.6f},fps={fps:.3f},"
            f"format=yuv420p,setsar=1,settb=AVTB[b];"
            f"[a][b]xfade=transition=fade:duration={max(dur - 1.0 / fps, 1.0 / fps):.6f}:offset=0,format=yuv420p[v];"
            f"[0:a]atrim=duration={dur * (1 + sa):.6f},asetpts=PTS-STARTPTS,atempo={1 + sa:.6f}[x];"
            f"[1:a]atrim=duration={dur * (1 + sb):.6f},asetpts=PTS-STARTPTS,atempo={1 + sb:.6f}[y];"
            f"[x][y]acrossfade=d={max(dur - 0.01, 0.01):.4f}[au]")
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-ss", f"{max(pc['va'], 0.0):.3f}", "-i", str(video),
           "-ss", f"{max(pc['vb'], 0.0):.3f}", "-i", str(video),
           "-filter_complex", filt, "-map", "[v]", "-map", "[au]",
           "-t", f"{dur:.6f}", "-frames:v", str(_nframes(dur, fps)), "-r", f"{fps:.3f}", *_venc(video),
           "-c:a", "pcm_s16le", "-ar", str(rate), "-movflags", "+faststart", str(out)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        die(f"ffmpeg dissolve encode failed:\n{p.stderr}")


def _assemble_repaired(folder, video, pieces, video_len, pad_mode, cover=None):
    """Build the repaired video from the piece list. Returns the
    output path (video.repaired.mp4 in the folder). Content pieces
    are cut and retimed; pad pieces hold a frame (or black), or —
    in cover mode — fade to the album cover and back. The first/last
    pieces' video bounds are clamped to the video, with a pad
    filling any song time the video does not cover.
    In cover mode a pad's fade is, by default, built into the
    neighbouring content piece: the video is in motion during the
    fade (it crossfades with the cover over the fade), instead of
    freezing on a still inside the pad clip. The pad clip is then
    just the cover hold. A fade falls back to the old still fade
    inside the pad when the neighbouring content piece is too short
    to hold it, or there is no neighbouring content (a pad at the
    very start/end fades from/to black on that side, as before)."""
    fps, rate, _dur = _probe_video_info(video)
    tmpdir = Path(folder)
    files = []
    prev_video_end = None
    # Moving fades are cover-mode only, and only when a cover was
    # resolved. Otherwise every pad uses the old still/black fades.
    moving = pad_mode == "cover" and cover is not None and Path(cover).is_file()

    def _next_content_v0(i):
        # First video frame of the next content piece after index i,
        # or None when there is none (the pad runs to the end).
        for pc in pieces[i + 1:]:
            if pc["kind"] == "content":
                return min(max(pc["v0"], 0.0), max(video_len - 0.04, 0.0))
        return None

    def _pad_fade(pad_dur):
        # The fade for a pad of this duration, as in _encode_pad.
        return min(1.0, pad_dur / 3.0)

    def _content_has_video(pc):
        # A content piece that actually shows video (not one lying
        # entirely outside the video, which is encoded as a hold).
        return min(pc["v1"], video_len) - max(pc["v0"], 0.0) >= 0.05

    # State carried across pieces: the fade-in the next content
    # piece should carry (set by a pad whose fade-out is moving),
    # and whether the previous content piece faded out (so the next
    # pad's fade-in is moving).
    pending_fade_in = None   # (cover_path, fade_seconds) or None
    prev_faded_out = False

    # 1.23.1: frame grid. Each encoded file is a whole number of
    # frames, so ffmpeg rounds every piece up to the next frame; over
    # 7 pieces that added ~110 ms of picture (Alice Cooper), which the
    # concat carried forward piece by piece. Instead, each file's
    # length is taken from the running total of intended song time,
    # rounded to the frame grid, so the rounding never accumulates
    # past half a frame.
    grid = {"target": 0.0, "frames": 0}

    def _grid(d):
        grid["target"] += d
        n = max(1, int(round(grid["target"] * fps)) - grid["frames"])
        grid["frames"] += n
        return n / fps

    if ANIM:
        _st, _ini = read_ini_status(Path(folder) / "song.ini")
        _anim("plan", video_len=float(video_len), ini_ms=_ini,
              pieces=[{k: pc.get(k) for k in ("kind", "t0", "t1", "v0", "v1", "slope", "va", "vb", "sa", "sb")
                       if pc.get(k) is not None} for pc in pieces])
    _tot = sum(max(pc["t1"] - pc["t0"], 0.0) for pc in pieces) or 1.0
    _done = 0.0
    for i, pc in enumerate(pieces):
        if ANIM:
            _ANIM_ENC.update(base=_done / _tot, span=max(pc["t1"] - pc["t0"], 0.0) / _tot)
            _done += max(pc["t1"] - pc["t0"], 0.0)
            if i:
                _anim("encode", frac=round(_ANIM_ENC["base"], 4))
        out = tmpdir / f"video.repaired.part{i}{_piece_ext()}"
        if pc["kind"] == "dissolve":
            _encode_dissolve(video, pc, _grid(pc["t1"] - pc["t0"]), out, fps, rate)
            files.append(str(out))
            prev_video_end = pc["vb"] + (pc["t1"] - pc["t0"]) * (1 + pc["sb"])
            pending_fade_in = None
            prev_faded_out = False
            continue
        if pc["kind"] == "content":
            v0, v1 = pc["v0"], pc["v1"]
            slope = pc["slope"]
            piece_dur = pc["t1"] - pc["t0"]
            # Start pad: the video starts after the song does. The
            # missing song time is -v0/(1+slope) (video time runs
            # (1+slope) times as fast as song time in this piece).
            if i == 0 and v0 < 0:
                pad_dur = -v0 / (1.0 + slope)
                if pad_dur >= 0.05:
                    pad_dur = _grid(pad_dur)
                    pad_out = tmpdir / f"video.repaired.part{i}a{_piece_ext()}"
                    # No previous content, so the cover fade starts
                    # from black. The fade-out is moving when this
                    # first content piece can carry the fade-in.
                    fade = _pad_fade(pad_dur)
                    fout_moving = (moving and _content_has_video(pc)
                                   and piece_dur > fade)
                    _encode_pad(video, None, pad_dur, pad_out, fps, rate, pad_mode,
                                cover=cover, frame_end=0.0,
                                fade_in_moving=False, fade_out_moving=fout_moving)
                    files.append(str(pad_out))
                    if fout_moving:
                        pending_fade_in = (cover, fade)
                # A negligible negative v0 is floating-point noise in
                # the line fit, not missing video; either way the
                # piece starts at the first frame.
                v0 = 0.0
            v0c, v1c = max(v0, 0.0), min(v1, video_len)
            if v1c - v0c < 0.05:
                # This piece has no video to show (it lies entirely
                # outside the video); hold a frame for its duration.
                # It carries no moving fade, and the pads around it
                # use still fades.
                v_frame = 0.0 if v1 <= 0 else video_len - 0.04
                _encode_pad(video, v_frame, _grid(pc["t1"] - pc["t0"]), out, fps, rate, pad_mode,
                            cover=cover, frame_end=_next_content_v0(i))
                pending_fade_in = None
                prev_faded_out = False
            else:
                # Fade-in from the previous pad (if that pad's
                # fade-out was moving), fade-out to the next pad
                # (if the next piece is a cover pad this piece can
                # carry the fade for).
                fade_in = pending_fade_in
                pending_fade_in = None
                fade_out = None
                if i + 1 < len(pieces) and pieces[i + 1]["kind"] == "pad" and moving:
                    nxt = pieces[i + 1]
                    fade = _pad_fade(nxt["t1"] - nxt["t0"])
                    # Both fades must fit inside this piece without
                    # overlapping; otherwise the pad falls back to
                    # a still fade for the side that does not fit.
                    need = fade + (fade_in[1] if fade_in is not None else 0.0)
                    if piece_dur > need:
                        fade_out = (cover, fade)
                q_dur = _grid((v1c - v0c) / (1.0 + slope))
                q_slope = (v1c - v0c) / q_dur - 1.0
                _encode_piece(video, v0c, v1c, q_slope, out, fps, rate,
                              fade_in=fade_in, fade_out=fade_out, blend=bool(pc.get("blend")))
                prev_faded_out = fade_out is not None
            files.append(str(out))
            prev_video_end = v1c
            # End pad: the video runs out before the song ends.
            if i == len(pieces) - 1 and v1 > video_len:
                pad_dur = (v1 - video_len) / (1.0 + slope)
                if pad_dur >= 0.05:
                    pad_dur = _grid(pad_dur)
                    pad_out = tmpdir / f"video.repaired.part{i}z{_piece_ext()}"
                    # Fades from the last frame to black; the
                    # fade-in is moving when this last content
                    # piece faded out to the cover.
                    _encode_pad(video, video_len - 0.04, pad_dur,
                                pad_out, fps, rate, pad_mode, cover=cover, frame_end=None,
                                fade_in_moving=prev_faded_out, fade_out_moving=False)
                    files.append(str(pad_out))
        else:
            # Pad piece: in cover mode the start fade comes from the
            # previous content piece's last frame, or black when the
            # pad is at the very start; the end fade goes to the next
            # content piece's first frame. A fade is moving when the
            # neighbouring content piece carries it (the video is in
            # motion during the fade); otherwise the pad clip does
            # the old still/black fade for that side.
            pad_dur = _grid(pc["t1"] - pc["t0"])
            fade = _pad_fade(pad_dur)
            fin_moving = prev_faded_out
            fout_moving = False
            if i + 1 < len(pieces) and pieces[i + 1]["kind"] == "content" and moving:
                nxt = pieces[i + 1]
                if _content_has_video(nxt) and (nxt["t1"] - nxt["t0"]) > fade:
                    fout_moving = True
                    pending_fade_in = (cover, fade)
            v_frame = prev_video_end if prev_video_end is not None else None
            _encode_pad(video, v_frame, pad_dur, out, fps, rate, pad_mode,
                        cover=cover, frame_end=_next_content_v0(i),
                        fade_in_moving=fin_moving, fade_out_moving=fout_moving)
            files.append(str(out))
            prev_video_end = v_frame
            prev_faded_out = False
    _anim("encode", frac=1.0)
    out = tmpdir / "video.repaired.mp4"
    _concat_pieces(files, out)
    for f in files:
        try:
            Path(f).unlink(missing_ok=True)
        except OSError:
            pass
    return out
def _dense_spread(dense):
    """(spread, median offset) of the trusted dense offsets: how far
    the video drifts from a flat alignment. The trusted points are
    clustered by time into runs, like analyse_curve does — a run is
    a stretch of windows that agree with each other — and a run
    shorter than DENSE_MIN_RUN is not a sustained level, so it is
    dropped (and the runs re-split, as in analyse_curve). That
    keeps isolated false matches out of the spread: a window
    straddling a silent pad, or one past the video's content end
    (a video shorter than the song), can score just above the
    trust threshold at a wild offset, tens of seconds away, and a
    couple of them pairing up used to survive the old
    single-point-cluster drop and make a flat alignment look
    seconds wide. A real step, which puts several windows at the
    other level, still counts in full. The false-run dropping is
    shared with analyse_curve (_kept_dense_points), so the spread
    and the plan see the same measurement: without it, a repaired
    video would still show the false chorus runs in its
    re-measure and the verification would refuse to swap in a
    repair that was actually flat."""
    trusted = sorted(dense["trusted"], key=lambda p: p[0])
    if not trusted:
        return None, None
    pts = _kept_dense_points(trusted, dense["song_len"], dense["video_len"],
                             dense.get("second_opinion_levels"))
    if not pts:
        # No sustained run: the measurement is too scattered for
        # time-runs to say anything. Fall back to the old
        # value-clustering (offsets within 1 s of each other,
        # single-point clusters dropped), so a scattered
        # measurement keeps its old, stricter spread instead of
        # the full range — a huge before-spread would make almost
        # any repaired video look "improved" by comparison.
        offs = sorted(p[1] for p in trusted)
        clusters = [[offs[0]]]
        for o in offs[1:]:
            if o - clusters[-1][-1] > STEP_THRESHOLD_S:
                clusters.append([o])
            else:
                clusters[-1].append(o)
        keep = [o for c in clusters if len(c) >= 2 for o in c]
        if not keep:
            keep = offs
        med = keep[len(keep) // 2]
        return keep[-1] - keep[0], med
    offs = sorted(p[1] for p in pts)
    med = offs[len(offs) // 2]
    return offs[-1] - offs[0], med


def _dense_measure_refs(folder, song, video, explicit_song=False):
    """Dense-measure the video against the folder's stems when there
    are any (and the user did not pass an explicit --song), else
    against the single reference. Returns a dense dict; when stems
    were used, its "stems" list names them all, so the verification
    re-measure can use the same references."""
    stems = []
    if not explicit_song:
        stems = find_stems(folder)
    if stems:
        print(f"  Using stems: {', '.join(Path(s).name for s in stems)}")
        return dense_measure_stems(stems, video)
    return dense_measure(song, video)


def _kept_coverage(dense):
    """What fraction of the trusted windows' time span the kept
    (outlier-dropped) points cover. A verification that only
    covers the first minute of a five-minute song says nothing
    about the rest of it — the spread can look flat while the
    last third is seconds out. The denominator is the trusted
    span, not the song length: windows with no signal (a quiet
    intro, blank vocals) cannot be judged either way."""
    trusted = sorted(dense["trusted"], key=lambda p: p[0])
    if len(trusted) < 2:
        return 0.0
    tspan = trusted[-1][0] - trusted[0][0]
    if tspan <= 0:
        return 0.0
    kept = _kept_dense_points(trusted, dense["song_len"], dense["video_len"],
                              dense.get("second_opinion_levels"))
    if len(kept) < 2:
        return 0.0
    return (kept[-1][0] - kept[0][0]) / tspan


VERIFY_MIN_COVERAGE = 0.5  # a repaired video is only verified
                           # when the kept points cover at least
                           # this much of the trusted span


def _verify_repaired(song, new_video, before_spread, stems=None):
    """Dense-measure the repaired video. Returns (ok, improved,
    after_spread, after_offset_ms, coverage): ok when the offsets
    are flat within tolerance, improved when the spread shrank even
    if not flat, and coverage is the kept points' share of the
    trusted span (see _kept_coverage). A repaired video whose
    spread grew is worse — do not use it. When the original
    measurement used several stems, the verification uses the
    same ones."""
    try:
        if stems and len(stems) > 1:
            d2 = dense_measure_stems([Path(s) for s in stems], new_video)
        else:
            d2 = dense_measure(song, new_video)
    except SystemExit:
        return False, False, None, None, 0.0
    after_spread, med = _dense_spread(d2)
    coverage = _kept_coverage(d2)
    if after_spread is None:
        return False, False, None, None, coverage
    ok = after_spread <= VERIFY_TOL_S
    improved = before_spread is not None and after_spread < before_spread
    return ok, improved, after_spread, (med * 1000 if med is not None else None), coverage


RAW_VERIFY_TOP_N = 6        # (1.23.0) raw peaks kept per window in the raw verification
RAW_VERIFY_MIN_Z = 4.0      # (1.23.0) a raw peak must clear this to count
RAW_VERIFY_MIN_SUPPORT = 4  # (1.23.0) windows that must confirm the level
RAW_VERIFY_MIN_MEAN_Z = 8.0  # (1.23.0) mean z of the confirming peaks (same bar as the second opinion)
RAW_VERIFY_MIN_DENSITY = 0.5  # (1.23.0) share of windows inside the confirmed span that must confirm


def _raw_verify_level(song, new_video, level_s, step_s=DENSE_STEP_S):
    """Raw-audio verification of a repaired video (1.23.0).

    The envelope verification cannot see past chorus repeats: on
    Bizarre Love Triangle the repair built the right cut, but the
    envelope kept points covered only 42% of the song, so the 50%
    coverage gate refused the swap. The raw audio (16 kHz, as the
    second opinion uses) keeps the fine timing that tells one
    chorus from the next. A correctly repaired video is flat at one
    level, so at each window (every step_s across the song) the
    question is simply: is one of the top raw peaks within
    VERIFY_TOL_S of the expected level?

    Returns (coverage, n_support, mean_z): coverage is the span from
    the first to the last confirming window divided by the span of
    all windows; it is reported as 0.0 unless the confirmation is
    strong (>= RAW_VERIFY_MIN_SUPPORT windows, mean raw z >=
    RAW_VERIFY_MIN_MEAN_Z, and at least RAW_VERIFY_MIN_DENSITY of the
    windows inside that span confirm, so two islands far apart
    cannot fake a wide span). Any decode failure returns
    (0.0, 0, 0.0), which leaves the envelope verdict standing."""
    try:
        s_raw = decode(song)
        v_raw = decode(new_video)
    except SystemExit:
        return 0.0, 0, 0.0
    song_len = len(s_raw) / SR
    if song_len <= WINDOW_S:
        return 0.0, 0, 0.0
    centres = []
    c = WINDOW_S / 2.0
    while c <= song_len - WINDOW_S / 2.0 + 1e-9:
        centres.append(c)
        c += step_s
    if len(centres) < 2:
        return 0.0, 0, 0.0
    hits = []
    for c in centres:
        peaks = _raw_peaks(v_raw, s_raw, c, SR, RAW_VERIFY_MIN_Z, top_n=RAW_VERIFY_TOP_N)
        near = [z for off, z in peaks if abs(off - level_s) <= VERIFY_TOL_S]
        hits.append(max(near) if near else None)
    idx = [i for i, z in enumerate(hits) if z is not None]
    if len(idx) < RAW_VERIFY_MIN_SUPPORT:
        return 0.0, len(idx), 0.0
    mean_z = float(np.mean([hits[i] for i in idx]))
    inside = idx[-1] - idx[0] + 1
    density = len(idx) / inside
    if mean_z < RAW_VERIFY_MIN_MEAN_Z or density < RAW_VERIFY_MIN_DENSITY:
        return 0.0, len(idx), mean_z
    coverage = (centres[idx[-1]] - centres[idx[0]]) / (centres[-1] - centres[0])
    return float(coverage), len(idx), mean_z


# Marker file a user can drop in a song folder to record "this video is
# a different version, confirmed by hand". Audit and fix honour it:
# audit reports it instead of nagging for a fix, and fix refuses to
# retime it unless --force is passed. Delete the file to unmark it.
DIFFERENT_VERSION_MARKER = "different_version.txt"


def version_reason_for(r):
    """Return a reason string if r looks like a different video version,
    not a true speed mismatch, else None.

    Calibrated from Mountain - Mississippi Queen (Nov 2026): song
    164.4 s vs video 157.1 s (4.4% shorter, vs a 0.79% speed slope that
    explains only ~1.3 s), only 4 of 7 measurements agreed, confidence
    4.3. True speed mismatches in the same library were 7/7 agreed.
    Note the 3 displayed offsets can be perfectly linear even for a
    different version, so linearity alone is NOT used here.
    Suspect requires: a speed mismatch, at least 2 measurements
    disagreeing, AND (an unexplained duration difference >2 percentage
    points after subtracting the speed slope, OR low confidence).
    A slope from the drift search (1.21.0) is exempt: the search only
    fires on a raw-audio line supported across most of the song at
    high z, which a different recording would not produce — the
    consistent raw match IS the evidence it is the same version,
    and a video with extra material (intro/outro) legitimately has
    a duration gap the tempo slope cannot explain.
    """
    if r.get("drift_search_used"):
        return None
    if not r.get("speed_mismatch"):
        return None
    n_agree, n_points = r.get("n_agree", 0), r.get("n_points", 0)
    if not (n_points >= 3 and n_agree <= n_points - 2):
        return None
    song_len, video_len = r.get("song_len") or 0, r.get("video_len") or 0
    duration_diff_pct = abs(video_len - song_len) / song_len * 100 if song_len else 0
    slope_pct = r.get("speed_pct") or (abs(r["slope"]) * 100 if r.get("slope") is not None else 0)
    unexplained_pct = duration_diff_pct - slope_pct
    # 1.24.3: a video that is LONGER than the song because it has an
    # intro or outro around the song is not a different version. When
    # the measured line puts the whole song inside the video (start
    # offset >= 0, end before the video's end, 2 s slack each), the
    # extra length is explained. The Fratellis' official video has
    # 5 s before and 6 s after the song and was blocked from 'fix'
    # as a "different version". A video SHORTER than the song (the
    # Mountain case this check was calibrated on) is unaffected.
    icpt, slope = r.get("intercept"), r.get("slope")
    if (video_len > song_len and icpt is not None and slope is not None
            and icpt >= -2.0 and icpt + song_len * (1.0 + slope) <= video_len + 2.0):
        unexplained_pct = 0.0
    threshold = MIN_CONFIDENCE_VOCALS if r.get("vocals_mode") else MIN_CONFIDENCE
    conf_low = r.get("confidence", 999) < threshold
    if not (unexplained_pct > 2.0 or conf_low):
        return None
    return (f"only {n_agree} of {n_points} measurements agreed; "
            f"song {song_len:.1f}s vs video {video_len:.1f}s "
            f"({duration_diff_pct:.1f}% different, vs {slope_pct:.2f}% speed slope, "
            f"{unexplained_pct:.1f} points unexplained); "
            f"confidence {r.get('confidence', 0):.1f} (threshold {threshold})")


def is_version_mismatch(r, folder=None):
    """True if r is a suspected different version, or the folder is
    marked with different_version.txt. Returns (bool, reason_or_None)."""
    if folder is not None and (Path(folder) / DIFFERENT_VERSION_MARKER).is_file():
        return True, "marked as a different version in different_version.txt"
    reason = r.get("version_reason") if isinstance(r, dict) else None
    if reason is None and isinstance(r, dict):
        reason = version_reason_for(r)
    return reason is not None, reason


# ---------------- per-folder measure cache ----------------

def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _cache_path(folder):
    return Path(folder) / CACHE_NAME


def _result_to_cache(r):
    """Only the fields a later command needs, all JSON-safe."""
    return {
        "offset_ms": r["offset_ms"], "confidence": r["confidence"],
        "speed_mismatch": r["speed_mismatch"], "slope": r["slope"],
        "intercept": r["intercept"], "speed_pct": r["speed_pct"],
        "speed_direction": r["speed_direction"], "n_agree": r["n_agree"],
        "n_points": r["n_points"], "drift_ms": r["drift_ms"],
        "point_offsets": r["point_offsets"], "song_len": r["song_len"],
        "video_len": r["video_len"], "vocals_mode": r["vocals_mode"],
        "version_reason": r.get("version_reason"),
        "version_mismatch": r.get("version_mismatch", False),
        "tempo_song_bpm": r.get("tempo_song_bpm"),
        "tempo_video_bpm": r.get("tempo_video_bpm"),
        "tempo_ratio": r.get("tempo_ratio"),
        "tempo_slope_used": r.get("tempo_slope_used", False),
        "tempo_song_source": r.get("tempo_song_source", "vocals" if r.get("vocals_mode") else "song"),
        "offset_unreliable": r.get("offset_unreliable", False),
        "drift_search_used": r.get("drift_search_used", False),
        "drift_support": r.get("drift_support", 0),
        "drift_mean_z": r.get("drift_mean_z"),
    }


def _result_from_cache(data, song, video):
    r = dict(data["result"])
    r["song"] = str(song)
    r["video"] = str(video)
    # point_offsets round-trips as lists; normalise back to tuples
    r["point_offsets"] = [(float(a), float(b)) for a, b in r.get("point_offsets", [])]
    # A repair plan rides along with the measurement it belongs to
    # (written by repair/warp/cut/pad when it swaps a video in).
    r["repair_plan"] = data.get("repair_plan")
    return r


def load_cache(folder, song, video):
    """Return (result, measured_at) if the cache matches both files'
    hashes, else None. A hash change in either file invalidates it,
    even if timestamps were preserved."""
    p = _cache_path(folder)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text())
        if data.get("version") != 8:
            return None
        if data.get("audio_name") != Path(song).name:
            return None
        if data.get("audio_hash") != _file_sha256(song):
            return None
        if data.get("video_hash") != _file_sha256(video):
            return None
        return _result_from_cache(data, song, video), data.get("measured_at")
    except Exception:
        return None


def save_cache(folder, song, video, r, repair_plan=None):
    """Write the measure cache, with an optional repair plan stored
    as a top-level \"repair_plan\" key next to \"result\" (written by
    repair when it swaps a video in, so preview can label what was
    done). A plan is tied to the video's hash: when no new plan is
    passed, an existing plan is preserved only if the video is
    unchanged, and dropped when the video changed (a stale plan no
    longer describes the video). A plain re-measure therefore does
    not wipe a plan for the same video."""
    try:
        video_hash = _file_sha256(video)
        if repair_plan is None:
            try:
                old = json.loads(_cache_path(folder).read_text())
                if old.get("video_hash") == video_hash:
                    repair_plan = old.get("repair_plan")
            except Exception:
                pass
        data = {
            "version": 8,
            "audio_name": Path(song).name,
            "audio_hash": _file_sha256(song),
            "video_hash": video_hash,
            "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "result": _result_to_cache(r),
        }
        if repair_plan is not None:
            data["repair_plan"] = repair_plan
        _cache_path(folder).write_text(json.dumps(data, indent=2) + "\n")
    except Exception as e:
        print(f"Warning: could not write measure cache ({e}); continuing without it.")


def measure_cached(folder, song, video, force=False):
    """Measure, or reuse a valid cache. Returns (result, from_cache, measured_at).
    force=True always re-measures and overwrites the cache."""
    if not force:
        hit = load_cache(folder, song, video)
        if hit is not None:
            r, measured_at = hit
            print(f"Using cached measurement from {measured_at} (song/video unchanged, hashes match).")
            return r, True, measured_at
    r = measure(song, video)
    save_cache(folder, song, video, r)
    return r, False, None


def print_result(r, verbose=True):
    print(f"Offset: {r['offset_ms']:+.2f} ms")
    if r["offset_ms"] >= 0:
        print(f"  -> delay the AUDIO by {r['offset_ms']:.2f} ms")
    else:
        print(f"  -> delay the VIDEO by {abs(r['offset_ms']):.2f} ms")
    if r["speed_mismatch"]:
        print()
        print("Speed mismatch detected: the video does not run at the same speed as the song.")
        if (r.get("tempo_ratio") is not None
                and r.get("tempo_song_bpm") is not None and r.get("tempo_video_bpm") is not None):
            src = r.get("tempo_song_source", "vocals" if r.get("vocals_mode") else "song")
            src_note = " (song tempo from drums)" if src == "drums" else ""
            print(f"  Tempo: song {r['tempo_song_bpm']:.1f} BPM, video {r['tempo_video_bpm']:.1f} BPM "
                  f"(video {r['tempo_ratio']:.4f}x).{src_note}")
        if r.get("tempo_slope_used"):
            # The slope came from the tempo comparison, not the offset
            # fit: the alignment points scattered, so there is no
            # reliable intercept and the offset above is NOT to be
            # trusted — fix the speed first, then re-measure.
            print(f"  The video runs about {r['speed_pct']:.2f}% {r['speed_direction']} than the song.")
            print(f"  Only {r['n_agree']} of {r['n_points']} alignment measurements agreed, so the "
                  "offset above is unreliable — the tempo drift smeared the correlation "
                  "windows and the matcher locked onto the wrong repetitions.")
            print("  Run 'fix' to retime the video by the tempo above, then re-measure for the offset.")
            print("  Do not write the offset above to song.ini as it stands.")
        else:
            if r.get("drift_search_used"):
                # The slope came from the multi-peak drift search,
                # not the offset fit: the per-window best matches
                # were chorus repeats, so the search fitted a line
                # through the top raw peaks instead. The offset
                # below IS reliable (it comes from that line).
                print(f"  Slope from the drift search: {r.get('drift_support', 0)} windows support "
                      f"a steady drift of {r['speed_pct']:.2f}% {r['speed_direction']}.")
            for frac in (0.10, 0.50, 0.90):
                tt = r["song_len"] * frac
                tag = "   <- reported above (middle of the song)" if frac == 0.50 else ""
                off = (r["intercept"] + r["slope"] * tt) * 1000
                print(f"  offset at {mmss(tt)}: {off:+.2f} ms{tag}")
            print(f"  The video runs about {r['speed_pct']:.2f}% {r['speed_direction']} than the song.")
            if r.get("drift_search_used"):
                print(f"  Based on {r.get('drift_support', 0)} drift-search windows that support the line.")
            else:
                print(f"  Based on {r['n_agree']} of {r['n_points']} measurements that agreed.")
            print("  The reported delay lines things up in the middle; they will drift apart toward the start and end.")
            print("  Note: the offset keeps changing across the song, so the last digits are only approximate (expect roughly +/- 10-50 ms).")
        if r.get("version_mismatch"):
            print()
            print("  SUSPECTED DIFFERENT VERSION, not just a speed difference:")
            print(f"  {r.get('version_reason')}")
            print("  Do not use 'fix' on this folder unless you are sure — retiming a")
            print("  different version stretches the wrong content and can make sync")
            print("  worse than the middle offset above. 'fix' is blocked for such")
            print("  folders unless you pass --force. If you confirm this is a")
            print(f"  different version, drop an (even empty) {DIFFERENT_VERSION_MARKER}")
            print("  file in the folder so audit stops asking for a fix.")
    threshold = MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE
    if r["speed_mismatch"]:
        pass
    elif r.get("offset_unreliable"):
        print(f"\nWarning: only {r['n_agree']} of {r['n_points']} measurements agreed, so the offset above is "
              "not reliable — the alignment is incoherent (repetitive audio, or a different "
              "version). Treat this result with suspicion; do not write it to song.ini unchecked.")
    elif r["confidence"] < threshold:
        print(f"\nWarning: low confidence (score {r['confidence']:.1f}). The files may be different mixes/edits, or share little audio. Treat this result with suspicion.")
    else:
        print(f"\nConfidence score: {r['confidence']:.1f} (higher is better; {threshold}+ is generally solid)")
    if verbose:
        print(f"\nSong: {r['song']} ({r['song_len']:.1f} s, vocals mode: {r['vocals_mode']})")
        print(f"Video: {r['video']} ({r['video_len']:.1f} s)")


# --- song.ini, video_start_time only, in place ---

INI_RE = re.compile(r"^(\s*video_start_time\s*=\s*)(.*?)(\s*)$", re.IGNORECASE)


def _read_ini_text(ini_path):
    """Read a song.ini as text without ever crashing on its encoding.

    YARG inis are normally UTF-8; older Windows-written ones may be
    cp1252. Try UTF-8 first, fall back to cp1252, so a non-Latin
    artist/title survives instead of turning into replacement
    characters. (The delay write itself never decodes the file at
    all — see set_ini_delay.)
    """
    data = Path(ini_path).read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def read_ini_status(ini_path):
    """Return ('missing', None) | ('no_line', None) | ('blank', None) | ('set', value_ms)."""
    p = Path(ini_path)
    if not p.is_file():
        return "missing", None
    for line in _read_ini_text(ini_path).splitlines():
        m = INI_RE.match(line)
        if m:
            raw = m.group(2).strip()
            # strip an inline comment, if any
            raw = raw.split(";", 1)[0].split("#", 1)[0].strip()
            if raw == "":
                return "blank", None
            try:
                return "set", float(raw)
            except ValueError:
                return "blank", None  # unparseable counts as blank, so it can be rewritten
    return "no_line", None


def _backup_ini(p):
    """Back up song.ini before a real change.

    song.ini.bak always holds the state just before the LATEST change,
    so restore undoes one step (the last swap/apply), not every change
    ever made. Before 1.22.1 the .bak was written only once and never
    refreshed, so restore after a second swap rolled song.ini back to
    the first-ever version while the video only went back one step.
    The very first version is still kept, once, as song.ini.original,
    so the old "pristine copy" safety net is not lost."""
    p = Path(p)
    orig = p.with_name(p.name + ".original")
    if not orig.exists():
        shutil.copyfile(p, orig)
    shutil.copyfile(p, p.with_name(p.name + ".bak"))


def set_ini_delay(ini_path, offset_ms, force=False, dry_run=False, allow_add=False):
    """
    Write video_start_time = xxxx.xx, in place, preserving everything else.
    Returns (action, old_value_or_None):
      'updated' | 'added' | 'already_set' | 'dry_run' | 'no_line' | 'no_ini'
    Blank delays are rewritten without --force. Set delays need --force.
    If there is no video_start_time line at all, it is only inserted when
    allow_add=True: at the end of the [Song] section if one exists
    (before the next section header), otherwise at the end of the file.
    `apply` always passes allow_add=True, so a missing line is added
    by default there; --add-line is a legacy no-op for apply.

    Byte-level: the file is read and written as bytes, and only the
    delay line itself is replaced. Every other byte — artist/title
    in any script, comments, line endings (CRLF stays CRLF) — is
    left exactly as it was. An earlier text-mode version read and
    wrote with the platform default encoding, so on Windows a
    non-Latin ini could crash mid-write, after the file had already
    been truncated, leaving song.ini at 0 bytes. That cannot happen
    here: there is no decode/encode step to fail.
    """
    p = Path(ini_path)
    if not p.is_file():
        return "no_ini", None
    data = p.read_bytes()
    # Split into (core, ending) pairs, keeping each line's own ending.
    parts = data.split(b"\n")
    lines = []
    for idx, part in enumerate(parts):
        if idx < len(parts) - 1:
            if part.endswith(b"\r"):
                lines.append([part[:-1], b"\r\n"])
            else:
                lines.append([part, b"\n"])
        else:
            lines.append([part, b""])
    ini_re_b = re.compile(rb"^\s*video_start_time\s*=\s*(.*?)(\s*)$", re.IGNORECASE)
    new_line = f"video_start_time = {offset_ms:.{2 if cfg.yarg_only() else 0}f}".encode("ascii")
    for i, (core, ending) in enumerate(lines):
        m = ini_re_b.match(core)
        if m:
            raw = m.group(1).split(b";", 1)[0].split(b"#", 1)[0].strip()
            old = None
            is_set = False
            if raw != b"":
                try:
                    old = float(raw)
                    is_set = True
                except ValueError:
                    is_set = False
            if is_set and not force:
                return "already_set", old
            if dry_run:
                return "dry_run", old
            # backup only on a real change (never on a dry run)
            _backup_ini(p)
            lines[i][0] = new_line
            if lines[i][1] == b"":
                lines[i][1] = b"\n"
            p.write_bytes(b"".join(core + ending for core, ending in lines))
            return "updated", old
    if not allow_add:
        return "no_line", None
    if dry_run:
        return "dry_run", None
    _backup_ini(p)
    # Ending style for the new line: match the file's own style.
    file_ending = b"\r\n" if any(e == b"\r\n" for _, e in lines) else b"\n"
    # If the file does not end with a newline, terminate its last line first.
    if lines and lines[-1][1] == b"" and lines[-1][0] != b"":
        lines[-1][1] = file_ending
    song_re_b = re.compile(rb"^\s*\[Song\]\s*$", re.IGNORECASE)
    section_re_b = re.compile(rb"^\s*\[.*\]\s*$", re.IGNORECASE)
    song_idx = None
    for i, (core, _ending) in enumerate(lines):
        if song_re_b.match(core):
            song_idx = i
            break
    if song_idx is not None:
        insert_at = len(lines)
        for i in range(song_idx + 1, len(lines)):
            if section_re_b.match(lines[i][0]):
                insert_at = i
                break
        lines.insert(insert_at, [new_line, file_ending])
    else:
        lines.append([new_line, file_ending])
    p.write_bytes(b"".join(core + ending for core, ending in lines))
    return "added", None


def read_ini_meta(ini_path):
    """Best-effort artist/title from song.ini, for search. Returns (artist, title)."""
    artist = title = None
    p = Path(ini_path)
    if not p.is_file():
        return None, None
    for line in _read_ini_text(ini_path).splitlines():
        m = re.match(r"^\s*(artist|name|title)\s*=\s*(.+?)\s*$", line, re.IGNORECASE)
        if m:
            key, val = m.group(1).lower(), m.group(2).strip()
            if key == "artist" and not artist:
                artist = val
            elif key in ("name", "title") and not title:
                title = val
    return artist, title


# ---------------- audit ----------------

def is_song_folder(folder):
    folder = Path(folder)
    if (folder / "song.ini").is_file():
        return True
    # a folder with audio + video but no ini is still a song folder for measuring
    return any(p.suffix.lower() in AUDIO_EXTS for p in folder.glob("song.*")) or \
        any(p.suffix.lower() in AUDIO_EXTS for p in folder.glob("vocals.*"))


def iter_song_folders(root):
    root = Path(root)
    if is_song_folder(root):
        yield root
        return
    for child in sorted(p for p in root.iterdir() if p.is_dir()):
        if is_song_folder(child):
            yield child
        else:
            # one level of nesting (e.g. library/artist/song)
            for sub in sorted(p for p in child.iterdir() if p.is_dir()):
                if is_song_folder(sub):
                    yield sub


def audit_row(folder, use_cache=False):
    folder = Path(folder)
    ini = folder / "song.ini"
    ini_status, ini_val = read_ini_status(ini)
    row = {"folder": str(folder), "audio": "", "video": "", "ini_status": ini_status,
           "ini_ms": ini_val, "measured_ms": None, "diff_ms": None,
           "confidence": None, "speed_mismatch": False, "drift_ms": None,
           "n_agree": None, "n_points": None, "song_len_s": None, "video_len_s": None,
           "version_mismatch": False, "reviewed": False, "orig_status": "",
           "status": "", "action": "", "trim_hint": ""}
    reviewed_note = None
    reviewed_path = folder / REVIEWED_MARKER
    if reviewed_path.is_file():
        try:
            reviewed_note = reviewed_path.read_text(errors="replace").strip().splitlines()[0] if reviewed_path.read_text(errors="replace").strip() else ""
        except OSError:
            reviewed_note = ""
    video = folder / "video.mp4"
    if not video.is_file():
        row["status"] = "missing_video"
        row["action"] = "search/download a video, then measure"
        if reviewed_note is not None:
            row["reviewed"] = True
            row["orig_status"] = "missing_video"
            row["status"] = "reviewed"
            row["action"] = f"reviewed by hand{f': {reviewed_note}' if reviewed_note else ''} (was missing_video; delete {REVIEWED_MARKER} to flag it again)"
        return row
    row["video"] = "video.mp4"
    try:
        audio, vocals_mode, note = find_audio(folder)
    except SystemExit as e:
        row["status"] = "missing_audio"
        row["action"] = str(e)
        return row
    row["audio"] = Path(audio).name
    if (folder / AUDIO_STRIPPED_MARKER).is_file():
        # The video's audio was stripped on purpose (see strip-audio):
        # it cannot be re-measured, so report that state instead of
        # measure_failed. The last cached measurement, if any, is shown
        # for context; the hash check fails on the stripped video, so
        # read the cache file directly rather than via load_cache.
        row["status"] = "audio_stripped"
        row["action"] = "audio stripped; ini is set, re-download the video to re-measure (delete audio_stripped.txt only after restoring audio)"
        try:
            data = json.loads(_cache_path(folder).read_text())
            cached = data.get("result") or {}
            if cached.get("offset_ms") is not None:
                row["measured_ms"] = round(cached["offset_ms"], 2)
                row["confidence"] = round(cached["confidence"], 1) if cached.get("confidence") is not None else None
                row["speed_mismatch"] = bool(cached.get("speed_mismatch"))
                row["drift_ms"] = round(cached["drift_ms"], 1) if cached.get("drift_ms") is not None else None
                row["n_agree"] = cached.get("n_agree")
                row["n_points"] = cached.get("n_points")
                row["song_len_s"] = round(cached["song_len"], 1) if cached.get("song_len") is not None else None
                row["video_len_s"] = round(cached["video_len"], 1) if cached.get("video_len") is not None else None
        except Exception:
            pass
        return row
    try:
        if use_cache:
            r, _from_cache, _at = measure_cached(folder, audio, video)
        else:
            r = measure(audio, video)
    except SystemExit as e:
        row["status"] = "measure_failed"
        row["action"] = str(e)
        return row
    row["measured_ms"] = round(r["offset_ms"], 2)
    row["confidence"] = round(r["confidence"], 1)
    row["speed_mismatch"] = r["speed_mismatch"]
    row["drift_ms"] = round(r["drift_ms"], 1) if r["drift_ms"] is not None else None
    row["n_agree"] = r["n_agree"]
    row["n_points"] = r["n_points"]
    row["song_len_s"] = round(r["song_len"], 1)
    row["video_len_s"] = round(r["video_len"], 1)
    is_vm, vm_reason = is_version_mismatch(r, folder)
    row["version_mismatch"] = is_vm
    trim = trim_suggestion_for(r)
    if trim is not None:
        row["trim_hint"] = f"cut {trim[0]:.1f}s front / {trim[1]:.1f}s back"
        if is_vm:
            row["trim_hint"] += " (trim needs --force: suspected different version)"
        elif r["confidence"] < (MIN_CONFIDENCE_VOCALS if vocals_mode else MIN_CONFIDENCE):
            row["trim_hint"] += " (trim needs --force: low confidence)"
    threshold = MIN_CONFIDENCE_VOCALS if vocals_mode else MIN_CONFIDENCE
    if is_vm:
        row["status"] = "version_mismatch"
        row["action"] = (f"different version suspected ({vm_reason}); do not fix — "
                         "apply middle offset only if wanted, or search for a matching video; fix requires --force")
    elif r["speed_mismatch"] and r["drift_ms"] and r["drift_ms"] > FIX_DRIFT_THRESHOLD_S * 1000:
        row["status"] = "speed_mismatch"
        if r.get("tempo_slope_used") and r.get("tempo_ratio") is not None:
            # The speed difference is a constant tempo ratio (found by
            # tempo comparison, not the offset fit), so one retime fixes
            # it — the scattered offset points are a measurement
            # artefact, not a wandering tempo.
            row["action"] = ("fix (retime) -- tempo differs by a constant factor "
                             f"({r.get('tempo_ratio'):.4f}x), so a single retime fixes it; "
                             "the scattered offset points are a measurement artefact")
        elif r.get("drift_search_used"):
            # The speed difference is a steady drift found by the
            # multi-peak drift search, not the offset fit — one
            # retime fixes it; the scattered offset points are
            # chorus repeats, not a wandering tempo.
            row["action"] = ("fix (retime) -- the drift search found a steady tempo drift "
                             f"({r.get('drift_support', 0)} windows support it), so a single "
                             "retime fixes it; the scattered offset points are chorus repeats")
        elif r["n_agree"] < r["n_points"]:
            # At least one of the 7 measured points sits more than
            # 150 ms off the fitted straight line, so the offset
            # curve is not a straight line: a single retime (fix)
            # may not hold it throughout. Repair measures densely
            # and handles a wandering tempo or extra/missing video.
            # (A suspected different version never reaches here —
            # it is caught by the version_mismatch branch above.)
            row["action"] = ("repair -- the offset does not fit one straight line "
                             f"({r['n_agree']} of {r['n_points']} points agree), so a single "
                             "retime may not fix it throughout; repair measures densely and "
                             "handles wandering tempo / extra or missing video")
        else:
            row["action"] = "fix (retime) -- do not just write the middle offset"
    elif r["speed_mismatch"]:
        # Drift 50-100 ms: reported as a mismatch, but a middle offset is
        # fine in practice (ends within ~drift/2 ms). Not a fix priority.
        row["status"] = "small_drift"
        row["action"] = "middle offset ok; fix is optional (drift <=100 ms)"
    elif r.get("offset_unreliable"):
        # 1.23.1: incoherent measure. Reported under low_confidence (an
        # existing status, so the GUI filters and colours keep working)
        # instead of ok/delay_diff/blank_delay, and --write-ini skips it.
        row["status"] = "low_confidence"
        row["action"] = (f"check by hand -- only {r['n_agree']} of {r['n_points']} points agree, "
                         "so the offset is not reliable; try repair (dense measure)")
    elif r["confidence"] < threshold:
        row["status"] = "low_confidence"
        row["action"] = "check by hand; do not auto-write"
    elif ini_status == "missing":
        row["status"] = "no_ini"
        row["action"] = "create song.ini with video_start_time, then apply"
    elif ini_status in ("blank", "no_line"):
        row["status"] = "blank_delay"
        row["action"] = "apply will write it (blank counts as unset)"
    elif ini_status == "set":
        diff = abs(r["offset_ms"] - ini_val)
        row["diff_ms"] = round(diff, 2)
        if diff > 50:
            row["status"] = "delay_diff"
            row["action"] = "re-measured differs >50 ms; apply --force to update"
        else:
            row["status"] = "ok"
            row["action"] = "matches re-measurement within 50 ms"
    # Reviewed folders: still measured above, but the usual flag is
    # replaced so re-audits shrink to folders not yet dealt with.
    # ok / small_drift are already unflagged, so leave those alone.
    if reviewed_note is not None and row["status"] not in ("ok", "small_drift"):
        row["reviewed"] = True
        row["orig_status"] = row["status"]
        row["status"] = "reviewed"
        row["action"] = f"reviewed by hand{f': {reviewed_note}' if reviewed_note else ''} (was {row['orig_status']}; delete {REVIEWED_MARKER} to flag it again)"
    return row


def cmd_audit_review(args):
    """Walk flagged folders one by one and ask what to do with each,
    like bulk-video-search does for downloads. Terminal only: stdin
    must be a terminal, or EOF stops the run. With --report, the
    rows come from a previous audit CSV (no re-measuring); without
    it, folders are audited fresh (or with --use-cache)."""
    root = Path(args.folder)
    rows = []
    if getattr(args, "report", None):
        prev_path = Path(args.report)
        if not prev_path.is_file():
            die(f"Audit report not found: {prev_path}")
        for enc in ("utf-8-sig", "cp1252"):
            try:
                with prev_path.open(newline="", encoding=enc) as f:
                    rows = list(csv.DictReader(f))
                break
            except (UnicodeDecodeError, csv.Error):
                continue
        # Normalise numeric fields for printing (they are strings in CSV).
        for row in rows:
            row["folder"] = row.get("folder", "")
    else:
        for folder in iter_song_folders(root):
            rows.append(audit_row(folder, use_cache=getattr(args, "use_cache", False)))
    if getattr(args, "all", False):
        flagged = rows
    else:
        flagged = [r for r in rows if r.get("status") not in ("ok", "small_drift", "reviewed", "audio_stripped")]
    if not flagged:
        print("No flagged folders to review.")
        return
    print(f"{len(flagged)} flagged folder(s) to review. Per folder: [f]ix, [a]pply, [s]kip, [r]eviewed, [q]uit.")
    if getattr(args, "no_swap", False):
        print("Fix in this run previews only (--no-swap: no swap, no ini write).")
    else:
        print("Fix in this run swaps by default (retimed file replaces video.mp4, original kept as video.originaltiming*.mp4) and writes song.ini.")
    counts = {"fixed": 0, "applied": 0, "skipped": 0, "reviewed": 0}
    for row in flagged:
        folder = Path(row["folder"])
        print(f"\n=== {folder} ===")
        print(f"  status: {row.get('status')}  ini={row.get('ini_status')}" +
              (f" {float(row['ini_ms']):.2f}" if row.get("ini_ms") not in (None, "") else "") +
              (f" measured={float(row['measured_ms']):.2f}" if row.get("measured_ms") not in (None, "") else "") +
              (f" confidence={row.get('confidence')}" if row.get("confidence") not in (None, "") else "") +
              f"  -- {row.get('action', '')}")
        try:
            ans = input("  [f]ix / [a]pply / [s]kip / [r]eviewed / [q]uit (blank = skip): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nStopping review (input ended).")
            break
        if ans in ("q", "quit", "exit"):
            print("Stopping review.")
            break
        if ans in ("r", "reviewed", "review"):
            try:
                (folder / REVIEWED_MARKER).write_text("Reviewed in audit review; delete this file to flag the folder again.\n")
                print(f"  Marked reviewed ({REVIEWED_MARKER}).")
                counts["reviewed"] += 1
            except OSError as e:
                print(f"  Could not write {REVIEWED_MARKER}: {e}")
                counts["skipped"] += 1
            continue
        if ans in ("f", "fix"):
            ns = argparse.Namespace(folder=str(folder), song=None, video=None,
                                    swap=getattr(args, "swap", False),
                                    no_swap=getattr(args, "no_swap", False),
                                    write_ini=getattr(args, "write_ini", False),
                                    force=False, dry_run=False, remeasure=False, no_cache=False)
            try:
                cmd_fix(ns)
                counts["fixed"] += 1
            except SystemExit as e:
                print(f"  Fix failed: {e}")
                counts["skipped"] += 1
            continue
        if ans in ("a", "apply"):
            ns = argparse.Namespace(folder=str(folder), song=None, video=None,
                                    force=True, add_line=True, dry_run=False,
                                    remeasure=False, no_cache=False)
            try:
                cmd_apply(ns)
                counts["applied"] += 1
            except SystemExit as e:
                print(f"  Apply failed: {e}")
                counts["skipped"] += 1
            continue
        counts["skipped"] += 1
    print(f"\nAudit review done: {counts['fixed']} fixed, {counts['applied']} applied, "
          f"{counts['reviewed']} marked reviewed, {counts['skipped']} skipped.")


# ---------------- fix (retime) ----------------

def retime_video(video_path, slope, out_path):
    """Scale video time by 1/(1+slope) so its speed matches the song."""
    setpts = 1.0 / (1.0 + slope)
    atempo = 1.0 + slope
    if not (0.5 <= atempo <= 2.0):
        die(f"Speed change {atempo:.3f}x is outside the safe atempo range; refusing to retime.")
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(video_path),
           "-vf", f"setpts=PTS*{setpts:.6f}",
           "-af", f"atempo={atempo:.6f}",
           *_venc(video_path),
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_path)]
    dur = None
    if ANIM:                     # 1.27.16: encode progress for the GUI's Fix animation (the encode is unchanged)
        try:
            q = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(video_path)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
            dur = float(q.stdout.strip()) * setpts
        except (ValueError, OSError, subprocess.SubprocessError):
            dur = None
        _ANIM_ENC.update(base=0.0, span=1.0)
    p = _ff_run(cmd, dur)
    if p.returncode != 0:
        die(f"ffmpeg retime failed:\n{p.stderr}")
    if ANIM and dur:
        _anim("encode", frac=1.0)
    return setpts, atempo


# ---------------- search ranking (pure, testable) ----------------

def norm_text(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def rank_candidate(entry, artist, song_len):
    """
    entry: dict with title, channel, duration (seconds, may be None), height.
    Returns (tier, tier_name, duration_diff_pct_or_None, score).
    Lower score = better within a tier; tiers are the primary order.
    """
    title = entry.get("title") or ""
    channel = entry.get("channel") or ""
    t = norm_text(title)
    ch = norm_text(channel)
    a = norm_text(artist) if artist else ""
    is_topic = ch.endswith("topic") or channel.strip().lower().endswith("- topic")
    if is_topic:
        return (99, "skip-topic", None, 9999)
    # Word-boundary matching, not substrings: "alive" contains "live",
    # and "unofficial" contains "official", so a plain `in` check put
    # Pearl Jam's "Alive (Official Video)" in the live tier instead of
    # official. norm_text already splits on non-alphanumerics, so a
    # word list is exact here. ("lyric" keeps its substring check on
    # purpose: "lyrics" in a title is a lyric video.)
    words = set(t.split())
    is_official = ((("official video" in t or "official music video" in t)
                    and "unofficial video" not in t
                    and "unofficial music video" not in t)
                   or (a and a in ch and "official" in words
                       and "unofficial" not in words))
    is_live = "live" in words
    is_lyric = "lyric" in t
    if is_official and not is_live and not is_lyric:
        tier, name = 1, "official"
    elif is_live:
        tier, name = 2, "live"
    elif is_lyric:
        tier, name = 3, "lyric"
    else:
        tier, name = 4, "other"
    dur = entry.get("duration")
    diff_pct = None
    penalty = 0.0
    if dur and song_len:
        diff_pct = abs(dur - song_len) / song_len * 100
        # A huge length difference means a different version (extended cut,
        # compilation, etc.) no matter what the title says. Demote it below
        # the normal tiers, otherwise an "official" extended cut would beat
        # a correct-length live/lyric version on tier alone.
        if diff_pct > 50:
            tier, name = 4, "other-long"
            penalty = diff_pct
        else:
            # live versions run long (applause/outros): looser tolerance
            tol = 30 if tier == 2 else 20
            penalty = max(0.0, diff_pct - tol)
    score = tier * 1000 + penalty * 10
    # prefer higher resolution within a tier, slightly
    h = entry.get("height") or 0
    score -= min(h, 1080) / 10000.0
    return (tier, name, diff_pct, score)


def clean_video_url(entry):
    """Return a single-video URL for a search entry, with no playlist
    parameters. A YouTube watch URL can carry &list=... (the album /
    playlist the video was found in), and yt-dlp will download that
    whole playlist unless told otherwise. Stripping it here, plus
    --no-playlist on the download itself, means one video, ever.
    Falls back to the entry's webpage_url unchanged if it has no
    video id to rebuild from."""
    from urllib.parse import urlparse, parse_qs
    url = entry.get("webpage_url") or ""
    vid = entry.get("id") or ""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if "v" in qs:
            return f"https://www.youtube.com/watch?v={qs['v'][0]}"
        if parsed.netloc.endswith("youtu.be") and parsed.path.strip("/"):
            return f"https://youtu.be/{parsed.path.strip('/')}"
    except Exception:
        pass
    if vid and len(str(vid)) == 11:
        return f"https://www.youtube.com/watch?v={vid}"
    return url or (f"https://www.youtube.com/watch?v={vid}" if vid else "")


RED_FLAG_WORDS = ("cover", "karaoke", "reaction", "tutorial", "gameplay",
                  "remix", "slowed", "reverb", "nightcore", "8d", "sped up",
                  "full album", "compilation", "rock band", "guitar hero", "clone hero")


def relevance_score(entry, artist, title, song_len, tier, tier_name, diff_pct):
    """0-100 relevance: how likely this video is the one the user wants,
    from metadata only (before downloading). Tier order is KEPT — this
    score ranks within a tier and shows strength, it does not reorder
    tiers. Returns (score, breakdown_string)."""
    tier_pts = {1: 45, 2: 35, 3: 25, 4: 15}.get(tier, 10)
    if tier_name == "other-long":
        tier_pts = 5
    # Title match: share of song-title words present in the video title.
    t = norm_text(entry.get("title") or "")
    title_tokens = [w for w in norm_text(title or "").split() if len(w) >= 2]
    if title_tokens:
        hit = sum(1 for w in title_tokens if w in t.split())
        title_pts = round(hit / len(title_tokens) * 30)
    else:
        title_pts = 15
    # Duration closeness.
    if diff_pct is None:
        duration_pts = 10
    elif diff_pct <= 5:
        duration_pts = 20
    elif diff_pct <= 10:
        duration_pts = 18
    elif diff_pct <= 20:
        duration_pts = 15
    elif diff_pct <= 30:
        duration_pts = 12
    elif diff_pct <= 50:
        duration_pts = 8
    else:
        duration_pts = 0
    # Channel match.
    ch = norm_text(entry.get("channel") or "")
    a = norm_text(artist) if artist else ""
    if a and a in ch:
        channel_pts = 10
    elif "vevo" in ch:
        channel_pts = 8
    else:
        channel_pts = 0
    # Resolution, small tie-breaker only.
    h = entry.get("height") or 0
    res_pts = 5 if h >= 1080 else (3 if h >= 720 else (1 if h >= 480 else 0))
    # Red-flag penalties, capped.
    flags = [w for w in RED_FLAG_WORDS if w in t]
    flag_pts = -min(20, 10 + 5 * max(0, len(flags) - 1)) if flags else 0
    total = max(0, min(100, tier_pts + title_pts + duration_pts + channel_pts + res_pts + flag_pts))
    parts = [f"{tier_name} {tier_pts}", f"title {title_pts}", f"duration {duration_pts}",
             f"channel {channel_pts}", f"res {res_pts}"]
    if flags:
        parts.append(f"flags {flag_pts} ({', '.join(flags)})")
    return total, " + ".join(parts)


_TITLE_STOP = {"the", "a", "an", "of", "and", "to", "in", "on", "my", "me", "you", "i", "it", "is"}


def _title_words_match(song_title, video_title):
    """True when the video title contains at least one meaningful word
    of the song title (its main part, before any (...) / [...] / ft.).
    Titles with no usable words always match."""
    main = re.split(r"[\(\[]|\bft\.?\b|\bfeat\.?\b", song_title, maxsplit=1, flags=re.IGNORECASE)[0]
    words = [w for w in norm_text(main).split() if len(w) >= 2 and w not in _TITLE_STOP]
    if not words:
        return True
    vt = norm_text(video_title).split()
    vt_joined = "".join(vt)
    return any(w in vt or w in vt_joined for w in words)


def rank_candidates(entries, artist, song_len, title=None):
    ranked = []
    for e in entries:
        # A playlist result (e.g. an album) is not a video for one song,
        # even if its title matches. Skip it entirely, instead of letting
        # it be picked and then downloading the whole playlist.
        if e.get("_type") == "playlist":
            continue
        tier, name, diff_pct, score = rank_candidate(e, artist, song_len)
        if tier == 99:
            continue
        # 1.24.3: a video whose title shares no word with the song's
        # own title (ignoring a "(ft. ...)" / "[...]" part) is another
        # song by the same artist, however official. It drops below
        # every normal tier. KennyHoopla's "hollywood sucks// (Official
        # Video)" was ranked first for "estella//" and was downloaded.
        if title and not _title_words_match(title, e.get("title") or ""):
            score = 5000 + (score - tier * 1000)
            tier, name = 5, "other-song"
        rel, breakdown = relevance_score(e, artist, title, song_len, tier, name, diff_pct)
        ranked.append({**e, "tier": tier, "tier_name": name,
                       "duration_diff_pct": diff_pct, "score": score,
                       "relevance": rel, "relevance_breakdown": breakdown,
                       "clean_url": clean_video_url(e)})
    ranked.sort(key=lambda r: (r["tier"], r["score"]))
    return ranked


# ---------------- CLI ----------------

def resolve_folder_song_video(args):
    folder = Path(args.folder)
    song = Path(args.song) if args.song else None
    video = Path(args.video) if args.video else folder / "video.mp4"
    if song is None:
        song, _vocals, note = find_audio(folder)
        if note:
            print(note)
    return folder, song, video


def cmd_measure(args):
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    if getattr(args, "no_cache", False):
        r = measure(song, video)
    else:
        r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    print(f"Using song:  {song}" + ("  (vocals mode)" if r["vocals_mode"] else ""))
    print(f"Using video: {video}")
    print(f"  song:  {r['song_len']:.1f} s")
    print(f"  video: {r['video_len']:.1f} s")
    print()
    print_result(r)
    print()
    if r.get("offset_unreliable"):
        print("No song.ini value offered: the offset above is not reliable.")
        print("Run 'fix' first to correct the speed, then re-measure for the offset.")
    else:
        print(f"For song.ini: video_start_time = {r['offset_ms']:.2f}")
        if r["offset_ms"] >= 0:
            print(f'Example ffmpeg (delay audio): ffmpeg -i "{video}" -itsoffset {r["offset_ms"]/1000:.5f} -i "{song}" -map 0:v -map 1:a -c:v copy synced.mp4')
        else:
            print(f'Example ffmpeg (delay video): ffmpeg -itsoffset {abs(r["offset_ms"])/1000:.5f} -i "{video}" -i "{song}" -map 0:v -map 1:a -c:v copy synced.mp4')
    # Suggestions only: no file, ini, or cache change here.
    trim = trim_suggestion_for(r)
    if trim is not None:
        print(f"\nTrim suggestion: run 'trim' to cut {trim[0]:.1f} s from the front and {trim[1]:.1f} s from the back.")
        is_vm, vm_reason = is_version_mismatch(r, folder)
        threshold = MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE
        if is_vm:
            print(f"  Note: trim would refuse a suspected different version ({vm_reason}) unless you pass --force.")
        elif r["confidence"] < threshold:
            print(f"  Note: trim would refuse a low-confidence measurement (score {r['confidence']:.1f}, threshold {threshold}) unless you pass --force.")
    if r["speed_mismatch"] and r["drift_ms"] and r["drift_ms"] > FIX_DRIFT_THRESHOLD_S * 1000:
        is_vm, _vm_reason = is_version_mismatch(r, folder)
        if not is_vm:
            print(f"\nFix suggestion: speed mismatch with {r['drift_ms']:.0f} ms drift across the song — run 'fix' to retime the video instead of just writing the middle offset.")
    return r


def cmd_apply(args):
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    ini = folder / "song.ini"
    status_before, old = read_ini_status(ini)
    print(f"Folder: {folder}")
    print(f"song.ini video_start_time before: {status_before}" + (f" ({old:.2f} ms)" if old is not None else ""))
    if getattr(args, "no_cache", False):
        r = measure(song, video)
    else:
        r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    print_result(r, verbose=False)
    if ANIM:
        # each point agrees when it sits on the fitted line (the same 0.15 s test measure() counts with)
        _sl, _ic = r.get("slope"), r.get("intercept")
        _line = (lambda t_: _ic + _sl * t_) if _sl is not None and _ic is not None else (lambda t_: r["offset_ms"] / 1000.0)
        _thr = MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE
        _why = None
        if not args.force:
            if r["confidence"] < _thr and not is_version_mismatch(r, folder)[0]:
                _why = "low"
            elif r.get("offset_unreliable") and not r["speed_mismatch"]:
                _why = "unreliable"
            elif r["speed_mismatch"] and r["drift_ms"] and r["drift_ms"] > FIX_DRIFT_THRESHOLD_S * 1000:
                _why = "speed"
        _anim("sync", old_ms=old, offset_ms=r["offset_ms"], n_agree=r.get("n_agree"), n_points=r.get("n_points"),
              song_len=r.get("song_len"), confidence=r.get("confidence"), unsure=_why is not None, why=_why,
              speed_pct=r.get("speed_pct"), drift_ms=r.get("drift_ms"),
              points=[[t_, e_, abs(e_ - _line(t_)) < INLIER_TOL_S] for t_, e_ in r.get("point_offsets") or []])
    is_vm, vm_reason = is_version_mismatch(r, folder)
    if is_vm:
        print(f"\nWarning: suspected different version ({vm_reason}).")
        print("Writing the middle offset above is still reasonable — it lines up")
        print("the middle section — but do NOT run 'fix' on this folder unless")
        print("you pass --force and are sure it is the same version.")
    elif r["confidence"] < (MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE) and not args.force:
        # Low confidence is warned about by print_result, but a warning
        # alone used to let a nonsense offset (unrelated audio) get
        # written into a blank ini. Refuse, mirroring trim/fix: only
        # --force writes it. A suspected different version keeps its
        # middle-offset exception above, since that write is deliberate.
        threshold = MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE
        print(f"\nRefusing to apply: low confidence (score {r['confidence']:.1f}, "
              f"threshold {threshold}). The files may be different mixes/edits, "
              "or share little audio.")
        print("Check the match by hand, or re-run with --force if you trust it.")
        return
    elif r.get("offset_unreliable") and not r["speed_mismatch"] and not args.force:
        # 1.23.1: an incoherent measure (fewer than 3 of the points
        # agree, no speed difference to explain it) used to be written
        # with only a warning — Drown got 97,998 ms on a 225 s song,
        # and audit then called it ok because it matched itself.
        print(f"\nRefusing to apply: only {r['n_agree']} of {r['n_points']} measurements agreed, "
              "so the offset is not reliable (repetitive audio, a live or different version).")
        print("Try 'repair' (it measures densely), check by hand, or re-run with --force if you trust it.")
        return
    elif r["speed_mismatch"] and r["drift_ms"] and r["drift_ms"] > FIX_DRIFT_THRESHOLD_S * 1000:
        print("\nWarning: speed mismatch with drift "
              f"{r['drift_ms']:.0f} ms across the song. The value above lines things up "
              "in the middle only. Consider 'fix' (retime) instead of just writing this.")
        if not args.force:
            print("Use --force to write the middle offset anyway, or run 'fix' first.")
            return
    # Apply adds the line by default when there is none: no --add-line
    # rerun is needed. (The --add-line flag is kept for compatibility
    # and is now a no-op for apply.)
    # --overwrite is the scoped force: it overwrites a set delay, but
    # it does not bypass the low-confidence / speed-mismatch refusals
    # above (those check args.force only). The GUI audit row Apply
    # uses it, so a row Apply actually writes over a set delay.
    action, old2 = set_ini_delay(ini, r["offset_ms"], force=args.force or getattr(args, "overwrite", False), dry_run=args.dry_run, allow_add=True)
    print(f"\nsong.ini: {action}" + (f" (was {old2:.2f} ms)" if old2 is not None else " (was blank/unset)"))
    _anim("sync_written", action=action, offset_ms=r["offset_ms"])
    if action == "already_set":
        print("That delay is already set. Use --force to overwrite it, or leave it as is.")
    elif action in ("updated", "added"):
        print(f"Wrote: video_start_time = {r['offset_ms']:.2f}  (backup of the previous version: song.ini.bak)")
    elif action == "no_ini":
        print("No song.ini in this folder. Create one with a video_start_time line first.")


def cmd_audit(args):
    root = Path(args.folder)
    rows = []
    for folder in iter_song_folders(root):
        row = audit_row(folder, use_cache=getattr(args, "use_cache", False))
        if getattr(args, "chords", False):
            # 1.23.7: chord check on folders that are not already fine.
            row["chords"] = ""
            if row["status"] not in ("ok", "missing_video", "missing_audio", "no_ini", "audio_stripped"):
                try:
                    row["chords"] = chord_summary(find_stems(folder) or [find_audio(folder)[0]],
                                                  Path(folder) / "video.mp4")
                except (Exception, SystemExit) as e:
                    row["chords"] = f"chords: failed ({e})"
        if getattr(args, "verify", False):
            # 1.24.0: independent check of the delay in song.ini.
            row["verify"] = row["verify_windows"] = row["verify_miss_ms"] = row["verify_drift_ms"] = ""
            if row["ini_status"] == "set" and row["status"] not in ("missing_video", "missing_audio", "audio_stripped"):
                try:
                    v = verify_delay(folder, row["ini_ms"])
                    row["verify"] = v["verdict"]
                    if "windows" in v:
                        row["verify_windows"] = f"{v['windows'][0]}/{v['windows'][1]}"
                        row["verify_miss_ms"] = "" if v["miss_ms"] is None else round(v["miss_ms"], 1)
                        row["verify_drift_ms"] = "" if v["drift_ms"] is None else round(v["drift_ms"], 1)
                except (Exception, SystemExit) as e:
                    row["verify"] = f"failed ({e})"
        rows.append(row)
        print(f"{row['folder']}: {row['status']}  "
              f"ini={row['ini_status']}" +
              (f" {row['ini_ms']:.2f}" if row['ini_ms'] is not None else "") +
              (f" measured={row['measured_ms']:.2f}" if row['measured_ms'] is not None else "") +
              (f" diff={row['diff_ms']:.2f}" if row['diff_ms'] is not None else "") +
              (f" drift={row['drift_ms']:.0f}ms" if row['drift_ms'] else "") +
              (f" trim: {row['trim_hint']}" if row.get('trim_hint') else "") +
              f"  -- {row['action']}" +
              (f"  [{row['chords']}]" if row.get("chords") else "") +
              (f"  [verify: {row['verify']} {row['verify_windows']} windows land, "
               f"typical miss {row['verify_miss_ms']} ms, drift {row['verify_drift_ms']} ms]"
               if row.get("verify") else ""))
    if args.report:
        out = Path(args.report)
        # UTF-8 with a BOM: the folder names in real libraries hold
        # characters cp1252 cannot encode (e.g. the full-width slash
        # U+FF0F in "Prelude／Angry Young Man"), and opening without
        # an encoding lets Windows default to cp1252, which crashed
        # the write partway and left a truncated report. The BOM
        # also makes Excel open it correctly. Readers already try
        # utf-8-sig first (GUI parse_report, --diff, audit-review).
        with out.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else
                               ["folder", "audio", "video", "ini_status", "ini_ms", "measured_ms",
                                "diff_ms", "confidence", "speed_mismatch", "drift_ms", "status", "action"])
            w.writeheader()
            w.writerows(rows)
        print(f"\nReport written to {out}")
    if getattr(args, "diff", None):
        prev_path = Path(args.diff)
        prev = {}
        if prev_path.is_file():
            for enc in ("utf-8-sig", "cp1252"):
                try:
                    with prev_path.open(newline="", encoding=enc) as f:
                        for prow in csv.DictReader(f):
                            prev[prow.get("folder", "")] = prow
                    break
                except (UnicodeDecodeError, csv.Error):
                    continue
        changed = []
        for row in rows:
            prow = prev.get(row["folder"])
            if prow is None:
                changed.append((row, None, None))
            else:
                old_status, old_meas = prow.get("status", ""), prow.get("measured_ms", "")
                new_meas = f"{row['measured_ms']:.2f}" if row["measured_ms"] is not None else ""
                if old_status != row["status"] or old_meas != new_meas:
                    changed.append((row, old_status, old_meas))
        print(f"\nChanged since {prev_path}: {len(changed)} folder(s).")
        for row, old_status, old_meas in changed:
            if old_status is None:
                print(f"  NEW: {row['folder']}: {row['status']}")
            else:
                print(f"  {row['folder']}: {old_status} -> {row['status']}"
                      + (f" (measured {old_meas} -> {row['measured_ms']:.2f})" if row["measured_ms"] is not None else ""))
    if args.write_ini:
        print("\n--write-ini: writing blank delays with a clean, high-confidence measurement.")
        print("Large speed-mismatch and low-confidence folders are skipped (run 'fix' / check by hand).")
        print("Small drift (<=100 ms) counts as clean enough for a middle offset.")
        print("Reviewed folders are skipped (delete reviewed.txt to write them again).")
        for row in rows:
            if row["ini_status"] not in ("blank", "no_line") or row["measured_ms"] is None:
                continue
            if row.get("reviewed"):
                continue
            if row["status"] in ("speed_mismatch", "version_mismatch", "low_confidence", "measure_failed"):
                continue
            # small_drift bypasses the low_confidence status above (speed is
            # checked first), so still require a minimum confidence for bulk writes
            if row["confidence"] is not None and row["confidence"] < 5:
                continue
            folder = Path(row["folder"])
            ini = folder / "song.ini"
            action, _old = set_ini_delay(ini, row["measured_ms"], force=False, dry_run=args.dry_run, allow_add=True)
            print(f"{folder}: {action} -> video_start_time = {row['measured_ms']:.2f}")
    n_flag = sum(1 for r in rows if r["status"] not in ("ok", "small_drift", "reviewed", "audio_stripped"))
    n_reviewed = sum(1 for r in rows if r["status"] == "reviewed")
    print(f"\n{len(rows)} song folder(s), {n_flag} flagged"
          + (f", {n_reviewed} reviewed." if n_reviewed else "."))


def _next_backup_name(folder, stem):
    """Next name in a backup stack: video.<stem>.mp4 first, then
    video.<stem>1.mp4, video.<stem>2.mp4, ... Stems are 'orig'
    (trim, and old fix swaps) and 'originaltiming' (fix swaps)."""
    folder = Path(folder)
    base = folder / f"video.{stem}.mp4"
    if not base.exists():
        return base
    i = 1
    while (folder / f"video.{stem}{i}.mp4").exists():
        i += 1
    return folder / f"video.{stem}{i}.mp4"


def _backup_family(path):
    name = Path(path).name
    if name.startswith("video.originaltiming"):
        return "originaltiming"
    if name.startswith("video.orig"):
        return "orig"
    return None


def _latest_backup(folder):
    """Latest backup across both stacks, by modification time:
    that is the video that was current just before the last swap,
    whether that swap was a trim (orig) or a fix (originaltiming)."""
    candidates = []
    folder = Path(folder)
    if not folder.is_dir():
        return None
    for fp in folder.iterdir():
        if not fp.is_file():
            continue
        if re.fullmatch(r"video\.orig\d*\.mp4", fp.name, re.IGNORECASE) or \
           re.fullmatch(r"video\.originaltiming\d*\.mp4", fp.name, re.IGNORECASE):
            candidates.append(fp)
    if not candidates:
        return None
    return max(candidates, key=lambda fp: (fp.stat().st_mtime, fp.name))


def _swap_in(folder, current_video, new_file, backup_stem):
    """Move current_video.mp4 to the next backup name in the given
    stack, then move new_file in as video.mp4. Returns the backup."""
    backup = _next_backup_name(folder, backup_stem)
    shutil.move(str(current_video), str(backup))
    shutil.move(str(new_file), str(current_video))
    return backup


def _resolve_swap(args):
    """Swap is now the default for trim and fix. --no-swap is the
    preview escape (new file only, video.mp4 untouched, no ini
    write). --swap is kept for compatibility and means the same
    as the default. Passing both is an error."""
    if getattr(args, "no_swap", False) and getattr(args, "swap", False):
        die("Pass --swap or --no-swap, not both.")
    if getattr(args, "no_swap", False):
        return False
    return True


def _fix_anim(stage, r=None, **kw):
    """1.27.16: Fix's progress for the GUI's animation (YARG_ANIM=1 only; nothing else changes)."""
    if not ANIM:
        return
    d = dict(kw, stage=stage)
    if r is not None:
        d.update(slope=r.get("slope"), speed_pct=r.get("speed_pct"), direction=r.get("speed_direction"),
                 drift_ms=r.get("drift_ms"), offset_ms=r.get("offset_ms"), n_agree=r.get("n_agree"),
                 n_points=r.get("n_points"), song_len=r.get("song_len"), mismatch=bool(r.get("speed_mismatch")),
                 points=[[float(a), float(b)] for a, b in (r.get("point_offsets") or [])])
    _anim("fix", **d)


def cmd_fix(args):
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    do_swap = _resolve_swap(args)
    if getattr(args, "no_cache", False):
        r = measure(song, video)
    else:
        r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    print_result(r, verbose=False)
    if ANIM:
        _st0, _ini0 = read_ini_status(Path(folder) / "song.ini")
        _fix_anim("measured", r, old_ms=_ini0)
    is_vm, vm_reason = is_version_mismatch(r, folder)
    if is_vm and not args.force:
        _fix_anim("refused", why=f"suspected different version ({vm_reason}), so it isn't retimed")
        print(f"\nRefusing to retime: suspected different version ({vm_reason}).")
        print("Retiming a different version stretches the wrong content and can")
        print("make sync worse than the middle offset above. Apply that middle")
        print("offset instead, or search for a matching video version.")
        print("If you are sure you want to retime anyway, re-run with --force.")
        return
    if is_vm and args.force:
        print(f"\n--force: retiming despite suspected different version ({vm_reason}).")
    if not r["speed_mismatch"] and not args.force:
        _fix_anim("nothing", why="no speed mismatch: nothing to retime")
        print("\nNo speed mismatch detected. No retime needed; use 'apply' to write the offset above.")
        return
    if r["speed_mismatch"] and r["drift_ms"] and r["drift_ms"] <= FIX_DRIFT_THRESHOLD_S * 1000 and not args.force:
        _fix_anim("nothing", why=f"the drift is only {r['drift_ms']:.0f} ms, below the "
                                 f"{FIX_DRIFT_THRESHOLD_S*1000:.0f} ms that is worth a retime")
        print(f"\nDrift is {r['drift_ms']:.0f} ms, below the {FIX_DRIFT_THRESHOLD_S*1000:.0f} ms retime threshold. "
              "A middle offset is probably fine for a background video.")
        print("Use --force to retime anyway.")
        return
    if args.dry_run:
        print(f"Dry run: would write video.retimed.mp4, then re-measure it.")
        if do_swap:
            print("Dry run: would move video.mp4 to the next video.originaltiming*.mp4 backup and put the retimed file in as video.mp4, then force-write the new offset to song.ini.")
        else:
            print("Dry run: --no-swap, so video.mp4 and song.ini would be left alone; only video.retimed*.mp4 would be written.")
        return
    if r["slope"] is None:
        _fix_anim("refused", why="no speed could be fitted from the measurements")
        print("Could not fit a speed slope from the envelope measurements; cannot retime reliably.")
        return
    # Iterate: the first slope estimate (from envelopes, often only a few
    # points agreeing on a fast mismatch) is approximate. A second pass on
    # the retimed video usually converges to within a few ms, as tested
    # on a synthetic 2% mismatch (first pass: 56 ms residual drift;
    # second pass: no mismatch, 2 ms from the true offset).
    # Cap at 3 passes; each pass re-encodes, so stop as soon as it is clean.
    source = video
    target = video
    r2 = r
    verified = False
    for passes in range(1, 4):
        slope = r2["slope"]
        pct = r2["speed_pct"] if r2["speed_pct"] is not None else abs(slope) * 100
        direction = r2["speed_direction"] or ("slower" if slope > 0 else "faster")
        print(f"\nPass {passes}: retiming by slope {slope:+.5f} "
              f"(video runs {pct:.2f}% {direction} than the song)...")
        out = folder / "video.retimed.mp4" if do_swap else folder / f"video.retimed{passes}.mp4"
        _fix_anim("pass", n=passes, slope=slope, speed_pct=pct, direction=direction)
        setpts, atempo = retime_video(source, slope, out)
        print(f"  setpts factor {setpts:.6f}, atempo {atempo:.6f} -> {out}")
        target = out
        if do_swap:
            backup = _swap_in(folder, source, out, "originaltiming")
            print(f"  Swapped: previous -> {backup.name}, retimed -> video.mp4")
            target = video
        print(f"Re-measuring after pass {passes}...")
        r2 = measure(song, target)
        print_result(r2, verbose=False)
        _fix_anim("remeasured", r2, n=passes)
        if not r2["speed_mismatch"] and r2["n_agree"] >= 3:
            print(f"\nRetime verified after {passes} pass(es): no speed mismatch in the retimed video.")
            verified = True
            break
        if not r2["speed_mismatch"]:
            # No flag, but the re-measurement is incoherent: it
            # cannot detect a remaining mismatch (the tempo ratio
            # reads ~1.0 by construction after retiming by it), so
            # the retime is unverified and the offset is not to be
            # trusted. Do not try another pass — there is no reliable
            # slope to retime by — and do not write song.ini.
            print(f"\nCannot verify the retime: only {r2['n_agree']} of {r2['n_points']} measurements "
                  "agreed after retiming, so a remaining speed mismatch would not show up.")
            break
        print(f"  Still mismatched after pass {passes} (drift {r2['drift_ms']:.0f} ms).")
        source = target
    else:
        # loop exhausted without a clean measurement
        pass
    residual_ok = verified or (r2["speed_mismatch"] and r2["drift_ms"] is not None and r2["drift_ms"] <= FIX_DRIFT_THRESHOLD_S * 1000)
    if not residual_ok:
        _fix_anim("refused", why="the retime could not be verified, so song.ini was not written"
                  if not r2["speed_mismatch"] else f"the retimed video still drifts {r2['drift_ms']:.0f} ms, "
                  "so song.ini was not written")
        if not r2["speed_mismatch"]:
            print("\nNot writing song.ini: the retime could not be verified (see above).")
        else:
            print(f"\nWarning: retimed video still shows a large speed mismatch (drift {r2['drift_ms']:.0f} ms). Not writing song.ini.")
        print("Your original is still available as video.originaltiming*.mp4 (if swapped).")
        return
    if r2["speed_mismatch"]:
        print(f"\nRetime verified within tolerance: residual drift {r2['drift_ms']:.0f} ms (<=100 ms), "
              f"so the middle offset is off by at most ~{r2['drift_ms']/2:.0f} ms at the ends.")
    # If the retimed file was swapped in as video.mp4, the final
    # measurement is now the cache for that video — save it so the
    # next apply/audacity does not re-measure.
    if do_swap and not getattr(args, "no_cache", False):
        try:
            save_cache(folder, song, video, r2)
        except Exception:
            pass
    if do_swap:
        ini = folder / "song.ini"
        action, old = set_ini_delay(ini, r2["offset_ms"], force=True, dry_run=False, allow_add=True)
        _fix_anim("done", offset_ms=r2["offset_ms"], drift_ms=r2.get("drift_ms") if r2["speed_mismatch"] else 0.0)
        print(f"song.ini: {action} -> video_start_time = {r2['offset_ms']:.2f}" +
              (f" (was {old:.2f} ms)" if old is not None else " (was blank/unset)"))
    elif args.write_ini:
        print("song.ini was NOT written: with --no-swap, video.mp4 is unchanged, so the")
        print("retimed file's offset would be wrong for it. Run without --no-swap,")
        print(f"or write this value only after swapping: video_start_time = {r2['offset_ms']:.2f}")
    else:
        print(f"Value for the retimed video: video_start_time = {r2['offset_ms']:.2f}")


TRIM_BUFFER_S = 10.0  # maximum seconds kept before/after the song audio in a trimmed video


def _keyframe_before(video_path, t):
    """Timestamp (seconds) of the last video keyframe at or before t,
    or 0.0 if none is found / the probe fails. Used by trim_video:
    a stream copy can only start on a keyframe."""
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0",
             "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0",
             str(video_path)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return 0.0
    if probe.returncode != 0:
        return 0.0
    best = 0.0
    for line in (probe.stdout or "").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < 2 or "K" not in parts[1]:
            continue
        try:
            pts = float(parts[0])
        except ValueError:
            continue
        if pts <= t and pts >= best:
            best = pts
    return best


def trim_video(video_path, start_s, end_s, out_path):
    """Stream-copy cut of [start_s, end_s] from a video: both streams
    copied as-is, so the result is always smaller than the original
    (seconds removed, same encode — no CRF 18 re-encode inflating it)
    and the cut is fast. The front cut lands on the nearest keyframe
    at or before start_s (usually up to ~2 s early for YouTube
    videos), so a little extra video is kept at the front; the caller
    re-measures afterwards, which corrects the offset for that. The
    back cut is exact: -to is an output timestamp, so the output ends
    at end_s regardless of keyframes."""
    kf = _keyframe_before(video_path, start_s)
    if kf > 0:
        print(f"  (front cut starts at the nearest keyframe, {kf:.2f} s — "
              f"{start_s - kf:.2f} s before the target; the re-measure below corrects the offset)")
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-ss", f"{kf:.3f}", "-i", str(video_path),
           "-to", f"{end_s - kf:.3f}",
           "-c:v", "copy", "-c:a", "copy",
           "-movflags", "+faststart", str(out_path)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        die(f"ffmpeg trim failed:\n{p.stderr}")
    return kf


def trim_suggestion_for(r):
    """(cut_front_s, cut_back_s) if trim would actually act, else None.
    Same rules as cmd_trim: either side over the 10 s buffer and at
    least 1 s saved in total. Used by measure (as a suggestion) and
    audit (as a hint); neither changes any file. Returns None when the
    offset is unreliable (1.16.4) — a trim cut from a false offset
    would cut the wrong amount."""
    if r.get("offset_unreliable"):
        return None
    start_v, end_v = song_video_window(r)
    left_extra = start_v
    right_extra = r["video_len"] - end_v
    if left_extra <= TRIM_BUFFER_S and right_extra <= TRIM_BUFFER_S:
        return None
    trim_start = max(0.0, start_v - TRIM_BUFFER_S)
    trim_end = min(r["video_len"], end_v + TRIM_BUFFER_S)
    if trim_start + (r["video_len"] - trim_end) < 1.0:
        return None
    return trim_start, r["video_len"] - trim_end


def song_video_window(r):
    """Where the song file's audio sits inside the video, as
    (start_v, end_v) in video seconds, from the alignment fit.
    With a fitted slope, song time t maps to video time
    intercept + (1 + slope) * t; without a usable fit, the global
    offset is used and the song is assumed to run at video speed.
    Both ends are clamped to the video length."""
    song_len, video_len = r["song_len"], r["video_len"]
    if r.get("slope") is not None and r.get("n_agree", 0) >= 3:
        start = r["intercept"]
        end = r["intercept"] + (1.0 + r["slope"]) * song_len
    else:
        start = r["offset_ms"] / 1000.0
        end = start + song_len
    start = max(0.0, min(video_len, start))
    end = max(0.0, min(video_len, end))
    return start, end


def cmd_trim(args):
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    do_swap = _resolve_swap(args)
    if getattr(args, "no_cache", False):
        r = measure(song, video)
    else:
        r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    print_result(r, verbose=False)
    # 1.23.4: trim works from the delay the folder is ACTUALLY synced
    # with. Before, it re-measured, cut around the measured window and
    # force-wrote the re-measured offset, so a hand-set or verified
    # video_start_time (or one a repair wrote from its dense median)
    # was silently replaced by whatever the standard measure said —
    # wrong by 178 ms on Radiohead - Creep, by seconds on KISS. Now:
    # --offset MS, else the set song.ini value, else (blank ini, or
    # --use-measured) the measurement as before. With a given offset
    # the stream-copy cut moves the picture by exactly the front-cut
    # keyframe time, so the new offset is computed (offset - cut), not
    # re-measured; the re-measure is still printed as a cross-check.
    ini_status, ini_val = read_ini_status(folder / "song.ini")
    base_ms = None
    base_src = "measured"
    if getattr(args, "offset", None) is not None:
        base_ms, base_src = float(args.offset), "--offset"
    elif ini_status == "set" and not getattr(args, "use_measured", False):
        base_ms, base_src = float(ini_val), "song.ini"
    if base_ms is not None:
        print(f"\nTrimming around video_start_time = {base_ms:.2f} ms (from {base_src}); "
              f"the measurement above is only used for the song and video lengths.")
        if r.get("speed_mismatch") and r.get("drift_ms") and r["drift_ms"] > FIX_DRIFT_THRESHOLD_S * 1000:
            print(f"  Note: the measurement reports {r['drift_ms']:.0f} ms of drift; trim assumes the video "
                  "already runs at the song's speed (true after fix/repair). Repair first if it does not.")
        r = dict(r)
        r["offset_ms"] = base_ms
        r["slope"] = None  # window from the given offset at song speed
    is_vm, vm_reason = is_version_mismatch(r, folder) if base_ms is None else (False, None)
    if is_vm and not args.force:
        print(f"\nRefusing to trim: suspected different version ({vm_reason}).")
        print("Trim points come from the alignment fit, and a different")
        print("version's fit can put the song's start/end in the wrong place,")
        print("so trimming could cut real song content. Re-run with --force")
        print("only if you are sure the fit is right.")
        return
    if is_vm and args.force:
        print(f"\n--force: trimming despite suspected different version ({vm_reason}).")
    threshold = MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE
    if base_ms is None and r["confidence"] < threshold and not args.force:
        print(f"\nRefusing to trim: low confidence (score {r['confidence']:.1f}, "
              f"threshold {threshold}). A shaky fit could cut song content.")
        print("Check the match by hand, or re-run with --force if you trust it.")
        return
    start_v, end_v = song_video_window(r)
    left_extra = start_v
    right_extra = r["video_len"] - end_v
    print(f"\nSong audio sits at {start_v:.1f} s to {end_v:.1f} s inside a {r['video_len']:.1f} s video "
          f"(extra before: {left_extra:.1f} s, extra after: {right_extra:.1f} s).")
    if left_extra <= TRIM_BUFFER_S and right_extra <= TRIM_BUFFER_S:
        print(f"Nothing to trim: neither side has more than {TRIM_BUFFER_S:.0f} s of extra video.")
        return
    trim_start = max(0.0, start_v - TRIM_BUFFER_S)
    trim_end = min(r["video_len"], end_v + TRIM_BUFFER_S)
    # Measurement noise is a few ms, so a trimmed window that would
    # save less than 1 s in total is not worth trimming (and
    # would otherwise trigger a pointless second trim pass).
    if trim_start + (r["video_len"] - trim_end) < 1.0:
        print(f"Nothing meaningful to trim: keeping the 10 s buffers would save "
              f"less than 1 s in total.")
        return
    print(f"Keeping {trim_start:.1f} s to {trim_end:.1f} s "
          f"(up to {TRIM_BUFFER_S:.0f} s before/after the song audio), "
          f"cutting {trim_start:.1f} s from the front and {r['video_len'] - trim_end:.1f} s from the end.")
    out = folder / "video.trimmed.mp4"
    if args.dry_run:
        print(f"Dry run: would write {out.name}, then re-measure it.")
        if do_swap:
            print("Dry run: would move video.mp4 to the next video.orig*.mp4 backup and put the trimmed file in as video.mp4, then force-write the new offset to song.ini.")
        else:
            print("Dry run: --no-swap, so video.mp4 and song.ini would be left alone; only video.trimmed.mp4 would be written.")
        return
    old_size = video.stat().st_size if video.is_file() else 0
    kf = trim_video(video, trim_start, trim_end, out)
    print(f"Wrote {out.name} ({out.stat().st_size / 1e6:.1f} MB, was {old_size / 1e6:.1f} MB).")
    target = out
    if do_swap:
        backup = _swap_in(folder, video, out, "orig")
        print(f"Swapped: previous -> {backup.name}, trimmed -> video.mp4")
        target = video
    print("Re-measuring the trimmed video...")
    r2 = measure(song, target)
    print_result(r2, verbose=False)
    new_ms = r2["offset_ms"]
    if base_ms is not None:
        # The picture moved by exactly the front cut (a keyframe).
        new_ms = base_ms - kf * 1000.0
        print(f"New offset from {base_src}: {base_ms:.2f} - {kf * 1000.0:.2f} (front cut) = {new_ms:.2f} ms "
              f"(re-measure says {r2['offset_ms']:.2f} ms)")
        if abs(r2["offset_ms"] - new_ms) > 50 and not r2.get("offset_unreliable"):
            print("  Warning: the re-measure differs from the computed value by more than 50 ms. "
                  "The computed value is written (it keeps your sync); check the folder if "
                  "you did not expect a difference.")
        r2 = dict(r2)
        r2["offset_ms"] = new_ms
    if do_swap and not getattr(args, "no_cache", False):
        try:
            save_cache(folder, song, video, r2)
        except Exception:
            pass
    if do_swap:
        ini = folder / "song.ini"
        action, old = set_ini_delay(ini, new_ms, force=True, dry_run=False, allow_add=True)
        print(f"song.ini: {action} -> video_start_time = {new_ms:.2f}" +
              (f" (was {old:.2f} ms)" if old is not None else " (was blank/unset)"))
    elif args.write_ini:
        print("song.ini was NOT written: with --no-swap, video.mp4 is unchanged, so the")
        print("trimmed file's offset would be wrong for it. Run without --no-swap,")
        print(f"or write this value only after swapping: video_start_time = {new_ms:.2f}")
    else:
        print(f"Value for the trimmed video: video_start_time = {new_ms:.2f}")


def _describe_plan(plan, dense):
    """One-line summary of what a plan will do, for the log."""
    kind = plan["kind"]
    if kind == "constant":
        return (f"constant speed difference (slope {plan['slope']:+.5f}, "
                f"{abs(plan['slope'])*100:.2f}%): one retime, same as fix")
    parts = []
    if plan["steps"]:
        for s in plan["steps"]:
            if s["kind"] == "cut":
                parts.append(f"cut {s['delta']:.1f} s of extra video at {mmss(s['t'])}")
            else:
                parts.append(f"pad {abs(s['delta']):.1f} s at {mmss(s['t'])}")
    if kind in ("warp", "mixed"):
        parts.append("retime sections by their local speed")
    return "; ".join(parts) if parts else "no change needed"


def _folder_background(folder):
    """The folder's existing background image (album-art still),
    or None. Checked in the order the album art flow writes them."""
    for ext in (".jpg", ".jpeg", ".png"):
        p = Path(folder) / ("background" + ext)
        if p.is_file():
            return p
    return None


def _folder_album_picture(folder):
    """The song's own album cover (album.png/.jpg/.jpeg), or None."""
    for name in ("album.png", "album.jpg", "album.jpeg"):
        p = Path(folder) / name
        if p.is_file() and min(_image_size(p) or (0, 0)) > 0:      # a damaged file reads as 0 x 0
            return p
    return None


_EDITION = re.compile(r"(?i)\b(deluxe|remaster(ed)?|edition|version|expanded|anniversary|bonus|explicit|reissue|mono|stereo)\b")


def _same_album(candidates, artist, album):
    """The first iTunes album that has both the artist and the album of
    song.ini, or None. Case, accents and punctuation don't count. An
    exact name wins; a named edition of the album is the second choice."""
    def norm(x):
        x = unicodedata.normalize("NFKD", (x or "").casefold()).replace("&", " and ")
        x = " ".join(re.findall(r"\w+", "".join(c for c in x if not unicodedata.combining(c)).replace("'", "").replace("\u2019", "")))
        return x[4:] if x.startswith("the ") else x
    a, b = norm(artist), norm(album)
    if not a or not b:
        return None
    mine = [c for c in candidates if norm(c.get("artistName")) == a]
    names = [re.sub(r"(?i)\s+-\s+(single|ep)$", "", c.get("collectionName") or "") for c in mine]
    for c, n in zip(mine, names):
        if norm(n) == b:
            return c
    for c, n in zip(mine, names):
        m = re.match(r"(.+?)\s*[(\[](.+)[)\]]$", n)
        if m and norm(m[1]) == b and _EDITION.search(m[2]):
            return c
    return None


def _image_size(path):
    """(width, height) of an image file via ffprobe, or None when it
    cannot be read. Used to tell a square album cover (which the
    pad wallpaper-izes) from a background already in the video's
    aspect ratio (used as-is)."""
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        w, h = (probe.stdout or "").strip().split(",")
        return int(w), int(h)
    except Exception:
        return None


def _pad_wallpaper(cover, size, out):
    """Build a wallpaper still from a square album cover at the
    video's frame size, the same treatment as the non-animated
    albumart still: the cover scaled to fill the frame and heavily
    blurred as the background, with the sharp square cover centred
    on top. Returns True on success (and leaves the still at out),
    False when the build fails, so the caller can fall back to
    using the cover as-is (the old scale-and-crop)."""
    w, h = size.split("x")
    filt = (f"[0:v]split[a][b];"
            f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},gblur=sigma=40[bg];"
            f"[b]scale={h}:{h}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(cover),
           "-filter_complex", filt, "-frames:v", "1", "-q:v", "2", str(out)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return p.returncode == 0 and Path(out).is_file()


def _resolve_pad_cover(args, folder):
    """Cover image for pad-cover mode, or None. Precedence:
    --pad-image, then the folder's background image, then the
    song's own album picture, then an iTunes fetch by ini
    artist/album, only when both match (another artist's cover is
    worse than a freeze). A fetched cover is a temp file the caller
    deletes after the assembly; the other two are files the user
    already has, left in place."""
    if getattr(args, "pad_image", None):
        p = Path(args.pad_image)
        if p.is_file():
            return p
        print(f"  Warning: --pad-image {p} not found; falling back to the folder background / iTunes.")
    bg = _folder_background(folder)
    if bg is not None:
        return bg
    own = _folder_album_picture(folder)
    if own is not None:
        return own
    artist, _title = read_ini_meta(folder / "song.ini")
    album = read_ini_album(folder / "song.ini")
    if not album or not artist:
        print("  No artist or album line in song.ini, so the cover cannot be fetched from iTunes.")
        return None
    best = _same_album(_album_candidates(artist, album, "us", limit=200), artist, album)
    if best is None:
        print(f"  iTunes has no album '{album}' by {artist}, so no cover is used.")
        return None
    artwork_url = best.get("artworkUrl100")
    if not artwork_url:
        print(f"  iTunes has no cover URL for '{best.get('collectionName')}'.")
        return None
    print(f"  Fetching the cover for '{best.get('collectionName')}' from iTunes for the pad interlude...")
    import urllib.request
    fd, cover_path = tempfile.mkstemp(suffix=".jpg", prefix="yarg_pad_cover_")
    os.close(fd)
    try:
        req = urllib.request.Request(_artwork_url_1200(artwork_url), headers={"User-Agent": ART_UA})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
        with open(cover_path, "wb") as f:
            f.write(data)
    except Exception as e:
        print(f"  Could not download the cover ({e}); padding with a freeze instead.")
        try:
            os.unlink(cover_path)
        except OSError:
            pass
        return None
    return Path(cover_path)


def _run_edit(args, folder, song, video, dense, plan, label):
    """Build the repaired video from a plan, verify it densely, and
    swap it in (with the original kept as video.orig*.mp4) only if
    the verification says it is flat or better than before. Returns
    True when swapped. The output is built to video.repaired.mp4
    first, so a failed verification leaves video.mp4 untouched."""
    do_swap = _resolve_swap(args)
    # Pad mode: black wins; otherwise the cover interlude is the
    # default — the folder's background image when there is one,
    # else a fetch from iTunes (see _resolve_pad_cover); freeze is
    # the fallback when no cover can be found. --pad-cover is kept
    # for compatibility and now changes nothing.
    if getattr(args, "pad_black", False):
        pad_mode = "black"
    else:
        pad_mode = "cover"
    print(f"\n{label}: {_describe_plan(plan, dense)}")
    before_spread, _med = _dense_spread(dense)
    before_coverage = _kept_coverage(dense)
    if before_spread is not None:
        print(f"  dense spread before: {before_spread*1000:.0f} ms across {len(dense['trusted'])} trusted windows "
              f"(kept points cover {before_coverage * 100:.0f}% of the song)")
    pieces = plan_pieces(plan, dense)
    if args.dry_run:
        print("Dry run: would build the repaired video from "
              f"{len([p for p in pieces if p['kind'] == 'content'])} content piece(s) and "
              f"{len([p for p in pieces if p['kind'] == 'pad'])} pad(s), then verify it.")
        if do_swap:
            print("Dry run: would move video.mp4 to the next video.orig*.mp4 backup and put the repaired file in as video.mp4, then force-write the new offset to song.ini.")
        else:
            print("Dry run: --no-swap, so video.mp4 and song.ini would be left alone; only video.repaired.mp4 would be written.")
        return False
    # Resolve the cover after the dry-run check above, so a dry run
    # never hits the network for an iTunes fetch.
    cover = None
    fetched_cover = None
    wallpaper = None
    if pad_mode == "cover":
        cover = _resolve_pad_cover(args, folder)
        if cover is None:
            print("  No album cover available for the pad interlude; freezing instead.")
            pad_mode = "freeze"
        elif cover.name.startswith("yarg_pad_cover_"):
            fetched_cover = cover
        if cover is not None:
            # A folder background is already a 16:9 wallpaper, so
            # it is used as-is. A square cover (an iTunes fetch, or
            # --pad-image) is built into a wallpaper once per
            # repair, at the video's frame size — the same blurred
            # background + sharp square centred on top as the
            # non-animated albumart still — so every pad fades to
            # the same still instead of a cropped zoom of the cover.
            # A cover already in the video's aspect ratio is used
            # as-is too (an explicit wallpaper via --pad-image).
            bg = _folder_background(folder)
            is_background = (bg is not None
                             and Path(cover).resolve() == bg.resolve())
            if not is_background:
                size = _video_size(video)
                vw, vh = (int(x) for x in size.split("x"))
                dims = _image_size(cover)
                if dims is not None and abs(dims[0] / dims[1] - vw / vh) > 0.02:
                    fd, wp = tempfile.mkstemp(suffix=".jpg", prefix="yarg_pad_wallpaper_")
                    os.close(fd)
                    if _pad_wallpaper(cover, size, wp):
                        wallpaper = Path(wp)
                        cover = wallpaper
                    else:
                        print("  Warning: could not build the pad wallpaper; using the cover as-is.")
                        try:
                            os.unlink(wp)
                        except OSError:
                            pass
    try:
        if dense.get("anchors"):
            # 1.27.7: anchored repairs dissolve a cut the video has no camera cut to hide in
            pieces = _add_dissolves(video, pieces, dense["video_len"])
            pieces = _mark_slowmo(pieces, dense.get("slowmo"))
        out = _assemble_repaired(folder, video, pieces, dense["video_len"], pad_mode, cover=cover)
    finally:
        if fetched_cover is not None:
            try:
                fetched_cover.unlink(missing_ok=True)
            except OSError:
                pass
        if wallpaper is not None:
            try:
                wallpaper.unlink(missing_ok=True)
            except OSError:
                pass
    print(f"Wrote {out.name} ({out.stat().st_size / 1e6:.1f} MB).")
    # 1.23.1: the dense verification below only listens to the audio
    # track. YARG shows the picture, so first check that the picture
    # and the audio in the repaired file are the same length; if they
    # are not, a piece encoded the wrong amount of video and the sync
    # the audio verifies is not what will be seen.
    v_len, a_len = _stream_durations(out)
    if v_len is not None and a_len is not None and abs(v_len - a_len) > STREAM_LEN_TOL_S:
        print(f"\nThe repaired file's picture is {v_len:.2f} s long but its audio is {a_len:.2f} s "
              "— the pieces did not encode cleanly, so the picture would be out of sync. "
              "Not swapping it in; the original video.mp4 is untouched. "
              f"The attempt is left as {out.name} for inspection, or delete it with cleanup.")
        return False
    anchor_ini, anchor_used = None, False
    if dense.get("anchors"):
        verdict_a = _anchor_meet_check(video, out, dense["anchors"], pieces)
        if verdict_a is None:
            print("\nREFUSED: the repaired video misses your anchors (see the frame check above). "
                  "Not swapping it in; the original video.mp4 is untouched. "
                  f"The attempt is left as {out.name} for inspection.")
            return False
        anchor_ini = verdict_a
    print("Verifying the repaired video with a dense re-measure...")
    ok, improved, after_spread, after_offset_ms, after_coverage = _verify_repaired(
        song, out, before_spread, stems=dense.get("stems"))
    if anchor_ini is not None and (after_coverage < VERIFY_MIN_COVERAGE or after_offset_ms is None
                                   or not (ok or improved)):
        # 1.27.2: the audio could not judge it (a different recording, a live take): the anchors decide
        print(f"  The audio check could not judge it (it covers {after_coverage * 100:.0f}% of the song), but "
              f"the repaired video meets every anchor you set: using it.")
        ok, after_coverage, after_offset_ms = True, 1.0, anchor_ini
        anchor_used = True
    if after_spread is not None:
        print(f"  dense spread after: {after_spread*1000:.0f} ms "
              f"(kept points cover {after_coverage * 100:.0f}% of the song)")
    if after_coverage < VERIFY_MIN_COVERAGE and (ok or improved) and after_offset_ms is not None:
        # 1.23.0: before refusing on low envelope coverage, ask the
        # raw audio whether the repaired video holds the verified
        # level across enough of the song. Only ever widens the
        # coverage; the spread verdict (ok / improved) is unchanged.
        stems_v = dense.get("stems") or []
        raw_ref = Path(stems_v[0]) if stems_v else song
        print(f"  Envelope coverage is under {VERIFY_MIN_COVERAGE * 100:.0f}%; "
              f"checking the raw audio ({Path(raw_ref).name}) at {after_offset_ms:.2f} ms...")
        raw_cov, raw_n, raw_z = _raw_verify_level(raw_ref, out, after_offset_ms / 1000.0)
        print(f"  raw audio confirms that level at {raw_n} windows "
              f"(mean z {raw_z:.1f}), covering {raw_cov * 100:.0f}% of the song")
        if raw_cov > after_coverage:
            after_coverage = raw_cov
        # The spread is only meaningful over the part of the song
        # the kept points actually cover. A repair verified on a
        # small stretch — the first minute of a five-minute song —
        # can look flat while the rest is seconds out, which is
        # exactly how the 1.18.2 I Will Wait repair swapped in a
        # video that was 2.5 s off by the last third.
        print(f"\nThe verification only covers {after_coverage * 100:.0f}% of the song — "
              "too little of it to judge the repair. "
              "Not swapping it in; the original video.mp4 is untouched. "
              f"The attempt is left as {out.name} for inspection, or delete it with cleanup.")
        return False
    if not ok and not improved:
        print("\nThe repaired video is no better than the original "
              f"(spread {after_spread*1000:.0f} ms vs {before_spread*1000:.0f} ms before). "
              "Not swapping it in; the original video.mp4 is untouched. "
              f"The attempt is left as {out.name} for inspection, or delete it with cleanup.")
        return False
    if anchor_used:
        print("\nVerified by your anchors (frames).")
    elif not ok:
        print(f"\nBetter, but not flat yet (spread {after_spread*1000:.0f} ms, "
              "over the 150 ms tolerance). Swapping it in anyway — it is "
              "an improvement, and restore brings the original back.")
    else:
        print(f"\nVerified: the repaired video's offsets are flat within {after_spread*1000:.0f} ms.")
    target = out
    if do_swap:
        backup = _swap_in(folder, video, out, "orig")
        print(f"Swapped: previous -> {backup.name}, repaired -> video.mp4")
        target = video
    # After the swap, re-measure with the standard measure (the
    # canonical offset the rest of the tool uses) and write the ini
    # from THAT value — unless it is unreliable. On a repetitive
    # song the standard measure's global lag can sit seconds away
    # from the true alignment (I Will Wait: +5,490 ms on a video
    # the dense verification measures at ~30 ms), and the old code
    # trusted it anyway. When it is unreliable, the dense
    # verification's median is the better number: on a verified
    # repair it is flat within tolerance by construction. The
    # other fields of the standard result are kept as measured;
    # only the offset is replaced, so apply/audacity/preview agree
    # with the ini. The repair plan (pieces + steps) rides along
    # in the cache so preview can label what was done to each
    # segment.
    repair_plan = {
        "kind": plan["kind"],
        "pieces": [{k: p[k] for k in ("kind", "t0", "t1", "slope") if k in p} for p in pieces],
        "steps": [{"t": s["t"], "delta": s["delta"], "kind": s["kind"]} for s in plan.get("steps", [])],
    }
    ini_ms = after_offset_ms
    if do_swap and not getattr(args, "no_cache", False):
        try:
            r2 = measure(song, target)
            if r2.get("offset_unreliable") and after_offset_ms is not None:
                print(f"  Standard re-measure is unreliable (offset {r2['offset_ms']:.2f} ms); "
                      f"using the dense verification median ({after_offset_ms:.2f} ms) for the ini instead.")
                r2["offset_ms"] = float(after_offset_ms)
            elif (after_offset_ms is not None
                  and abs(r2["offset_ms"] - after_offset_ms) > REPAIR_INI_AGREE_MS):
                # 1.23.2: the dense verification median is the level the
                # repair was built and verified against; the standard
                # measure's 7 windows can land on a neighbouring peak
                # on a live video without being flagged unreliable
                # (Godsmack: standard -164 ms, dense kept points
                # -0.05..+0.02 s, independent check ~+0.01 s).
                print(f"  Standard re-measure ({r2['offset_ms']:.2f} ms) disagrees with the dense "
                      f"verification median ({after_offset_ms:.2f} ms) by more than "
                      f"{REPAIR_INI_AGREE_MS:.0f} ms; using the dense median for the ini.")
                r2["offset_ms"] = float(after_offset_ms)
            # 1.24.3: take the beat-level delay from the note-onset
            # windows of the whole repaired video. The chord level
            # (repair --chords) is only good to ~0.25 s, and on a live
            # video the dense/standard level can sit tens of ms off the
            # beat too (blink-182 Anthem Part Two: +46 ms written, the
            # onset windows agreed at -27 ms: 8/29 -> 27/30 landing).
            ref = _onset_ini_refine(folder, float(r2["offset_ms"]), target)
            if ref is not None and abs(ref - r2["offset_ms"]) > 5:
                print(f"  Onset refinement: {r2['offset_ms']:.2f} -> {ref:.2f} ms "
                      f"(note onsets across the whole repaired video).")
                r2["offset_ms"] = float(ref)
            save_cache(folder, song, video, r2, repair_plan=repair_plan)
            ini_ms = r2["offset_ms"]
        except Exception:
            pass
    if do_swap:
        ini = folder / "song.ini"
        action, old = set_ini_delay(ini, ini_ms, force=True, dry_run=False, allow_add=True)
        print(f"song.ini: {action} -> video_start_time = {ini_ms:.2f}" +
              (f" (was {old:.2f} ms)" if old is not None else " (was blank/unset)"))
    elif args.write_ini:
        print("song.ini was NOT written: with --no-swap, video.mp4 is unchanged, so the")
        print("repaired file's offset would be wrong for it. Run without --no-swap,")
        print(f"or write this value only after swapping: video_start_time = {after_offset_ms:.2f}")
    else:
        print(f"Value for the repaired video: video_start_time = {after_offset_ms:.2f}")
    return True


# 1.24.5: big-edit search. The dense window matching follows the
# alignment a window at a time and gets lost across a large edit (a
# 31 s non-song scene in Bring Me the Horizon's DiE4u, Harry Styles'
# two cuts), and the chord DTW smooths straight over one. Here every
# 20 s stretch of the song is looked up in the WHOLE video by its
# chords; offsets that continue smoothly form levels; a level that
# leaves and comes back (A -> B -> A) is a repeated chorus and is
# dropped; and every remaining jump must be confirmed by the note
# onsets (the music after the jump sits at the new level, not the old
# one). Tested on 49 songs: 30/30 clean songs found no edit, the old
# false cuts stayed clean (one 6.5 s candidate was rejected by the
# onsets), and 12 of 15 songs with real edits were found.
SEG_WIN_S = 20.0
SEG_STEP_S = 5.0
SEG_STEP_TOL_S = 0.6    # neighbouring segments continue a level within this
SEG_MIN_RUN = 4         # segments a level needs
SEG_DRIFT_RATE = 0.03   # bridging tolerance per second of gap between runs
SEG_JUMP_S = 2.0        # a jump bigger than this is an edit
SEG_VOTE_WIN_S = 10.0   # onset windows used to confirm a jump
SEG_REFINE_S = 0.4      # onset refinement range around the chord level


def _seg_norm(c):
    c = c - c.mean(axis=1, keepdims=True)
    return c / (np.linalg.norm(c, axis=1, keepdims=True) + 1e-9)


def _seg_points(stems, video_path):
    """(song time, offset) for every 20 s song stretch, located in the
    whole video by chroma similarity."""
    parts = []
    for p in stems:
        try:
            if stem_is_blank(p):
                continue
            parts.append(decode(p, sr=CHORD_SR))
        except SystemExit:
            continue
    if not parts:
        return []
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    cs = _seg_norm(_chroma_frames(mix))
    cv = _seg_norm(_chroma_frames(decode(video_path, sr=CHORD_SR)))
    fps = CHORD_SR / CHORD_HOP
    L, step = int(SEG_WIN_S * fps), int(SEG_STEP_S * fps)
    if len(cv) <= L:
        return []
    out = []
    for s0 in range(0, len(cs) - L, step):
        seg = cs[s0:s0 + L]
        sims = np.zeros(len(cv) - L)
        for k in range(0, L, 2):
            sims += cv[k:k + len(sims)] @ seg[k]
        j = int(np.argmax(sims))
        out.append(((s0 + L / 2) / fps, (j - s0) / fps))
    return out


def _seg_levels(pts):
    runs = []
    for p in pts:
        if runs and abs(p[1] - runs[-1][-1][1]) <= SEG_STEP_TOL_S:
            runs[-1].append(p)
        else:
            runs.append([p])
    runs = [r for r in runs if len(r) >= SEG_MIN_RUN]
    changed = True
    while changed and len(runs) >= 3:
        changed = False
        for i in range(1, len(runs) - 1):
            a, b, c = runs[i - 1], runs[i], runs[i + 1]
            gap = c[0][0] - a[-1][0]
            if (abs(c[0][1] - a[-1][1]) <= SEG_STEP_TOL_S + SEG_DRIFT_RATE * gap
                    and abs(b[0][1] - a[-1][1]) > SEG_JUMP_S):
                del runs[i]
                changed = True
                break
    merged = []
    for r in runs:
        if merged:
            gap = r[0][0] - merged[-1][-1][0]
            if abs(r[0][1] - merged[-1][-1][1]) <= SEG_STEP_TOL_S + SEG_DRIFT_RATE * gap:
                merged[-1] += r
                continue
        merged.append(r)
    return merged


def _seg_onsets(stems, video_path):
    parts = [decode(p, sr=ONSET_SR) for p in stems]
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    return _onset_env(mix), _onset_env(decode(video_path, sr=ONSET_SR))


def _seg_best(fs, fv, t, lvl, half):
    """Best onset lag (s) and its score within +/-half of lvl, for the
    song window starting at onset frame t."""
    fps = ONSET_SR / ONSET_HOP
    W = int(SEG_VOTE_WIN_S * fps)
    base = int(round(lvl * fps))
    lg, r = _live_ncc(fs, fv, t, base - int(half * fps), base + int(half * fps), W)
    if lg is None or not len(r):
        return None, -1.0
    j = int(np.argmax(r))
    return lg[j] / fps, float(r[j])


def _seg_votes(fs, fv, t0, t1, la, lb):
    fps = ONSET_SR / ONSET_HOP
    W = int(SEG_VOTE_WIN_S * fps)
    va = vb = 0
    t = int(max(0.0, t0) * fps)
    while t + W <= min(len(fs), int(t1 * fps)):
        _, sa = _seg_best(fs, fv, t, la, 0.5)
        _, sb = _seg_best(fs, fv, t, lb, 0.5)
        if max(sa, sb) > 0:
            if sa > sb * 1.1:
                va += 1
            elif sb > sa * 1.1:
                vb += 1
        t += int(5 * fps)
    return va, vb


def _onset_step_check(dense, plan, force=False):
    """1.24.5: every planned cut/pad must be backed by the note onsets.
    Over the stretch after the step, compare how the music lines up at
    the old level against the new one; when the onsets clearly stay on
    the old level, the step is a repeated section matched in the wrong
    place (Juice WRLD: a 93 s 'pad' while every onset window stayed on
    the old level). The run after the step is dropped and the plan is
    rebuilt. Steps the onsets cannot judge are kept."""
    if plan.get("kind") == "refuse" or not plan.get("steps"):
        return dense, plan
    try:
        stems = [Path(p) for p in (dense.get("stems") or [dense["song"]])]
        stems = [p for p in stems if p.suffix.lower() in AUDIO_EXTS
                 and p.stem.lower() not in ONSET_SKIP_STEMS]
        tracks = None
        for _round in range(3):
            runs, steps = plan.get("runs") or [], plan.get("steps") or []
            bad = None
            for s in steps:
                after = next((r for r in runs if r["points"][0][0] >= s["t"] - 1e-6), None)
                before = None
                for r in runs:
                    if r["points"][-1][0] <= s["t"] + 1e-6:
                        before = r
                if after is None or before is None:
                    continue
                la = before["intercept"] + before["slope"] * s["t"]
                lb = after["intercept"] + after["slope"] * s["t"]
                t0 = s["t"] + 2.0
                t1 = min(dense["song_len"], after["points"][-1][0] + SEG_VOTE_WIN_S)
                if t1 - t0 < SEG_VOTE_WIN_S + 5:
                    continue
                if tracks is None:
                    tracks = _seg_onsets(stems, Path(dense["video"]))
                va, vb = _seg_votes(tracks[0], tracks[1], t0, t1, la, lb)
                # 1.24.7: reject only when the onsets clearly stay on
                # the old level (at least 4x as many windows). 1.24.5's
                # "2x" rule threw out Bloodhound Gang's real 7.8 s cut
                # (4 old / 2 new; its repair with the cut checks 26/29);
                # the false pads it was built for were all 3 old / 0 new.
                if va >= 3 and va >= 4 * vb:
                    bad = (s, after, va, vb)
                    break
            if bad is None:
                return dense, plan
            s, after, va, vb = bad
            drop = {(p[0], p[1]) for p in after["points"]}
            d2 = dict(dense)
            d2["trusted"] = [p for p in dense["trusted"] if (p[0], p[1]) not in drop]
            print(f"  Onset check: the planned {s['kind']} of {abs(s['delta']):.1f} s at {mmss(s['t'])} "
                  f"is not backed by the note onsets ({va} windows stay on the old level, {vb} "
                  f"move); treating it as a repeated section and replanning.")
            p2 = analyse_curve(d2, force=force)
            if p2["kind"] == "refuse":
                return dense, plan
            dense, plan = d2, p2
        return dense, plan
    except (Exception, SystemExit):
        return dense, plan


def _segment_plan_ok(plan2, jumps):
    """The replanned curve must contain exactly the confirmed edits
    (same count, sizes within 1.5 s); otherwise it is not used."""
    if plan2.get("kind") == "refuse":
        return False
    steps = plan2.get("steps") or []
    return len(steps) == len(jumps) and all(
        abs(s["delta"] - d) <= 1.5 for s, (_t0, _t1, d) in zip(steps, jumps))


def _segment_dense(dense, plan):
    """A dense measurement rebuilt from confirmed big-edit levels, or None
    when the search finds no confirmed edit. Only used when the window
    matching planned no cut/pad at all (or refused): a plan that already
    has edits that passed the onset check is left alone, since its edit
    points are placed more precisely. Returns (dense2, description, jumps)."""
    if plan.get("kind") != "refuse" and plan.get("steps"):
        return None
    try:
        stems = [Path(p) for p in (dense.get("stems") or [dense["song"]])]
        stems = [p for p in stems if p.suffix.lower() in AUDIO_EXTS
                 and p.stem.lower() not in ONSET_SKIP_STEMS]
        video_path = Path(dense["video"])
        pts = _seg_points(stems, video_path)
        lv = _seg_levels(pts)
        if len(lv) < 2:
            return None
        tracks = None
        # Confirm each jump with the onsets; drop a level whose jump is
        # not confirmed and re-check against the next one.
        i = 0
        while i < len(lv) - 1:
            a, b = lv[i], lv[i + 1]
            la, lb = a[-1][1], b[0][1]
            if abs(lb - la) <= SEG_JUMP_S:
                lv[i] = a + b
                del lv[i + 1]
                continue
            if tracks is None:
                tracks = _seg_onsets(stems, video_path)
            va, vb = _seg_votes(tracks[0], tracks[1], b[0][0] - SEG_WIN_S / 2,
                                b[-1][0] + SEG_WIN_S / 2, la, lb)
            if vb > va and not (va >= 3 and va >= 2 * vb):
                i += 1
            else:
                del lv[i + 1]
        if len(lv) < 2:
            return None
        jumps = [(lv[k][-1][0], lv[k + 1][0][0], lv[k + 1][0][1] - lv[k][-1][1]) for k in range(len(lv) - 1)]
        # Already planned? Same number of steps, each within 20 s and 1.5 s.
        steps = plan.get("steps") or []
        if plan.get("kind") != "refuse" and len(steps) == len(jumps) and all(
                abs(s["delta"] - d) <= 1.5 and t0 - 20 <= s["t"] <= t1 + 20
                for s, (t0, t1, d) in zip(steps, jumps)):
            return None
        # Points: refine each level's chord offsets with the onsets.
        if tracks is None:
            tracks = _seg_onsets(stems, video_path)
        fs, fv = tracks
        fps = ONSET_SR / ONSET_HOP
        z = float(dense["threshold"]) + 1.0
        new_pts = []
        for r in lv:
            for (t, o) in r:
                t0 = int(max(0.0, t - SEG_VOTE_WIN_S / 2) * fps)
                lag, sc = _seg_best(fs, fv, t0, o, SEG_REFINE_S)
                new_pts.append((float(t), float(lag) if lag is not None and sc > 0 else float(o), z))
        new_pts.sort()
        dense2 = dict(dense)
        dense2["trusted"] = new_pts
        dense2["points"] = new_pts
        dense2["second_opinion_levels"] = []
        desc = ", ".join(f"{'cut' if d > 0 else 'pad'} {abs(d):.1f} s near {mmss((t0 + t1) / 2)}"
                         for (t0, t1, d) in jumps)
        return dense2, desc, jumps
    except (Exception, SystemExit):
        return None


# ---------------------------------------------------------------- anchors (prototype)
# The user sets the correct delay at a few song times (sync_anchors.json: {"anchors": [{"t": 60.0,
# "delay_ms": -11670.0}, ...]}, delay_ms in song.ini video_start_time units). Repair treats them as
# ground truth: between two anchors that agree, only measured windows near that level are kept;
# between two that differ, the change is a speed change (warp) when the measured windows follow the
# straight line between them, otherwise an edit (cut / pad), placed where the measured windows switch
# level and confirmed / located with the note onsets. The measurement at an anchor is never moved.
ANCHOR_FILE = "sync_anchors.json"
ANCHOR_TOL_S = 0.15        # a measured window within this of the anchor curve is kept
ANCHOR_STEP_S = 0.5        # a change larger than this not explained by a straight line is an edit
ANCHOR_FILL_S = 10.0       # synthetic points along the curve this far apart where nothing was measured
# 1.27.2: anchored repairs
ANCHOR_WARP_MAX = 0.5      # local speed change allowed between anchors (anchors set by ear are the ground truth)
ANCHOR_STEADY_REL = 0.5    # neighbouring anchor pairs with slopes this close (relative) are one steady speed
ANCHOR_MEET_S = 0.1        # the repaired video meets an anchor when its frames are within this
ANCHOR_SHARP_F = 15        # 1.27.4: a frame match must be clearly better than 0.3 s (15 frames) either side
# 1.27.5: a step between two anchors that is small next to the neighbours' speed (Calexico - Across the Wire:
# 0.96 s over 11 s, 0.6 s of it beyond the trend, became a jarring 1 s freeze) is spread over the gap as a
# gentle speed change instead of a freeze or cut
ANCHOR_SMALL_STEP_S = 1.0  # at most this much beyond the neighbours' trend
ANCHOR_SMALL_WARP = 0.10   # and the gap's speed within 10 % of the neighbours'
# 1.27.6: with no camera cut in the gap (a jump would show), spread a step needing up to this much extra speed
ANCHOR_SPREAD_MAX = 0.20
ANCHOR_SHOT_SCENE = 0.3    # ffmpeg scene score of a camera cut
# 1.27.11: dark, low-contrast videos (Dinosaur Jr - Just Like Heaven, a studio session lit by fairy lights) have
# real camera cuts scoring 0.15-0.3, which 0.3 missed: for placing an anchored edit on a camera cut, and for
# telling whether a jump is hidden by one, a lower score is used
ANCHOR_EDIT_SCENE = 0.15
# 1.27.13: a short pad (a freeze: under 1.5 s there is no room for a cover interlude) becomes slow motion with
# blended frames over the whole gap between its two anchors, when that keeps the video at or above 60 % speed
# (Foreigner - Juke Box Hero: 1.08 s in 2.7 s at 3:34 and 0.6 s in 4.5 s at 3:45 froze the picture; the user
# picked blended slow motion over a freeze, motion-interpolated frames or one long stretch)
ANCHOR_SLOW_MIN_SPEED = 0.58     # about 60 %: picked by eye at 59.6 % (Juke Box Hero 3:34)
ANCHOR_SLOW_MAX_PAD_S = 1.5
ANCHOR_SLOW_BLEND = -0.03       # pieces slowed more than this inside such a gap get blended frames


def _shot_changes(video, v0, v1, scene=None):
    """Video times of camera cuts (scene score over ANCHOR_SHOT_SCENE, or `scene`) between v0 and v1 seconds."""
    scene = ANCHOR_SHOT_SCENE if scene is None else scene
    return [t for t, s in _shot_scores(video, v0, v1, scene)]


def _shot_scores(video, v0, v1, scene):
    """1.27.11: [(video time, scene score)] of the frames scoring over `scene` between v0 and v1 seconds."""
    v0 = max(0.0, v0)
    if v1 <= v0:
        return []
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{v0:.3f}", "-t", f"{v1 - v0:.3f}",
                        "-i", str(video), "-an", "-vf",
                        f"scale=160:-2,select='gt(scene,{scene})',metadata=print", "-f", "null", "-"],
                       capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
    ts = [v0 + float(m) for m in re.findall(r"pts_time:([\d.]+)", r.stderr)]
    ss = [float(m) for m in re.findall(r"scene_score=([\d.]+)", r.stderr)]
    return list(zip(ts, ss)) if len(ss) == len(ts) else [(t, 1.0) for t in ts]


def load_anchors(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    rows = data.get("anchors", data) if isinstance(data, dict) else data
    out = sorted((float(a["t"]), float(a["delay_ms"]) / 1000.0) for a in rows)
    if not out:
        die(f"{path}: no anchors")
    return out


def _anchor_edit_time(dense, ta, la, tb, lb, near_a, near_b, cache, need=0.0, levs=None):
    """Song time of the edit between anchors (ta, la) and (tb, lb): inside the gap between the last
    measured window on the old level and the first on the new one, where the note onsets best support
    'old level before, new level after'."""
    lo = max([q[0] for q in near_a] + [ta])
    hi = min([q[0] for q in near_b] + [tb])
    if hi <= lo:                                   # measured windows overlap: search the whole span
        lo, hi = ta, tb
    # 1.27.4: never on an anchor itself (a cut placed exactly at the anchor moved that anchor's frames:
    # Big Thief - Paul missed 0:03 by 320 ms and 1:47 by 680 ms): keep clear of both anchors
    m = min(1.0, (tb - ta) / 4)
    lo, hi = max(lo, ta + m), min(hi, tb - m)
    # 1.27.10: a pad starts at the edit and holds for `need` seconds of song: it must end before the next anchor
    # (The Clash - Garageland: a 12.07 s pad in a 14.5 s gap was put at 2:58, running past the anchors at 3:04 and
    # 3:08, which then showed a frozen frame). Search only where the whole pad fits; with too little room, start it
    # as early as the gap allows.
    if need > 0:
        room = (tb - ta) - need
        if room <= 0:
            lo = hi = ta
        else:
            mp = min(1.0, room / 4)
            lo2, hi2 = max(lo, ta + mp), min(hi, tb - need - mp)
            if hi2 < lo2:
                lo2, hi2 = ta + mp, tb - need - mp
            lo, hi = lo2, hi2
    if hi < lo:
        lo = hi = (ta + tb) / 2
    try:
        if "tracks" not in cache:
            stems = [Path(x) for x in (dense.get("stems") or [dense["song"]])]
            stems = [x for x in stems if x.suffix.lower() in AUDIO_EXTS and x.stem.lower() not in ONSET_SKIP_STEMS]
            cache["tracks"] = _seg_onsets(stems, Path(dense["video"]))
        fs, fv = cache["tracks"]
        fps = ONSET_SR / ONSET_HOP
        wins = []
        w = max(0.0, ta)
        while w + SEG_VOTE_WIN_S <= tb:
            f0 = int(w * fps)
            _, sa = _seg_best(fs, fv, f0, la, 0.5)
            _, sb = _seg_best(fs, fv, f0, lb, 0.5)
            wins.append((w + SEG_VOTE_WIN_S / 2, 1 if sa > sb * 1.1 else (-1 if sb > sa * 1.1 else 0)))
            w += 2.5
        best, best_t = None, (lo + hi) / 2
        mid = (lo + hi) / 2
        n = max(1, int((hi - lo) / 1.0))

        def score(cand):
            return sum(v for (c, v) in wins if c < cand) - sum(v for (c, v) in wins if c > cand)
        for k in range(n + 1):
            cand = lo + (hi - lo) * k / n
            s = score(cand)
            # 1.27.4: on a tie (e.g. no onset windows fit a short gap) prefer the middle, not the first anchor
            if best is None or s > best or (s == best and abs(cand - mid) < abs(best_t - mid)):
                best, best_t = s, cand
        # 1.27.11: put the edit on a real camera cut in the gap when one fits about as well (Dinosaur Jr - Just Like
        # Heaven: a 0.54 s cut placed mid-shot at 0:26 between anchors 46 s apart with camera cuts every few
        # seconds). The video leaves the old shot at the camera cut: for a cut the jump lands inside the next shot
        # (or, if only that fits, the old shot is left early and the new one starts at its own beginning); a pad
        # holds the old shot's last frame and the new shot starts after it.
        # `levs`: ((t, delay, speed) the video keeps up to the edit, (t, delay, speed) it has from the edit on), as
        # the runs will draw it; the song time where the video reaches the camera cut follows from those.
        cuts = []
        if levs is not None:
            (t1, l1, s1), (t2, l2, s2_) = levs
            try:
                for vc in _shot_changes(Path(dense["video"]), lo + min(la, lb) - 1.0, hi + max(la, lb) + 1.0,
                                        ANCHOR_EDIT_SCENE):
                    outs = [(vc - l1 + s1 * t1) / (1 + s1) - 0.04]
                    if lb > la:
                        outs.append((vc - l2 + s2_ * t2) / (1 + s2_))
                    cuts += [tc for tc in outs if lo <= tc <= hi]
            except Exception:
                cuts = []
        if cuts:
            sc = [(score(tc), -abs(tc - best_t), tc) for tc in cuts]
            s2, _neg, tc = max(sc)
            if s2 >= best - 2:
                cache["on_camera_cut"] = cache.get("on_camera_cut", 0) + 1
                return tc, s2
        return best_t, best
    except (Exception, SystemExit):
        return (lo + hi) / 2, None


def _anchor_dense(dense, anchors):
    """A dense measurement rebuilt around the anchors. Returns (dense2, description lines)."""
    z = float(dense["threshold"]) + 1.0
    meas = sorted((float(q[0]), float(q[1])) for q in dense["trusted"])
    song_len = float(dense["song_len"])
    notes, cache = [], {}

    # 1. between neighbouring anchors: same level, a gradual change, or an edit (located)
    edits = []                                   # (te, index of the anchor after it)
    pending = []                                 # 1.27.11: edits to place again once the runs are known
    slowmo = []                                  # 1.27.13: (ta, tb, speed) gaps played in slow motion
    slopes = [(lb - la) / max(tb - ta, 1e-6) for (ta, la), (tb, lb) in zip(anchors, anchors[1:])]

    def steady(i):
        """1.27.2: this pair's speed is shared by a neighbouring pair (same direction, similar size): the
        video runs at a different speed over that stretch, which is a stretch to retime, not a cut or pad."""
        s = slopes[i]
        if abs(s) > ANCHOR_WARP_MAX or abs(anchors[i + 1][1] - anchors[i][1]) <= ANCHOR_STEP_S:
            return False
        for j in (i - 1, i + 1):
            if 0 <= j < len(slopes):
                sj = slopes[j]
                if sj * s > 0 and abs(sj - s) <= ANCHOR_STEADY_REL * max(abs(s), abs(sj)):
                    return True
        return False

    def small_step(i):
        """1.27.5: the step beyond the neighbouring pairs' trend is small: spread it (gentle speed change)."""
        (ta, la), (tb, lb) = anchors[i], anchors[i + 1]
        nb = [slopes[j] for j in (i - 1, i + 1) if 0 <= j < len(slopes) and abs(slopes[j]) <= 0.15]
        trend = sum(nb) / len(nb) if nb else 0.0
        excess = (lb - la) - trend * (tb - ta)
        return abs(excess) <= ANCHOR_SMALL_STEP_S and abs(slopes[i] - trend) <= ANCHOR_SMALL_WARP

    def one_shot(i):
        """1.27.6: the step would need at most ANCHOR_SPREAD_MAX extra speed over this gap and the video has no
        camera cut there to hide a jump in (one continuous shot, e.g. a live concert's rubato: Carole King -
        Natural Woman, BBC 1971): spread it instead of a visible cut / freeze. With a camera cut in the gap the
        edit is kept."""
        (ta, la), (tb, lb) = anchors[i], anchors[i + 1]
        nb = [slopes[j] for j in (i - 1, i + 1) if 0 <= j < len(slopes) and abs(slopes[j]) <= 0.15]
        trend = sum(nb) / len(nb) if nb else 0.0
        # 1.27.7: or the median speed of the anchor pairs within 20 s (anchors that zigzag around a steady line,
        # e.g. CSNY - Helpless live: the two neighbours point opposite ways and their average misleads)
        mid = (ta + tb) / 2
        wide = sorted(slopes[j] for j in range(len(slopes)) if j != i and abs(slopes[j]) <= 0.15
                      and abs((anchors[j][0] + anchors[j + 1][0]) / 2 - mid) <= 20)
        trend2 = float(np.median(wide)) if wide else trend
        if min(abs(slopes[i] - trend), abs(slopes[i] - trend2)) > ANCHOR_SPREAD_MAX:
            return False
        try:
            return not _shot_changes(Path(dense["video"]), ta + la, tb + lb)
        except Exception:
            return False
    for i, ((ta, la), (tb, lb)) in enumerate(zip(anchors, anchors[1:])):
        d = lb - la
        line = (lambda a, l1, s: (lambda x: l1 + s * (x - a)))(ta, la, d / max(tb - ta, 1e-6))
        between = [(tt, oo) for (tt, oo) in meas if ta < tt < tb]
        on_line = [q for q in between if abs(q[1] - line(q[0])) <= ANCHOR_TOL_S]
        if abs(d) <= ANCHOR_TOL_S:
            notes.append(f"{mmss(ta)}-{mmss(tb)}: same delay (within {abs(d) * 1000:.0f} ms)")
        elif abs(d) <= ANCHOR_STEP_S or (len(between) >= 3 and len(on_line) >= 0.7 * len(between)):
            notes.append(f"{mmss(ta)}-{mmss(tb)}: gradual change {d * 1000:+.0f} ms "
                         f"({d / (tb - ta) * 100:+.3f} % speed)")
        elif steady(i):
            notes.append(f"{mmss(ta)}-{mmss(tb)}: stretch: the video runs {abs(d / (tb - ta)) * 100:.1f} % "
                         f"{'slower' if d > 0 else 'faster'} here ({d * 1000:+.0f} ms), like its neighbours")
        elif small_step(i):
            notes.append(f"{mmss(ta)}-{mmss(tb)}: gradual change {d * 1000:+.0f} ms ({d / (tb - ta) * 100:+.3f} % "
                         f"speed): a small step, spread over this gap instead of a {'cut' if d > 0 else 'freeze'}")
        elif one_shot(i):
            notes.append(f"{mmss(ta)}-{mmss(tb)}: gradual change {d * 1000:+.0f} ms ({d / (tb - ta) * 100:+.3f} % "
                         f"speed): one continuous shot here, so spread instead of a visible "
                         f"{'cut' if d > 0 else 'freeze'}")
        elif d < 0 and -d < ANCHOR_SLOW_MAX_PAD_S and 1.0 + d / (tb - ta) >= ANCHOR_SLOW_MIN_SPEED:
            slowmo.append((ta, tb, 1.0 + d / (tb - ta)))
            notes.append(f"{mmss(ta)}-{mmss(tb)}: slow motion at {(1.0 + d / (tb - ta)) * 100:.0f} % speed "
                         f"({d * 1000:+.0f} ms) over this gap, with blended frames, instead of a "
                         f"{-d:.2f} s freeze")
        else:
            near_a = [q for q in between if abs(q[1] - la) <= ANCHOR_TOL_S]
            near_b = [q for q in between if abs(q[1] - lb) <= ANCHOR_TOL_S]
            te, score = _anchor_edit_time(dense, ta, la, tb, lb, near_a, near_b, cache, need=max(0.0, -d))
            edits.append((te, i + 1))
            pending.append((len(notes), len(edits) - 1, ta, la, tb, lb, near_a, near_b, d))
            notes.append(None)

    # 1.27.11: with the runs known, put each edit on a camera cut where one fits (see _anchor_edit_time)
    starts0 = [0] + [i for _te, i in edits] + [len(anchors)]

    def run_level(anc, at_end):
        """(t, delay, speed) a run of anchors goes on with past its last (at_end) or before its first anchor, as
        step 2 draws it"""
        a = anc[-1] if at_end else anc[0]
        if len(anc) >= 3:
            rs = sorted((y2 - y1) / max(x2 - x1, 1e-6) for (x1, y1), (x2, y2) in zip(anc, anc[1:]))
            s = rs[len(rs) // 2] if len(rs) % 2 else (rs[len(rs) // 2 - 1] + rs[len(rs) // 2]) / 2
            return (a[0], a[1], max(-ANCHOR_WARP_MAX, min(ANCHOR_WARP_MAX, s)))
        if len(anc) == 2:
            return (a[0], a[1], (anc[1][1] - anc[0][1]) / max(anc[1][0] - anc[0][0], 1e-6))
        return (a[0], a[1], 0.0)
    for (ni, k, ta, la, tb, lb, near_a, near_b, d) in pending:
        left, right = anchors[starts0[k]:starts0[k + 1]], anchors[starts0[k + 1]:starts0[k + 2]]
        cache.pop("on_camera_cut", None)
        te, score = _anchor_edit_time(dense, ta, la, tb, lb, near_a, near_b, cache, need=max(0.0, -d),
                                      levs=(run_level(left, True), run_level(right, False)))
        edits[k] = (te, edits[k][1])
        oc = cache.pop("on_camera_cut", 0)
        notes[ni] = (f"{mmss(ta)}-{mmss(tb)}: {'cut' if d > 0 else 'pad'} {abs(d):.2f} s at about {mmss(te)}"
                     + (" on a camera cut" if oc else "")
                     + f" ({len(near_a)}+{len(near_b)} measured windows agree; onset score {score})")

    # 2. runs between edits; each run's curve passes exactly through its anchors
    bounds = [0.0] + [te for te, _i in edits] + [song_len]
    starts = [0] + [i for _te, i in edits] + [len(anchors)]
    pts = []
    run_pts = []
    for r in range(len(bounds) - 1):
        a0, a1 = bounds[r], bounds[r + 1]
        anc = anchors[starts[r]:starts[r + 1]]
        _i0 = len(pts)
        if len(anc) >= 2:
            # 1.27.11: beyond its first / last anchor a run went on at that anchor pair's speed all the way to the
            # edit. Over a long gap a small local wobble then moved the edit's far side: Dinosaur Jr - Just Like
            # Heaven: anchors 0:50 / 0:53 (+4.5 % between them) carried back 24 s to the cut at 0:26 put the video
            # 0.56 s BACK there (a visible repeat, where a 0.54 s cut was meant) and ran it 4.5 % fast to 0:50.
            # Toward an edit the run now goes on at its typical speed (the median of its anchor pairs' speeds:
            # a steady fast video like The Clash - Garageland keeps its speed, a wobble is ignored) and the edit takes
            # the step, as planned; at the song's start and end it still goes on at the end pair's speed.
            flat_lo, flat_hi = r > 0, r < len(bounds) - 2
            rs = sorted((b[1] - a[1]) / max(b[0] - a[0], 1e-6) for a, b in zip(anc, anc[1:]))
            ext = rs[len(rs) // 2] if len(rs) % 2 else (rs[len(rs) // 2 - 1] + rs[len(rs) // 2]) / 2
            if len(rs) < 2:
                flat_lo = flat_hi = False          # one pair: as before
            ext = max(-ANCHOR_WARP_MAX, min(ANCHOR_WARP_MAX, ext))

            def f(x, anc=anc, flat_lo=flat_lo, flat_hi=flat_hi, ext=ext):
                if x <= anc[0][0] and flat_lo:
                    return anc[0][1] + ext * (x - anc[0][0])
                if x >= anc[-1][0] and flat_hi:
                    return anc[-1][1] + ext * (x - anc[-1][0])
                if x <= anc[0][0]:
                    (xa, ya), (xb, yb) = anc[0], anc[1]
                elif x >= anc[-1][0]:
                    (xa, ya), (xb, yb) = anc[-2], anc[-1]
                else:
                    k = max(j for j in range(len(anc)) if anc[j][0] <= x)
                    k = min(k, len(anc) - 2)
                    (xa, ya), (xb, yb) = anc[k], anc[k + 1]
                return ya + (yb - ya) * (x - xa) / max(xb - xa, 1e-6)
        else:
            (xa, ya) = anc[0]
            # one anchor: the measured windows near its level give the run's slope (speed), pinned at the anchor
            near = [(tt, oo) for (tt, oo) in meas if a0 + 1 < tt < a1 - 1 and abs(oo - ya) <= 3 * ANCHOR_TOL_S]
            slope = 0.0
            if len(near) >= 3 and near[-1][0] - near[0][0] >= 30:
                import numpy as _np
                slope = float(_np.polyfit([q[0] for q in near], [q[1] for q in near], 1)[0])
                if abs(slope) > 0.02:
                    slope = 0.0
            def f(x, xa=xa, ya=ya, slope=slope):
                return ya + slope * (x - xa)
        x = a0 + (1.0 if r > 0 else 0.0)
        end = a1 - (1.0 if r < len(bounds) - 2 else 0.0)
        while x <= end + 1e-6:
            pts.append((x, f(x)))
            near_edit = any(abs(x - b) < 12 for b in bounds[1:-1])
            x += 1.0 if near_edit else 5.0
        pts += [(ax, ay) for (ax, ay) in anc]
        run_pts.append(sorted({(round(tt, 3), oo) for (tt, oo) in pts[_i0:]}))
    pts = sorted({(round(tt, 3), oo) for (tt, oo) in pts})
    out = [(tt, oo, z) for (tt, oo) in pts]
    dense2 = dict(dense)
    dense2["points"] = out
    dense2["trusted"] = out
    dense2["second_opinion_levels"] = []
    dense2["anchors"] = list(anchors)
    dense2["slowmo"] = list(slowmo)
    # 1.27.2: the plan itself, built from the anchors (analyse_curve would split a steep stretch at every
    # 1 s step and bound speeds to 5 %)
    plan_runs = []
    for rp in run_pts:
        rp3 = [(tt, oo, z) for (tt, oo) in sorted({(round(a, 3), b) for (a, b) in rp})]
        if not rp3:
            continue
        sl, ic = _fit_line(rp3) if len(rp3) >= 2 else (0.0, rp3[0][1])
        plan_runs.append({"points": rp3, "slope": sl, "intercept": ic, "anchored": True})
    steps = []
    for te, i in edits:
        dlt = anchors[i][1] - anchors[i - 1][1]
        steps.append({"t": float(te), "delta": float(dlt), "kind": "cut" if dlt > 0 else "pad"})
    dense2["_anchor_plan"] = {"kind": "mixed" if steps else "warp", "runs": plan_runs, "steps": steps,
                              "refuse_reason": None, "anchors": [a for a, _o in anchors]}
    return dense2, notes


def _anchor_frames(v, t0, dur, fps=50, w=96, h=54):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(t0, 0):.3f}", "-i", str(v), "-t", f"{dur:.3f}",
                        "-vf", f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    a = np.frombuffer(p.stdout, dtype=np.uint8)
    n = len(a) // (w * h)
    return a[:n * w * h].reshape(n, h, w).astype(np.float32), max(t0, 0)


def _anchor_frame_offsets(original, repaired, anchors, ini_ms):
    """For each anchor: how far (s) the repaired video at the song.ini delay is from the original video at the
    anchor's delay, found by matching 0.6 s of frames within +/-1 s. Returns (sign, [offset or None])."""
    def one(sign, t, o):
        ref, _ = _anchor_frames(original, t + sign * o - 0.3, 0.6)
        tr = t + sign * ini_ms / 1000.0
        cand, c0 = _anchor_frames(repaired, tr - 1.3, 2.6)
        if len(ref) < 10 or len(cand) < len(ref):
            return None, 1e9
        errs = [float(np.mean((cand[k:k + len(ref)] - ref) ** 2)) for k in range(len(cand) - len(ref) + 1)]
        k = int(np.argmin(errs))
        # 1.27.4: a still picture (a title card, e.g. Big Thief - Paul's white opening) matches almost as well
        # 0.3 s away, and a fade next to it fakes a match: no clear minimum = cannot be judged by frames
        side = [errs[j] for j in (k - ANCHOR_SHARP_F, k + ANCHOR_SHARP_F) if 0 <= j < len(errs)]
        if side and min(side) < 1.5 * errs[k] + 2.0:
            return None, errs[k]
        return (c0 + k / 50 + 0.3) - tr, errs[k]
    res = {s: [one(s, t, o) for t, o in anchors] for s in (1, -1)}
    sign = min(res, key=lambda s: sum(e for _o, e in res[s]))
    return sign, [o for o, _e in res[sign]]


def _anchor_fade_zones(pieces):
    """1.27.9: song-time spans where the repaired picture is not the original's frames as they are: a pad (a held
    frame or the cover), the fades into and out of it (up to 1 s, carried by the neighbouring content in cover
    mode), a dissolve, and the start/end pads where the video does not cover the song. 0.35 s of margin each side
    (the frame match compares 0.6 s around the anchor)."""
    zones = []
    m = 0.35
    for i, pc in enumerate(pieces or []):
        if pc["kind"] == "pad":
            fade = min(1.0, (pc["t1"] - pc["t0"]) / 3.0)
            # 1.27.10: only the fades and margins; the pad's own held span (past its fades) is checked: an anchor
            # there shows a frozen frame and counts as missed
            inner0, inner1 = pc["t0"] + fade + m, pc["t1"] - fade - m
            if inner1 > inner0:
                zones.append((pc["t0"] - fade - m, inner0))
                zones.append((inner1, pc["t1"] + fade + m))
            else:
                zones.append((pc["t0"] - fade - m, pc["t1"] + fade + m))
        elif pc["kind"] == "dissolve":
            zones.append((pc["t0"] - m, pc["t1"] + m))
        elif pc["kind"] == "content":
            sl = 1.0 + pc.get("slope", 0.0)
            if pc["v0"] < 0 and sl > 0:                  # the video starts after the song: a start pad
                pe = pc["t0"] - pc["v0"] / sl
                fade = min(1.0, (pe - pc["t0"]) / 3.0)
                zones.append((pc["t0"] - m, pe + fade + m))
    return zones


def _anchor_meet_check(original, repaired, anchors, pieces=None):
    """1.27.2: does the repaired video show, at each anchor's song time, the frames the original shows at
    that anchor's delay? Prints one line per anchor. Returns the delay (ms) for the repaired video when
    every comparable anchor is met (frame median), None when any is missed."""
    sign, offs = _anchor_frame_offsets(original, repaired, anchors, 0.0)
    comp = [o for o in offs if o is not None and abs(o) < 0.95]
    # one delay for the whole repaired video (song.ini) absorbs a common shift; each anchor must sit
    # within ANCHOR_MEET_S of it
    med = float(np.median(comp)) if comp else 0.0
    met, missed, blind = [], [], []
    # 1.27.9: an anchor inside a pad, its fade or a dissolve is not compared: the repaired picture there is
    # meant to differ from the original (Radio Free Alice - Paris is Gone: an anchor 0.26 s into the video, in
    # the fade out of the start pad, was "missed" by 240 ms and the whole repair refused)
    zones = _anchor_fade_zones(pieces)
    held = [(pc["t0"], pc["t1"]) for pc in (pieces or []) if pc["kind"] == "pad"]
    # 1.27.10: an anchor inside a held pad is missed (a frozen frame there), whatever the frames say
    inpad = {t for t, _a in anchors if any(a < t < b for a, b in held) and not any(a <= t <= b for a, b in zones)}
    offs = [None if any(a <= t <= b for a, b in zones) else o for (t, _a), o in zip(anchors, offs)]
    comp = [o for (t, _a), o in zip(anchors, offs) if t not in inpad and o is not None and abs(o) < 0.95]
    med = float(np.median(comp)) if comp else 0.0
    for t in sorted(inpad):
        print(f"  {mmss(t)} is inside a pad (a held picture), so the repaired video cannot meet it")
    # 1.27.11: the common delay is the median, or, when the comparable anchors all fit within 2 x ANCHOR_MEET_S
    # but the median sits off-centre, the middle of their range (Mac DeMarco - Still Beating: 0:54 at +140 ms
    # against a median of +40 ms was refused by 0.1 ms although every anchor lies within 0-140 ms)
    if comp and (max(comp) - min(comp)) <= 2 * ANCHOR_MEET_S + 1e-6 and any(abs(o - med) > ANCHOR_MEET_S for o in comp):
        med = (max(comp) + min(comp)) / 2
    for (t, _o), o in zip(anchors, offs):
        if t in inpad:
            missed.append((t, 0.0))
        elif o is None or abs(o) >= 0.95:
            blind.append(t)            # still picture or no clear match: cannot be judged by frames
        elif abs(o - med) <= ANCHOR_MEET_S + 1e-6:
            met.append(o)
        else:
            missed.append((t, o - med))
    print("Anchor check (frames, repaired video vs the original at your anchors): "
          + ", ".join(f"{mmss(t)} {o * 1000:+.0f} ms" if o is not None and abs(o) < 0.95 else f"{mmss(t)} not comparable"
                      for (t, _a), o in zip(anchors, offs)))
    if missed:
        print(f"  {len(missed)} anchor(s) missed by more than {ANCHOR_MEET_S * 1000:.0f} ms (beyond the common "
              f"{med * 1000:+.0f} ms): "
              + ", ".join(f"{mmss(t)} ({o * 1000:+.0f} ms)" for t, o in missed))
        return None
    if not met:
        print("  no anchor could be compared by frames.")
        return None
    print(f"  all {len(met)} comparable anchor(s) met within {ANCHOR_MEET_S * 1000:.0f} ms of one delay "
          f"(spread {(max(met) - min(met)) * 1000:.0f} ms)" + (f"; {len(blind)} not comparable" if blind else ""))
    return float(sign * np.median(met) * 1000.0)


def _anchor_ini_fix(folder, anchors, orig=None):
    """After an anchor repair: set song.ini so the repaired video meets the anchors (frame-accurate median)."""
    folder = Path(folder)
    st, val = read_ini_status(folder / "song.ini")
    orig = orig or _latest_backup(folder)
    if st != "set" or orig is None:
        return
    ini = float(val)
    sign, offs = _anchor_frame_offsets(orig, folder / "video.mp4", anchors, ini)
    good = [o for o in offs if o is not None and abs(o) < 0.95]   # at the search edge = no match found
    print(f"Anchor check (frames): at the anchors the repaired video is off by "
          + ", ".join(f"{mmss(t)} {o * 1000:+.0f} ms" if o is not None and abs(o) < 0.95 else f"{mmss(t)} no match"
                      for (t, _a), o in zip(anchors, offs)))
    if not good:
        print("  the frames could not be compared; song.ini left as measured.")
        return
    med = float(np.median(good))
    new = ini + sign * med * 1000.0
    if abs(med) * 1000 < 35:   # under about one frame is the frame match's own resolution
        return
    # the note onsets of the video's own audio are the independent judge: follow the frames only
    # when the onsets agree at least as well there
    try:
        v_new = verify_delay(folder, new, folder / "video.mp4")
        v_old = verify_delay(folder, ini, folder / "video.mp4")
    except (Exception, SystemExit):
        print("  the note onsets could not be checked; song.ini left as measured.")
        return
    rank = {"Excellent": 4, "Good": 3, "Fair": 2, "Poor": 1, "Unverified": 0}
    w1, w0 = v_new.get("windows") or (0, 0), v_old.get("windows") or (0, 0)
    r1, r0 = rank.get(v_new.get("verdict"), 0), rank.get(v_old.get("verdict"), 0)
    f1, f0 = w1[0] / max(w1[1], 1), w0[0] / max(w0[1], 1)
    # 1.27.3: the anchors are set by ear, so song.ini follows them; the note onsets are only reported
    set_ini_delay(folder / "song.ini", new, force=True, allow_add=True)
    print(f"  song.ini follows your anchors: {ini:.2f} -> {new:.2f} ms "
          f"(onsets {v_new.get('verdict')} {w1[0]}/{w1[1]} there, {v_old.get('verdict')} {w0[0]}/{w0[1]} at {ini:.2f} ms)")
    if not (r1 >= r0 and f1 >= f0 - 0.02) and (r1 <= 2 or (f0 - f1) > 0.10):
        print(f"  WARNING: the note onsets disagree with the anchors by about {abs(new - ini):.0f} ms: "
              f"{v_new.get('verdict')} {w1[0]}/{w1[1]} at the anchors' delay, {v_old.get('verdict')} "
              f"{w0[0]}/{w0[1]} at {ini:.2f} ms. song.ini follows your anchors; if it sounds off, listen again "
              f"and move an anchor.")

def _dense_for_edit(args, folder, song, video):
    """Shared front door for warp/cut/pad/repair: the standard
    measurement (for the headline numbers and the marker check),
    then the dense measurement and classification. Returns
    (dense, plan) or None when the command must refuse."""
    if getattr(args, "no_cache", False):
        r = measure(song, video)
    else:
        r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    print_result(r, verbose=False)
    if (Path(folder) / DIFFERENT_VERSION_MARKER).is_file() and not args.force:
        print(f"\nRefusing: this folder is marked as a different version in {DIFFERENT_VERSION_MARKER}.")
        print("Delete the marker, or re-run with --force, if you want to repair it anyway.")
        return None
    if (Path(folder) / DIFFERENT_VERSION_MARKER).is_file():
        print(f"\n--force: this folder is marked as a different version in {DIFFERENT_VERSION_MARKER}; "
              "proceeding anyway. A different version can make the repair land on the wrong "
              "content, so check the result.")
    print("\nDense measurement (20 s windows every 10 s)...")
    dense = _dense_measure_refs(folder, song, video,
                                explicit_song=bool(getattr(args, "song", None)))
    print(f"  {len(dense['trusted'])} of {len(dense['points'])} windows matched well enough to trust.")
    if getattr(args, "anchors", None):
        anchors = load_anchors(args.anchors)
        print(f"\nAnchors ({len(anchors)}, ground truth): " +
              ", ".join(f"{mmss(a)} {o * 1000:.0f} ms" for a, o in anchors))
        dense, notes = _anchor_dense(dense, anchors)
        for n in notes:
            print("  " + n)
        plan = dense.pop("_anchor_plan")
        if plan["kind"] == "refuse":
            print(f"\nRefusing: {plan['refuse_reason']}.")
            return None
        # the plan must keep every anchor's delay
        for a, o in anchors:
            run = next((r for r in plan.get("runs", []) if r["points"][0][0] - 1e-6 <= a <= r["points"][-1][0] + 1e-6), None)
            if run is not None and abs(_offset_at_run(run, a) - o) > 0.05:
                print(f"  Warning: the plan's delay at {mmss(a)} is "
                      f"{_offset_at_run(run, a) * 1000:.0f} ms, anchor says {o * 1000:.0f} ms.")
        return dense, plan
    plan = analyse_curve(dense, force=getattr(args, "force", False))
    if not CHORDS_MODE["on"] and not LIVE_MODE["on"]:
        dense, plan = _onset_step_check(dense, plan, force=getattr(args, "force", False))
        seg = _segment_dense(dense, plan)
        if seg is not None:
            dense2, desc, jumps = seg
            plan2 = analyse_curve(dense2, force=getattr(args, "force", False))
            if _segment_plan_ok(plan2, jumps):
                print(f"\nBig-edit search (1.24.5): the video has edit(s) the window "
                      f"matching missed: {desc}. Planning the repair from the "
                      f"confirmed levels instead.")
                dense, plan = dense2, plan2
    if plan["kind"] == "refuse":
        print(f"\nRefusing: {plan['refuse_reason']}.")
        return None
    return dense, plan


def _repair_check(folder, video):
    """(landed, counted, verdict) of the independent check at the folder's
    song.ini delay, or None when there is no delay or no audio to check."""
    try:
        st, val = read_ini_status(Path(folder) / "song.ini")
        if st != "set" or not _has_audio_stream(video):
            return None
        v = verify_delay(folder, float(val), video)
        w = v.get("windows") or (0, 0)
        _LAST_CHECK["v"] = dict(v, detail=_LAST_CHECK.get("detail") or [])   # 1.27.16: GUI chords animation only
        return (w[0], w[1], v.get("verdict"))
    except (Exception, SystemExit):
        return None




def _chords_anim(stage, c=None, **kw):
    """1.27.16: the chord fallback's stages for the GUI's animation (YARG_ANIM=1 only); prints nothing otherwise."""
    if not ANIM:
        return
    d = dict(kw, stage=stage)
    if c is not None:
        v = _LAST_CHECK.get("v") or {}
        d.update(landed=c[0], counted=c[1], verdict=c[2], miss_ms=v.get("miss_ms"),
                 rows=[[round(float(r[0]), 2), round(float(r[1]), 1), 0, bool(r[2])]
                       for r in (v.get("detail") or [])][:400])
    _anim("chords", **d)


def _check_rate(c):
    return (c[0] / c[1]) if c and c[1] else -1.0


def _file_sig(p):
    try:
        s = Path(p).stat()
        return (s.st_size, s.st_mtime)
    except OSError:
        return None


def cmd_repair(args):
    """1.24.7: when the regular repair's result checks Poor (or it could not
    repair at all), repair tries the chord method on the same pre-repair
    video and keeps whichever result the independent note-onset check
    rates better. Tested on 10 songs whose regular repair was Poor or
    Fair: Deee-Lite (Poor 16/24 -> Excellent 44/44, a 1.6% speed
    difference the window matching missed), Katy Perry (1/6 -> 30/30,
    3.1%) and Steely Dan Peg (1/14 -> 15/23) improved; where chords was
    worse (live takes, Jack Johnson, Peter Frampton) the regular result
    was kept. --chords / --live / --no-swap / --no-chord-fallback skip it."""
    if getattr(args, "anchors", None):
        folder0 = resolve_folder_song_video(args)[0]
        ap_ = Path(args.anchors)
        args.anchors = str(ap_ if ap_.is_absolute() else Path(folder0) / ap_)
        anchors = load_anchors(args.anchors)
        if max(o for _a, o in anchors) - min(o for _a, o in anchors) <= ANCHOR_TOL_S:
            ms = sum(o for _a, o in anchors) / len(anchors) * 1000
            action, old = set_ini_delay(Path(folder0) / "song.ini", ms, force=True, allow_add=True)
            print(f"All {len(anchors)} anchors agree: no repair needed. song.ini: {action} -> "
                  f"video_start_time = {ms:.2f}")
            return
        sig0 = _file_sig(Path(folder0) / "video.mp4")
        _cmd_repair_once(args)
        if _file_sig(Path(folder0) / "video.mp4") != sig0:
            # the video that was repaired: the backup the swap just made (same size and time as before)
            pre = [b for b in Path(folder0).glob("video.orig*.mp4") if _file_sig(b) == sig0]
            _anchor_ini_fix(folder0, anchors, pre[0] if pre else None)
        return
    if (getattr(args, "chords", False) or getattr(args, "live", False) or getattr(args, "no_swap", False)
            or getattr(args, "no_chord_fallback", False) or getattr(args, "dry_run", False)
            or getattr(args, "warp_only", False) or getattr(args, "cut_only", False)
            or getattr(args, "pad_only", False)):
        return _cmd_repair_once(args)
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    before_sig = _file_sig(video)
    before_ini = read_ini_status(folder / "song.ini")
    try:
        _cmd_repair_once(args)
    except SystemExit:
        pass
    swapped = _file_sig(video) != before_sig
    reg = _repair_check(folder, video)
    if reg is not None and reg[2] not in ("Poor", "Unverified"):
        return
    print(f"\nChord fallback (1.24.7): the regular repair "
          f"{'checks ' + reg[2] + f' ({reg[0]}/{reg[1]} windows)' if reg else 'could not be checked or did not repair'}; "
          f"trying the chord method on the same video and keeping the better result.")
    _chords_anim("why", reg, repaired=swapped)
    reg_ini = read_ini_status(folder / "song.ini")
    trial = folder / "video.regular_try.mp4"
    if swapped:
        pre = _latest_backup(folder)
        if pre is None:
            print("  (no backup of the pre-repair video found; keeping the regular result)")
            return
        shutil.move(str(video), str(trial))
        shutil.move(str(pre), str(video))
    if before_ini[0] == "set":
        set_ini_delay(folder / "song.ini", float(before_ini[1]), force=True, allow_add=True)
    args.chords = True
    sig2 = _file_sig(video)
    try:
        _cmd_repair_once(args)
    except SystemExit:
        pass
    finally:
        args.chords = False
        CHORDS_MODE["on"] = False
    chord_swapped = _file_sig(video) != sig2
    ch = _repair_check(folder, video) if chord_swapped else None
    _chords_anim("second", ch, changed=chord_swapped)
    if ch is not None and _check_rate(ch) > _check_rate(reg) + 0.10:
        _chords_anim("result", kept="chords")
        print(f"Chord fallback: keeping the chord repair ({ch[2]} {ch[0]}/{ch[1]} windows"
              + (f" vs regular {reg[2]} {reg[0]}/{reg[1]})." if reg else ")."))
        if trial.exists():
            trial.unlink()
        return
    _chords_anim("result", kept="first" if swapped else "neither")
    print("Chord fallback: the chord repair is not better; restoring the regular repair's result.")
    if chord_swapped:
        video.unlink()                       # chord result; its pre-video stays in the backup stack
        if swapped:
            shutil.move(str(trial), str(video))
        else:
            shutil.move(str(_latest_backup(folder)), str(video))
    elif swapped:
        shutil.move(str(video), str(_next_backup_name(folder, "orig")))
        shutil.move(str(trial), str(video))
    if reg_ini[0] == "set":
        set_ini_delay(folder / "song.ini", float(reg_ini[1]), force=True, allow_add=True)
    elif before_ini[0] == "set":
        set_ini_delay(folder / "song.ini", float(before_ini[1]), force=True, allow_add=True)


def _cmd_repair_once(args):
    LIVE_MODE["on"] = bool(getattr(args, "live", False))  # 1.23.5: repair --live
    CHORDS_MODE["on"] = bool(getattr(args, "chords", False))  # 1.23.7: repair --chords
    if CHORDS_MODE["on"]:
        LIVE_MODE["on"] = False
        print("Chord mode: aligning by harmony (for a different performance of the song); "
              f"local speed changes up to {LIVE_WARP_MAX_SLOPE * 100:.0f}% allowed.")
    if LIVE_MODE["on"]:
        print("Live mode: tracking the tempo continuously; local speed changes up to "
              f"{LIVE_WARP_MAX_SLOPE * 100:.0f}% allowed.")
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    got = _dense_for_edit(args, folder, song, video)
    if got is None:
        return
    dense, plan = got
    # The --warp-only / --cut-only / --pad-only toggles force one
    # operation, with the same guards the old standalone commands
    # had. Without a flag, repair does whatever each region needs.
    label = "Repair"
    if getattr(args, "warp_only", False):
        label = "Warp"
        if plan["steps"]:
            print("\nRefusing: the delay curve has sudden jump(s) — a different arrangement, not a tempo drift.")
            print("Use 'repair' without --warp-only (which cuts/pads at jumps) or --cut-only for the jumps, then warp what is left.")
            return
    elif getattr(args, "cut_only", False):
        label = "Cut"
        cut_steps = [s for s in plan["steps"] if s["kind"] == "cut"]
        pad_steps = [s for s in plan["steps"] if s["kind"] == "pad"]
        if pad_steps:
            # Cut alone cannot fix this: leaving a missing-video gap
            # unpadded would shift everything after it out of sync.
            print("\nRefusing: the delay curve also has jump(s) where video is missing, not extra.")
            print("Cut can only remove video; it cannot fill a gap. Use 'repair' without --cut-only, which cuts the extra video and pads the gaps in one pass.")
            return
        if not cut_steps:
            print("\nRefusing: no sudden jump in the delay curve — there is no extra video to cut.")
            print("Use --warp-only for a smooth tempo drift, or 'repair' without a flag to let the curve decide.")
            return
    elif getattr(args, "pad_only", False):
        label = "Pad"
        pad_steps = [s for s in plan["steps"] if s["kind"] == "pad"]
        cut_steps = [s for s in plan["steps"] if s["kind"] == "cut"]
        if cut_steps:
            # Pad alone cannot fix this: leaving extra video in place
            # would shift everything after it out of sync.
            print("\nRefusing: the delay curve also has jump(s) where video is extra, not missing.")
            print("Pad can only fill gaps; it cannot remove video. Use 'repair' without --pad-only, which pads the gaps and cuts the extra video in one pass.")
            return
        if not pad_steps:
            print("\nRefusing: no sudden jump in the delay curve — there is no missing video to pad.")
            print("Use --warp-only for a smooth tempo drift, or 'repair' without a flag to let the curve decide.")
            return
    _run_edit(args, folder, song, video, dense, plan, label)


def _latest_orig(folder):
    """Kept for compatibility: the latest backup across both
    stacks (see _latest_backup)."""
    return _latest_backup(folder)


def cmd_restore(args):
    """Undo the last swap (fix/trim): bring the latest backup
    back as video.mp4 — video.orig*.mp4 from a trim, or
    video.originaltiming*.mp4 from a fix, whichever was swapped
    most recently — and restore song.ini.bak.
    Reversible by design: the current video.mp4 is moved to the
    next name in the same backup stack (not deleted), and the
    current song.ini is copied to song.ini.before-restore before
    the bak is copied over it, so running restore again toggles back."""
    folder = Path(args.folder)
    video = folder / "video.mp4"
    orig = _latest_orig(folder) if not getattr(args, "only_ini", False) else None
    ini = folder / "song.ini"
    ini_bak = folder / "song.ini.bak"
    do_ini = not getattr(args, "only_video", False) and ini_bak.is_file()
    if orig is None and not do_ini:
        # A refusal, not an error: print and return (exit 0) so the
        # GUI can label it "Skipped", like fix/trim/repair refusals.
        print("Nothing to restore: no video.orig*.mp4, no video.originaltiming*.mp4, and no song.ini.bak in this folder.")
        return
    if orig is not None:
        print(f"Video: {orig.name} -> video.mp4" + (f" (current video.mp4 -> next {_backup_family(orig)} name)" if video.is_file() else ""))
    if do_ini:
        print(f"song.ini: song.ini.bak -> song.ini (current song.ini -> song.ini.before-restore)")
    if args.dry_run:
        print("Dry run: nothing changed.")
        return
    if orig is not None:
        if video.is_file():
            nxt = _next_backup_name(folder, _backup_family(orig))
            shutil.move(str(video), str(nxt))
            print(f"  Moved current video.mp4 -> {nxt.name}")
        shutil.move(str(orig), str(video))
        print(f"  Restored {orig.name} -> video.mp4")
    if do_ini:
        if ini.is_file():
            shutil.copy(str(ini), str(folder / "song.ini.before-restore"))
        shutil.copy(str(ini_bak), str(ini))
        print("  Restored song.ini.bak -> song.ini")
    # Re-measure the restored video, so the user sees the offset
    # that now applies (and the measure cache is refreshed for it).
    try:
        song, _v, _n = find_audio(folder)
        r, _fc, _at = measure_cached(folder, song, video)
        print(f"\nRestored video measures at: video_start_time = {r['offset_ms']:.2f}")
        print_result(r, verbose=False)
    except SystemExit as e:
        print(f"\nCould not auto-measure the restored video ({e}). Next: measure, then apply.")


def backup_files(folder, include_retimed=False, only_video=False, only_ini=False,
                 only_audacity=False, keep_audacity=False):
    """Known backup files in a song folder, with safety checks.

    Only these exact patterns are ever deleted by cleanup:
      video.orig.mp4, video.orig1.mp4, video.orig2.mp4, ... (trim backups)
      video.originaltiming.mp4, video.originaltiming1.mp4, ... (fix backups)
      video.retimed.mp4, video.retimed1.mp4, ... (only with --include-retimed)
      song.ini.bak, song.ini.original, song.ini.before-restore
      audacity_preview/ (the whole folder, by default — see below)
      sync_preview/ (the whole folder, by default — see below)
    A video backup is only listed if video.mp4 still exists, and an ini
    backup only if song.ini still exists, so cleanup can never leave a
    folder with no video or no ini. Nothing else in the folder is touched.
    Audacity previews are disposable copies (the originals are untouched),
    so deleting audacity_preview/ can never leave a folder without a video
    or ini — but close Audacity first if a preview is still open there.
    The macro copy in Audacity's own Macros folder is NOT touched.
    """
    folder = Path(folder)
    out = []
    video_exists = (folder / "video.mp4").is_file()
    ini_exists = (folder / "song.ini").is_file()
    for p in sorted(folder.iterdir()):
        if not p.is_file():
            continue
        kind = None
        if re.match(r"^video\.orig\d*\.mp4$", p.name, re.IGNORECASE):
            kind = "video backup"
        elif re.match(r"^video\.originaltiming\d*\.mp4$", p.name, re.IGNORECASE):
            kind = "video backup"
        elif include_retimed and re.match(r"^video\.retimed\d*\.mp4$", p.name, re.IGNORECASE):
            kind = "retimed file"
        elif p.name.lower() in ("song.ini.bak", "song.ini.original", "song.ini.before-restore"):
            kind = "ini backup"
        if kind is None:
            continue
        if only_audacity:
            continue
        if kind == "ini backup" and only_video:
            continue
        if kind != "ini backup" and only_ini:
            continue
        if kind == "ini backup" and not ini_exists:
            continue
        if kind != "ini backup" and not video_exists:
            continue
        out.append((p, kind))
    # Audacity preview folder: included by default, excluded only with
    # --keep-audacity, and the only thing listed with --only-audacity.
    preview = folder / "audacity_preview"
    if preview.is_dir() and not keep_audacity and not only_video and not only_ini:
        out.append((preview, "audacity preview"))
    # Sync preview clips (see `preview`): disposable, like the Audacity
    # previews. Included by default, but never with --only-audacity,
    # --only-video, or --only-ini (those are specific to their own kinds).
    sync_preview = folder / "sync_preview"
    if sync_preview.is_dir() and not only_audacity and not only_video and not only_ini:
        out.append((sync_preview, "sync preview"))
    return out


def _dir_size(path):
    total = 0
    for p in Path(path).rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def cmd_cleanup(args):
    root = Path(args.folder)
    total_bytes = 0
    total_files = 0
    any_found = False
    for folder in iter_song_folders(root):
        backs = backup_files(folder, include_retimed=args.include_retimed,
                             only_video=args.only_video, only_ini=args.only_ini,
                             only_audacity=getattr(args, "only_audacity", False),
                             keep_audacity=getattr(args, "keep_audacity", False))
        if not backs:
            continue
        any_found = True
        print(f"\n{folder}:")
        for p, kind in backs:
            if p.is_dir():
                size = _dir_size(p)
                n = sum(1 for _ in p.rglob("*") if _.is_file())
                total_bytes += size
                total_files += n
                print(f"  {kind}: {p.name}/ ({n} file(s), {size / 1024 / 1024:.1f} MB)")
                if kind == "audacity preview":
                    print("    (close Audacity first if this preview is still open there)")
                if args.confirm:
                    try:
                        shutil.rmtree(p)
                        print("    -> deleted")
                    except OSError as e:
                        print(f"    -> FAILED to delete: {e}")
                continue
            size = p.stat().st_size
            total_bytes += size
            total_files += 1
            print(f"  {kind}: {p.name} ({size / 1024 / 1024:.1f} MB)")
            if args.confirm:
                try:
                    p.unlink()
                    print("    -> deleted")
                except OSError as e:
                    print(f"    -> FAILED to delete: {e}")
    if not any_found:
        print("No backup files found (video.orig*.mp4, video.originaltiming*.mp4, song.ini.bak, audacity_preview/, sync_preview/"
              + (", video.retimed*.mp4" if args.include_retimed else "") + ").")
        return
    print(f"\n{total_files} file(s), {total_bytes / 1024 / 1024:.1f} MB total.")
    if not args.confirm:
        print("Dry run: nothing was deleted. Deletion is permanent (it does not go to the Recycle Bin).")
        print("Re-run with --confirm once you have tested the retimed video and the new ini in YARG.")
    else:
        print("Deleted. The current video.mp4 and song.ini were not touched.")


def _to_wav(src, dst, pan=None):
    """Convert src audio to a stereo 44.1 kHz wav, with NO padding and NO
    silence added. The clip itself is untouched; any delay is applied
    later as a clip move inside Audacity, not baked into the file.

    pan: None (clean stereo copy, as before), "left", or "right".
    With pan, the preview wav is a mono sum of the original placed in
    only one channel (the other channel is silent), so that in Audacity
    the top track is heard in the left ear and the bottom track in the
    right ear. This is done in Python (numpy) after the ffmpeg
    conversion, not with ffmpeg's pan filter, whose channel syntax
    proved unreliable across ffmpeg versions. Timing is unchanged;
    only channel placement changes. Originals are untouched.
    """
    if pan is None:
        cmd = ["ffmpeg", "-y", "-i", str(src), "-vn", "-ac", "2", "-ar", "44100", str(dst)]
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            die(f"ffmpeg failed converting {src}:\n{p.stderr}")
        return dst
    # Convert first, then pan the wav in Python for determinism.
    tmp = Path(str(dst) + ".tmp.wav")
    cmd = ["ffmpeg", "-y", "-i", str(src), "-vn", "-ac", "2", "-ar", "44100", str(tmp)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        die(f"ffmpeg failed converting {src}:\n{p.stderr}")
    try:
        import wave
        with wave.open(str(tmp), "rb") as w:
            nch, sw, rate, nframes = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(nframes)
        if sw != 2 or nch not in (1, 2):
            # Unexpected wav format: fall back to the clean copy rather
            # than failing the whole audacity command over panning.
            print(f"Warning: unexpected preview wav format (channels={nch}, width={sw}); keeping clean copy, not panned.")
            shutil.move(str(tmp), str(dst))
            return dst
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float64)
        if nch == 2:
            data = data.reshape(-1, 2)
            mono = (data[:, 0] + data[:, 1]) / 2.0
        else:
            mono = data
        out = np.zeros((len(mono), 2), dtype=np.float64)
        if pan == "left":
            out[:, 0] = mono
        else:
            out[:, 1] = mono
        pcm = np.clip(np.round(out), -32768, 32767).astype(np.int16)
        with wave.open(str(dst), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm.tobytes())
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return dst


def _audacity_shift_commands(delay_s):
    """Scripting commands that move track 1 (the delayed track, imported
    second) so its clip starts at delay_s, with empty space before it —
    not silence inside the clip. Verified against Audacity's scripting
    reference: SelectTime, SelectTracks (Track/TrackCount/Mode), and
    Align_StartToSelStart (Start to Cursor/Selection Start)."""
    return [
        f'SelectTime: Start="{delay_s:.5f}" End="{delay_s:.5f}"',
        "SelectTracks: Track=1 TrackCount=1 Mode=Set",
        "Align_StartToSelStart:",
        'SelectTime: Start="0" End="0"',
        "SelectTracks: Track=0 TrackCount=0 Mode=Set",
    ]


def _try_audacity_pipe(commands, wait_s=8):
    """Best-effort mod-script-pipe send. Returns (ok, note). Audacity
    must already be running with mod-script-pipe enabled (Edit >
    Preferences > Modules > mod-script-pipe = Enabled, then restart).
    If the pipe is not there, this fails fast and the caller falls back
    to the macro / manual Align steps. This path is NOT tested in this
    environment (no Audacity GUI here); it is offered, not guaranteed."""
    import threading, time
    if os.name == "nt":
        to_path = r"\\.\pipe\ToSrvPipe"
        from_path = r"\\.\pipe\FromSrvPipe"
    else:
        to_path = "/tmp/audacity_script_pipe_to"
        from_path = "/tmp/audacity_script_pipe_from"
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if os.path.exists(to_path):
            break
        time.sleep(0.5)
    else:
        return False, f"mod-script-pipe not found at {to_path} (is Audacity running with mod-script-pipe enabled?)"
    responses = []

    def _reader():
        try:
            with open(from_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    responses.append(line)
        except Exception:
            pass

    threading.Thread(target=_reader, daemon=True).start()
    try:
        with open(to_path, "w", encoding="utf-8") as f:
            for c in commands:
                f.write(c + "\n")
                f.flush()
                time.sleep(0.3)
    except Exception as e:
        return False, f"could not write to pipe: {e}"
    time.sleep(1.0)
    return True, f"commands written to pipe ({len(responses)} response lines read)"


def find_audacity_exe(explicit=None):
    """Find Audacity's exe. Windows installers do NOT put Audacity on
    PATH, so which() alone misses most installs. Returns a path string
    or None. Also tries the already-running Audacity process on Windows,
    which is the one case that matters when Audacity is already open."""
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return str(p)
        print(f"Warning: --audacity-exe {explicit} not found, searching instead.")
    saved = cfg.get("audacity_exe")          # chosen on the GUI's Settings page
    if saved and Path(saved).is_file():
        return saved
    exe = shutil.which("audacity") or shutil.which("audacity.exe")
    if exe:
        return exe
    candidates = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(env)
        if base:
            candidates.append(Path(base) / "Audacity" / "audacity.exe")
            candidates.append(Path(base) / "Programs" / "Audacity" / "audacity.exe")
    candidates += [
        Path(r"C:\Program Files\Audacity\audacity.exe"),
        Path(r"C:\Program Files (x86)\Audacity\audacity.exe"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    # Already-running Audacity: ask Windows where its exe lives.
    if os.name == "nt":
        try:
            p = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-Process audacity -ErrorAction SilentlyContinue "
                 "| Select-Object -First 1).Path"],
                capture_output=True, text=True, timeout=10)
            path = (p.stdout or "").strip()
            if path and Path(path).is_file():
                return path
        except Exception:
            pass
    return None


def _prune_audacity_runs(base_dir):
    """Best-effort removal of earlier audacity preview runs (1.23.0).

    Deletes old run-* subfolders and the fixed-name files that runs
    before 1.23.0 wrote straight into audacity_preview/. Anything still
    open in Audacity is locked on Windows; it is left in place, quietly,
    and goes on a later run or with cleanup. Only files this command
    writes are touched."""
    base_dir = Path(base_dir)
    for d in sorted(base_dir.glob("run-*")):
        if d.is_dir():
            try:
                shutil.rmtree(d)
            except OSError:
                pass
    for pat in ("*.wav", "sync.lof", "sync_delay.txt"):
        for f in base_dir.glob(pat):
            if f.is_file():
                try:
                    f.unlink()
                except OSError:
                    pass


def cmd_audacity(args):
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    if getattr(args, "no_cache", False):
        r = measure(song, video)
    else:
        r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    print_result(r, verbose=False)
    r, _off_src = _offset_from_ini(r, folder, args, "Audacity")
    if _off_src == "measured" and r.get("offset_unreliable"):
        # The standard offset is not to be trusted here — on a
        # repetitive song its global lag can sit seconds away from
        # the true alignment, and Audacity would place the clip
        # there. Use the dense curve's initial level instead: the
        # first run's value at the start of the song. If the dense
        # measurement cannot classify either, keep the standard
        # offset (with its warning) rather than failing the
        # Audacity export over it.
        try:
            dense_a = _dense_measure_refs(
                folder, song, video,
                explicit_song=bool(getattr(args, "song", None)))
            plan_a = analyse_curve(dense_a)
            if plan_a["runs"]:
                dense_ms = _offset_at_run(plan_a["runs"][0], 0.0) * 1000
                print(f"  Standard offset is unreliable; using the dense measurement's "
                      f"initial level ({dense_ms:.2f} ms) for the Audacity shift instead.")
                r = dict(r)
                r["offset_ms"] = float(dense_ms)
        except (Exception, SystemExit):
            pass
    print()
    # Audacity is audio-only: it will not show the video picture. What it
    # can do is import the video's *audio* track, so you can see/hear
    # whether the waveforms line up. The picture sync in YARG follows the
    # same delay, so if the audio lines up, the video does too.
    print("Audacity note: this opens the video's audio track, not the picture.")
    print("No silence is added to any file. The delayed clip itself is")
    print("moved in Audacity, so it starts at the delay position with")
    print("empty space before it — its waveform timing is untouched.")
    print("Preview wavs are panned: the top track is left-channel only,")
    print("the bottom track is right-channel only, so you hear the two")
    print("tracks in separate ears. Originals are untouched.")
    if r["speed_mismatch"]:
        print(f"Warning: speed mismatch (drift {r['drift_ms']:.0f} ms). "
              "This shift lines things up at the middle, so the start "
              "and end will still drift apart. Use 'fix' first if you want "
              "a preview that lines up throughout.")
    offset = r["offset_ms"]
    delay_ms = abs(offset) if abs(offset) > 0.5 else 0.0
    delay_s = delay_ms / 1000.0
    # Import order: reference track first (stays at 0), delayed track
    # second, so the delayed track is always track 1 in Audacity.
    if offset < -0.5:
        delayed_name, delayed_is_video = "video audio", True
    elif offset > 0.5:
        delayed_name, delayed_is_video = song.name, False
    else:
        delayed_name, delayed_is_video = None, None
    if delayed_name:
        print(f"\nMove {delayed_name} so its clip starts at {delay_s:.5f} s ({delay_ms:.2f} ms).")
        print("The other track stays at 0.")
    else:
        print("\nOffset is ~0 ms: no move needed, both clips start at 0.")
    base_dir = Path(args.preview_dir) if args.preview_dir else folder / "audacity_preview"
    base_dir.mkdir(parents=True, exist_ok=True)
    # 1.23.0: each run writes into its own run-<timestamp> subfolder, so
    # Audacity can stay open between runs. Before, every run rewrote the
    # same fixed filenames, and the project still open in Audacity held
    # them locked, so a second run failed until Audacity was closed.
    # Older runs are removed first where possible; a run whose files
    # are still open in Audacity is locked and simply left for later
    # (cleanup deletes the whole audacity_preview/ folder anyway).
    _prune_audacity_runs(base_dir)
    preview_dir = base_dir / ("run-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    n = 1
    while preview_dir.exists():
        n += 1
        preview_dir = base_dir / ("run-" + datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{n}")
    preview_dir.mkdir(parents=True)
    print(f"Preview folder for this run: {preview_dir}")
    # Remove the old padded files from the previous version, if present,
    # so they are not mistaken for the clean copies.
    for old in base_dir.glob("*_aligned.wav"):
        try:
            old.unlink()
            print(f"Removed old padded preview file: {old.name}")
        except OSError:
            pass
    stem = Path(song).stem  # 'vocals' or 'song' — whichever was relevant
    song_wav = preview_dir / f"{stem}.wav"
    video_wav = preview_dir / "video_audio.wav"
    # Import order: reference track first (stays at 0), delayed track
    # second, so the delayed track is always track 1 in Audacity.
    # Panning is baked in by that order: top track -> left ear only,
    # bottom track -> right ear only, so sync differences are heard
    # as left/right separation, not as a centred mix.
    ordered = [video_wav, song_wav] if delayed_is_video is False else [song_wav, video_wav]
    # delayed_is_video False (delayed = song) -> video first, song second.
    # delayed_is_video True (delayed = video) -> song first, video second.
    # No shift -> song first, video second (order above already gives that).
    pan_for = {ordered[0]: "left", ordered[1]: "right"}
    print(f"\nWriting {song_wav} (mono sum, {pan_for[song_wav]} channel only — top/bottom tracks are left/right in Audacity)")
    _to_wav(song, song_wav, pan=pan_for[song_wav])
    print(f"Writing {video_wav} (mono sum, {pan_for[video_wav]} channel only)")
    _to_wav(video, video_wav, pan=pan_for[video_wav])
    macro_path = None
    if delayed_name:
        macro_path = preview_dir / "sync_delay.txt"
        macro_path.write_text("\n".join(_audacity_shift_commands(delay_s)) + "\n")
        print(f"\nMacro written: {macro_path}")
        print("It does: set cursor to the delay, select track 1 only,")
        print("Tracks > Align Tracks > Start to Cursor/Selection Start,")
        print("then reset the cursor to 0. No silence is added.")
        # Try to make the macro available in Audacity's own Macros menu.
        appdata = os.environ.get("APPDATA")
        macro_dirs = []
        if appdata:
            macro_dirs.append(Path(appdata) / "audacity" / "Macros")
        home = Path.home()
        macro_dirs.append(home / "AppData" / "Roaming" / "audacity" / "Macros")
        for d in macro_dirs:
            if d.is_dir():
                try:
                    shutil.copyfile(macro_path, d / "RhythmSync Delay.txt")
                    print(f"Copied macro to Audacity Macros folder: {d / 'RhythmSync Delay.txt'}")
                    print("So in Audacity you can use: Tools > Apply Macro > RhythmSync Delay")
                    print("If Audacity was already open when this was copied, restart Audacity")
                    print("first — macros are only loaded at startup.")
                    break
                except OSError:
                    pass
        else:
            print("Audacity Macros folder not found, so the macro is only in the preview folder.")
            print("Import it once with: Tools > Macro Manager > Import, then Tools > Apply Macro.")
    # LOF file: Audacity's own batch-import format. Passing two wav files
    # on the command line is "Open", not "Import" — Audacity opens each
    # in its own window (or only the front one is visible), which is why
    # only one track showed up before. A single .lof argument imports
    # both files as tracks in ONE window, in order, and its `offset`
    # parameter moves the delayed clip to start at the delay, with
    # empty space before it and no silence in the file. Filenames only
    # are used, since the .lof sits in the same folder as the wavs.
    lof_path = preview_dir / "sync.lof"
    lof_lines = []
    for i, p in enumerate(ordered):
        if i == 1 and delayed_name:
            lof_lines.append(f'file "{p.name}" offset {delay_s:.5f}')
        else:
            lof_lines.append(f'file "{p.name}"')
    lof_path.write_text("\n".join(lof_lines) + "\n")
    print(f"\nLOF written: {lof_path}")
    for line in lof_lines:
        print(f"  {line}")
    print("Opening this .lof in Audacity imports both tracks into one")
    print("window, with the delayed clip already at its delay position.")
    print("No macro or pipe step is needed for the move itself.")
    if getattr(args, "pipe", False):
        print("\nNote: --pipe is no longer needed — the LOF already moves")
        print("the clip on open, so the pipe step is skipped.")
    print("\nFallback if a future Audacity version stops supporting LOF:")
    if delayed_name:
        print(f"  1. Import both wavs by hand, reference first, delayed second.")
        print(f"  2. Click the {delayed_name} track's panel so only that track is selected.")
        print(f"  3. Type {delay_s:.5f} into the Selection Start box at the bottom.")
        print("  4. Tracks > Align Tracks > Start to Cursor/Selection Start.")
        print("  Or apply the RhythmSync Delay macro written above.")
    else:
        print("  Both clips already start at 0; just import both wavs.")
    print("Audacity can stay open: the next run writes to a new run folder.")
    print("Delete the audacity_preview folder (or run cleanup) when you are done checking.")
    if args.no_launch:
        print(f"\nFiles ready (not launched). Open this in Audacity: {lof_path}")
        print("In Audacity: File > Open, Files of type > List of files in")
        print("basic text format, then pick sync.lof.")
        return
    exe = find_audacity_exe(getattr(args, "audacity_exe", None))
    if not exe:
        print("\nAudacity was NOT launched: its exe was not found on PATH,")
        print("in the usual install folders, or as a running process.")
        print("Windows installers do not put Audacity on PATH, so this is")
        print("expected, not a crash. Open the LOF yourself instead:")
        print(f"  File > Open, Files of type > List of files in basic text")
        print(f"  format, then pick: {lof_path}")
        print("That imports both tracks into one window, already shifted.")
        print("To make the tool launch Audacity next time, find its exe")
        print("(Task Manager > Audacity > right-click > Open file location,")
        print("or right-click its shortcut > Properties) and run with:")
        print('  audacity --audacity-exe "C:\\path\\to\\audacity.exe"')
        return
    print(f"\nOpening in Audacity with the LOF (one window, both tracks): {exe} {lof_path}")
    try:
        _popen_apart([exe, str(lof_path.resolve())])
    except OSError as e:
        print(f"Could not launch Audacity ({e}). Open the LOF above by hand.")


def _popen_apart(cmd):
    """Starts a program that stays open when RhythmSync is closed."""
    try:
        return subprocess.Popen(cmd, creationflags=0x01000000 if os.name == "nt" else 0)     # BREAKAWAY_FROM_JOB
    except OSError:
        return subprocess.Popen(cmd)


SEARCH_CACHE_NAME = ".yarg_search.json"


def _strip_search_entry(e):
    return {
        "id": e.get("id"), "title": e.get("title"), "channel": e.get("channel"),
        "duration": e.get("duration"), "height": e.get("height"),
        "webpage_url": e.get("webpage_url"), "clean_url": e.get("clean_url") or clean_video_url(e),
        "tier": e.get("tier"), "tier_name": e.get("tier_name"),
        "duration_diff_pct": e.get("duration_diff_pct"), "score": e.get("score"),
        "relevance": e.get("relevance"), "relevance_breakdown": e.get("relevance_breakdown"),
    }


def save_search_cache(folder, query, artist, title, song_len, ranked):
    """Save the ranked list for this folder's search, so a later
    --download can use exactly the list the user already saw,
    instead of re-searching (and possibly re-ranking) first."""
    from datetime import datetime
    data = {
        "query": query, "artist": artist, "title": title, "song_len": song_len,
        "searched_at": datetime.now().astimezone().isoformat(),
        "ranked": [_strip_search_entry(e) for e in ranked],
    }
    try:
        (Path(folder) / SEARCH_CACHE_NAME).write_text(json.dumps(data, indent=2))
    except OSError:
        pass
    return data


def load_search_cache(folder, query):
    """Return (ranked, searched_at) if a cached search for exactly
    this query exists in this folder, else (None, None). Query
    matching is the stale-cache guard: a different artist/title
    or --query never reuses another search's list."""
    path = Path(folder) / SEARCH_CACHE_NAME
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None, None
    if (data.get("query") or "").strip().lower() != (query or "").strip().lower():
        return None, None
    ranked = data.get("ranked") or []
    return (ranked, data.get("searched_at")) if ranked else (None, None)


TIE_LOOKUPS = 4


def fill_tie_heights(ranked, artist, song_len, title):
    """The search listing has no resolution, so results that tie keep
    YouTube's order and a low-resolution copy can come first. When the
    best results tie, their resolution is read from their own pages
    (at most TIE_LOOKUPS) and the list is ranked again. It stops at
    the first sign that YouTube blocks this PC; then, and when nothing
    could be read, the list stays as it was."""
    import threading
    if not ranked or ranked[0]["tier"] > 4:
        return ranked
    tie = [e for e in ranked if (e["tier"], e["score"]) == (ranked[0]["tier"], ranked[0]["score"])
           and e.get("id") and e.get("height") is None][:TIE_LOOKUPS]
    if len(tie) < 2:
        return ranked
    p = subprocess.Popen(["yt-dlp", "--skip-download", "--no-playlist", "--no-warnings", "--ignore-errors",
                          "--print", "%(id)s %(height)s"] + [e["clean_url"] for e in tie],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    late = threading.Timer(60, p.kill)
    late.start()
    got, blocked = {}, False
    try:
        for line in p.stdout:
            if re.search(r"confirm you.{1,3}re not a bot|HTTP Error 429", line, re.I):
                blocked = True
                p.kill()
                break
            a = line.split()
            if len(a) == 2 and a[1].isdigit():
                got[a[0]] = int(a[1])
    finally:
        late.cancel()
        p.stdout.close()
        p.wait()
    if blocked:
        print("Note: YouTube refused the resolution look-up, so the results keep YouTube's order.")
        return ranked
    if not got:
        return ranked
    print(f"Looked up the resolution of {len(got)} results that tie.")
    return rank_candidates([dict(e, height=got.get(e.get("id"), e.get("height"))) for e in ranked],
                           artist, song_len, title)


def yt_dlp_search_entries(query, limit):
    """Run a yt-dlp ytsearch with --dump-json and return the raw
    entries. Only the search listing is read (--flat-playlist), not
    each result's own page: YouTube blocks a PC that opens many
    pages. The listing has the title, channel and length, but not
    the resolution. Tolerates partial failures. YouTube search results
    often include videos that are no longer available (removed,
    private, region-blocked), and yt-dlp exits non-zero for those
    even when it also returned good results — the old code died
    on any non-zero exit and threw all of them away. Now: if any
    usable JSON entries came back, continue with those and report
    which results were skipped; only die if nothing usable came
    back at all. The repeated 'No supported JavaScript runtime'
    warning is also surfaced once, as a tip, instead of flooding
    the output: installing Deno gives yt-dlp a JS runtime."""
    if not shutil.which("yt-dlp"):
        die("yt-dlp was not found. Install it with: winget install yt-dlp  (or: pip install yt-dlp)")
    cmd = ["yt-dlp", "--dump-json", "--flat-playlist", "--no-playlist", f"ytsearch{limit}:{query}"]
    # yt-dlp is told to write UTF-8 and is read as UTF-8 (Windows' own code page turned ' into 3 odd characters)
    p = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    entries = []
    for line in p.stdout.splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    entries = [e for e in entries if e.get("live_status") not in ("is_live", "is_upcoming")]
    if "No supported JavaScript runtime" in (p.stderr or ""):
        print("Tip: yt-dlp has no JavaScript runtime installed, so YouTube")
        print("extraction is deprecated and some formats may be missing.")
        print("Install one with: winget install DenoLand.Deno")
    if p.returncode != 0:
        if not entries:
            die(f"yt-dlp search failed:\n{p.stderr}")
        skipped = []
        for line in (p.stderr or "").splitlines():
            m = re.search(r"\[youtube\]\s+(\S+):\s+This video is not available", line)
            if m and m.group(1) not in skipped:
                skipped.append(m.group(1))
        print(f"Note: yt-dlp reported errors, but returned {len(entries)} usable "
              f"result(s); continuing with those.")
        if skipped:
            print(f"Skipped unavailable results: {', '.join(skipped)}")
    return entries


def _has_audio_stream(path):
    """True if ffprobe finds an audio stream in the file."""
    if not shutil.which("ffprobe"):
        return True  # cannot check; let ffmpeg decide downstream
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return "audio" in (probe.stdout or "")


def _offset_from_ini(r, folder, args, what):
    """1.23.6: audacity and preview show the folder's ACTUAL sync, as
    trim does since 1.23.4: --offset MS, else the set song.ini
    video_start_time, else (blank ini, or --use-measured) the
    measurement. Returns (r, source) where r carries the chosen offset
    and no slope, so the whole song is placed at that one delay — the
    same thing YARG does with the ini value."""
    base_ms, src = None, "measured"
    if getattr(args, "offset", None) is not None:
        base_ms, src = float(args.offset), "--offset"
    elif not getattr(args, "use_measured", False):
        ini_status, ini_val = read_ini_status(Path(folder) / "song.ini")
        if ini_status == "set":
            base_ms, src = float(ini_val), "song.ini"
    if base_ms is None:
        return r, src
    r = dict(r)
    measured = r["offset_ms"]
    r["offset_ms"] = base_ms
    r["slope"] = None
    r["offset_unreliable"] = False
    print(f"\n{what} uses video_start_time = {base_ms:.2f} ms (from {src}); "
          f"the fresh measurement says {measured:.2f} ms. Pass --use-measured to use that instead.")
    return r, src


def _video_time_for_song_time(r, t):
    """Video time (seconds) where song time t appears, from the
    alignment fit: intercept + (1 + slope) * t with a usable slope
    fit, else the global offset."""
    if r.get("slope") is not None and r.get("n_agree", 0) >= 3:
        return r["intercept"] + (1.0 + r["slope"]) * t
    return t + r["offset_ms"] / 1000.0


def _find_vlc():
    """VLC's exe, via PATH or the usual install locations, or None."""
    for name in ("vlc", "vlc.exe"):
        p = shutil.which(name)
        if p:
            return p
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            cand = Path(base) / "VideoLAN" / "VLC" / "vlc.exe"
            if cand.is_file():
                return str(cand)
    return None


def _srt_time(t):
    """Seconds as an SRT timestamp (HH:MM:SS,mmm)."""
    t = max(0.0, float(t))
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _repair_labels_srt(plan, start_s, end_s, srt_path):
    """Write an SRT labelling what repair did to each segment of
    the preview window [start_s, end_s] (song times), for burning
    in with ffmpeg's subtitles filter. Times are relative to the
    clip start. A retimed segment reads 'warp +1.2%' (local speed
    as a percentage; 'retime +0.36%' for the single-retime
    constant case), a pad reads 'pad 0.3s' (its duration), and a
    cut — whose material is gone from the output — flashes
    'cut 5.1s' for about a second at the boundary where it
    happened. Segments that were not changed get no label.
    Returns True when at least one entry was written."""
    entries = []  # (clip_start, clip_end, text)

    def add(t0, t1, text):
        a = max(float(t0), start_s) - start_s
        b = min(float(t1), end_s) - start_s
        if b - a >= 0.05:
            entries.append((a, b, text))

    kind = plan.get("kind")
    for p in plan.get("pieces", []):
        if p.get("kind") == "pad":
            add(p["t0"], p["t1"], f"pad {p['t1'] - p['t0']:.1f}s")
        elif p.get("kind") == "content":
            slope = float(p.get("slope", 0.0))
            if abs(slope) >= 0.0005:
                if kind == "constant":
                    text = f"retime {slope * 100:+.2f}%"
                else:
                    text = f"warp {slope * 100:+.1f}%"
                add(p["t0"], p["t1"], text)
    for s in plan.get("steps", []):
        if s.get("kind") == "cut":
            add(s["t"], s["t"] + 1.0, f"cut {abs(s['delta']):.1f}s")
    if not entries:
        return False
    entries.sort()
    lines = []
    for i, (a, b, text) in enumerate(entries, 1):
        lines.append(f"{i}\n{_srt_time(a)} --> {_srt_time(b)}\n{text}\n")
    srt_path.write_text("\n".join(lines), encoding="utf-8")
    return True


def _subtitles_filter_arg():
    """The subtitles filter argument for the preview's label file.
    It is deliberately the RELATIVE path 'sync_preview/labels.srt':
    the subtitles filter cannot take a Windows path with a drive
    letter — it re-splits the filter argument on ':', even when the
    colon is escaped, and treats the rest of the path as the
    'original_size' option, which kills the whole preview. The
    ffmpeg call runs with cwd=folder, so the relative path resolves
    against the song folder and the filter argument has no colon
    (and no spaces) in it at all."""
    return "subtitles=sync_preview/labels.srt"


def _resolve_compare_video(folder, name):
    """Resolve a --compare-before/--compare-after filename to a video
    file inside the folder. The name must be a plain filename (no
    path traversal); the file must exist in the folder."""
    p = Path(name)
    if p.is_absolute() or ".." in p.parts:
        die(f"Compare video must be a filename in this folder, not a path: {name}")
    vid = (Path(folder) / p).resolve()
    if vid.parent != Path(folder).resolve() or not vid.is_file():
        die(f"Compare video not found in this folder: {name}")
    return vid


def _preview_compare(args, folder, song, video, r_after, start_s, end_s, length):
    """Build a side-by-side compare clip: two videos covering the
    same song window [start_s, end_s] at their own offsets, labelled
    at the top. The clip goes in <folder>/sync_preview/preview_compare.mp4.
    Read-only: video.mp4 and song.ini are never touched.

    Which two videos, in order:
    - --compare-before/--compare-after name them explicitly;
    - else, if an unswapped repair attempt (video.repaired.mp4)
      exists, the current video.mp4 (the original) goes on the left
      as BEFORE and the attempt on the right as AFTER;
    - else the latest backup goes on the left as BEFORE and the
      current video.mp4 on the right as AFTER.
    When specific files are named, the halves are labelled with
    their filenames (without .mp4) instead of BEFORE / AFTER."""
    before_name = getattr(args, "compare_before", None)
    after_name = getattr(args, "compare_after", None)
    if before_name or after_name:
        if not before_name or not after_name:
            die("preview --compare needs both --compare-before and --compare-after, or neither (auto-pick).")
        before_vid = _resolve_compare_video(folder, before_name)
        after_vid = _resolve_compare_video(folder, after_name)
        print(f"Measuring {before_vid.name} against the song for the left side...")
        r_before = measure(song, before_vid)
        print(f"Measuring {after_vid.name} against the song for the right side...")
        r_after_side = measure(song, after_vid)
        label_before, label_after = before_vid.stem, after_vid.stem
        pair = (("before", r_before, before_vid), ("after", r_after_side, after_vid))
    else:
        repaired = folder / "video.repaired.mp4"
        backup = _latest_backup(folder)
        if repaired.is_file():
            # An unswapped repair attempt: the current video.mp4 is
            # the original (BEFORE), the attempt is the AFTER side.
            # Its offset is the current measurement (r_after); the
            # attempt is measured fresh.
            print(f"Comparing the unswapped repair attempt ({repaired.name}) against the current video.mp4...")
            print(f"Measuring {repaired.name} against the song for the right side...")
            r_before = r_after
            r_after_side = measure(song, repaired)
            label_before, label_after = "BEFORE", "AFTER"
            pair = (("before", r_before, video), ("after", r_after_side, repaired))
        elif backup is not None:
            print(f"Measuring the backup video ({backup.name}) against the song for the 'before' side...")
            r_before = measure(song, backup)
            r_after_side = r_after
            label_before, label_after = "BEFORE", "AFTER"
            pair = (("before", r_before, backup), ("after", r_after_side, video))
        else:
            die("Nothing to compare: no fix/repair has been applied yet — "
                "there is no backup video (video.orig*.mp4 or "
                "video.originaltiming*.mp4) and no unswapped repair attempt "
                "(video.repaired.mp4) in this folder.")
    print(f"  Before: offset {r_before['offset_ms']:.2f} ms (confidence {r_before['confidence']:.1f})")
    print(f"  After:  offset {r_after_side['offset_ms']:.2f} ms (confidence {r_after_side['confidence']:.1f})")
    # Each side's video window, from its own offset — the same song
    # window, so the same moment plays on both sides. Where a video
    # does not cover the window, its half is padded with black.
    sides = []
    for label, r, vid in pair:
        v_start = _video_time_for_song_time(r, start_s)
        v_end = v_start + length
        a_start = max(0.0, v_start)
        a_end = min(r["video_len"], v_end)
        avail = a_end - a_start
        if avail < 1.0:
            die(f"The preview window maps outside the {label} video (song starts after the video ends, or vice versa). "
                "Try --at with a different song time.")
        sides.append({
            "label": label, "video": vid,
            "avail_start": a_start, "avail": avail,
            "pad_start": max(0.0, -v_start), "pad_end": max(0.0, v_end - r["video_len"]),
        })
    out_dir = folder / "sync_preview"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "preview_compare.mp4"
    tmp = out_dir / "preview_compare.tmp.mp4"
    # Side labels, top-left and top-right of the combined frame,
    # for the whole clip. (The repair segment labels are not
    # added here — they sit at the bottom centre of the frame, which
    # in a side-by-side clip is the boundary between the two halves.)
    cmp_srt = out_dir / "compare_labels.srt"
    cmp_srt.write_text(
        f"1\n{_srt_time(0)} --> {_srt_time(length)}\n{{\\an7}}{label_before}\n\n"
        f"2\n{_srt_time(0)} --> {_srt_time(length)}\n{{\\an9}}{label_after}\n",
        encoding="utf-8",
    )
    # Window-cut per side, then hstack, then the labels. Each side
    # is padded to exactly `length` so the two halves stay in step.
    audio_inputs = preview_audio_inputs(folder, args, song)
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for s in sides:
        cmd += ["-ss", f"{s['avail_start']:.3f}", "-t", f"{s['avail']:.3f}", "-i", str(s["video"])]
    for a in audio_inputs:
        cmd += ["-ss", f"{start_s:.3f}", "-t", f"{length:.3f}", "-i", str(a)]
    filters = []
    for i, s in enumerate(sides):
        f = f"[{i}:v]"
        if s["pad_start"] > 0 or s["pad_end"] > 0:
            f += f"tpad=start_duration={s['pad_start']:.3f}:stop_duration={s['pad_end']:.3f},"
        f += "setsar=1"
        filters.append(f + f"[v{i}]")
    # 1.27.17: the clip's length, worked out here: -shortest (which made ffmpeg hold a lot of video in memory,
    # ~11 GB on big 4K previews) is replaced by -t of the same length, the shorter of picture and sound
    T = min(max(_preview_side_len(s["video"], s["avail_start"], s["avail"], s["pad_start"], s["pad_end"])
                for s in sides), _preview_audio_len(audio_inputs, start_s, length))
    trim = _preview_trim(T, [s["video"] for s in sides])
    filters.append("[v0][v1]hstack=inputs=2,subtitles=sync_preview/compare_labels.srt" + ("," + trim if trim else "") + "[v]")
    audio_map = "2:a:0"
    if len(audio_inputs) > 1:
        # Same mix over both halves.
        amix = "".join(f"[{i + 2}:a]" for i in range(len(audio_inputs)))
        amix += f"amix=inputs={len(audio_inputs)}:normalize=1[aout]"
        filters.append(amix)
        audio_map = "[aout]"
    cmd += ["-filter_complex", ";".join(filters),
            "-map", "[v]", "-map", audio_map,
            "-c:v", "libx264", "-crf", "18", "-ac", "2", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-t", f"{T:.3f}", str(tmp)]
    # cwd=folder so the relative SRT path in the subtitles filter
    # resolves against the song folder (see _subtitles_filter_arg).
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, cwd=folder)
    if p.returncode != 0 or not tmp.is_file():
        try:
            tmp.unlink()
        except OSError:
            pass
        die("ffmpeg failed to build the compare clip.")
    tmp.replace(out)
    print(f"\nCompare: {out}")
    print(f"  Song {start_s:.1f} s to {end_s:.1f} s ({length:.1f} s) — {label_before} on the left, {label_after} on the right")
    print("  video.mp4 and song.ini were not touched. Delete sync_preview/ when you are done checking.")
    if getattr(args, "open", False):
        vlc = _find_vlc()
        if vlc:
            _popen_apart([vlc, str(out)])
            print(f"Opened the compare clip in VLC ({vlc}).")
        else:
            print("VLC was not found, so opening the clip in the default player instead.")
            try:
                if os.name == "nt":
                    os.startfile(out)  # noqa: S606 - local file the tool just wrote
                elif shutil.which("xdg-open"):
                    subprocess.Popen(["xdg-open", str(out)])
                else:
                    print("Could not open the clip on this platform; play it from the path above.")
            except OSError as e:
                print(f"Could not open the clip ({e}); play it from the path above.")


def _media_duration(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    try:
        return float((p.stdout or "").strip())
    except ValueError:
        return 0.0


def _preview_side_len(video, avail_start, avail, pad_start, pad_end):
    """1.27.17: how long one preview picture runs: the video cut (as far as the file really goes) plus any tpad."""
    vd, _a = _stream_durations(video)
    if vd is None:
        vd = _media_duration(video) or None
    pic = avail if vd is None else max(0.0, min(avail, vd - avail_start))
    return pad_start + pic + pad_end if (pad_start > 0 or pad_end > 0) else pic


def _preview_trim(T, videos):
    """The picture's end, as a filter on the video chain only (the sound still runs to T): the pictures that
    start more than half a picture before T, so the picture ends within half a picture of the sound's end
    (-shortest, used before 1.27.17, ended within about one picture of it; -t alone keeps one more).
    1.27.18: cut by TIME, not by a picture count (1.27.17 counted pictures, but hstack in Before/After passes
    a picture whenever EITHER side has a new one, so the count ran out early and the picture stopped while the
    sound went on). The picture length is that of the fastest video shown."""
    rates = [_probe_video_info(v)[0] for v in videos]
    fps = max([r for r in rates if r and r > 0] or [0])
    if fps <= 0:
        return None
    return f"trim=end={max(T - 0.5 / fps, 0.0):.4f}"


def _preview_audio_len(audio_inputs, start_s, length):
    """1.27.17: how long the preview's sound runs: each input cut to the window (shorter if the file ends
    first); several inputs are mixed with amix, which runs as long as the longest."""
    lens = []
    for a in audio_inputs:
        d = _media_duration(a)
        lens.append(length if d <= 0 else max(0.0, min(length, d - start_s)))
    return max(lens) if lens else length


def _stripped_preview_result(folder, song, video, args):
    """A measurement stand-in for a video with no audio: the delay from
    --offset or song.ini, lengths from ffprobe, and the repair plan from
    the measure cache when there is one (for the segment labels)."""
    folder = Path(folder)
    if getattr(args, "offset", None) is not None:
        off, src = float(args.offset), "--offset"
    else:
        st, val = read_ini_status(folder / "song.ini")
        if st != "set":
            die("This video has no audio track (stripped), so it cannot be measured, and "
                "song.ini has no video_start_time. Pass --offset MS to preview it.")
        off, src = float(val), "song.ini"
    stems = [p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXTS] or [Path(song)]
    song_len = max(_media_duration(p) for p in stems)
    r = {"offset_ms": off, "slope": None, "intercept": None, "n_agree": 0,
         "speed_mismatch": False, "drift_ms": 0.0, "confidence": 999.0,
         "vocals_mode": False, "offset_unreliable": False,
         "song_len": song_len, "video_len": _media_duration(video)}
    try:
        data = json.loads(_cache_path(folder).read_text())
        if data.get("repair_plan"):
            r["repair_plan"] = data["repair_plan"]
    except (OSError, ValueError):
        pass
    print(f"The video has no audio track (audio stripped), so it is not measured: the "
          f"preview places it at video_start_time = {off:.2f} ms (from {src}).")
    return r


def cmd_preview(args):
    """Build a short clip with the song/vocals audio laid over the
    video picture at the measured delay, so sync can be judged by
    watching it. By default the clip is the full song (the whole
    audio track); --length shortens it, centred on the middle of
    the song unless --at moves it. Read-only: video.mp4 and
    song.ini are never touched. The clip goes in
    <folder>/sync_preview/preview.mp4 (overwritten on a re-run;
    cleanup deletes the folder)."""
    folder, song, video = resolve_folder_song_video(args)
    if not video.is_file():
        die(f"Video not found: {video}")
    if not _has_audio_stream(video):
        # 1.24.6: a stripped video (strip-audio) cannot be measured, and
        # preview used to die trying ("Stream map '' matches no streams").
        # It does not need a measurement: the picture is placed at the
        # song.ini delay (or --offset), exactly as YARG does.
        r = _stripped_preview_result(folder, song, video, args)
        _off_src = "song.ini"
    else:
        if getattr(args, "no_cache", False):
            r = measure(song, video)
        else:
            r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
        print_result(r, verbose=False)
        r, _off_src = _offset_from_ini(r, folder, args, "Preview")
    if r["speed_mismatch"]:
        print(f"\nWarning: speed mismatch (drift {r['drift_ms']:.0f} ms). "
              "This clip is centred on the middle, where the delay is "
              "defined, so it can look right here while the start and "
              "end still drift apart. Use 'fix' first if you want a "
              "preview that lines up throughout.")
    elif r["confidence"] < (MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE):
        print(f"\nWarning: low confidence (score {r['confidence']:.1f}). "
              "Judging this clip is the point — watch it and decide by "
              "eye whether the offset is right.")
    is_vm, vm_reason = is_version_mismatch(r, folder)
    if is_vm:
        print(f"\nWarning: suspected different version ({vm_reason}). "
              "Watch the clip to judge whether this video is the same "
              "performance before applying the offset.")
    song_len, video_len = r["song_len"], r["video_len"]
    # No --length means the full song (the whole audio track); a
    # number longer than the song is clamped to it below.
    if getattr(args, "length", None) is None:
        length = song_len
    else:
        length = float(args.length)
        if length <= 0:
            die("Preview length must be positive.")
    length = min(length, song_len)
    centre = float(args.at) if getattr(args, "at", None) is not None else song_len / 2
    centre = max(0.0, min(song_len, centre))
    start_s = max(0.0, min(centre - length / 2, song_len - length))
    end_s = start_s + length
    if getattr(args, "compare", False):
        _preview_compare(args, folder, song, video, r, start_s, end_s, length)
        return
    # The clip is always `length` seconds long (the song's length,
    # clamped). Where the aligned video does not cover the window,
    # the picture is padded with black (tpad) instead of shortening
    # the clip — so a too-long request gives a preview of the full
    # song, with black before/after the video. Only when under 1 s
    # of video falls in the window is there nothing to show.
    video_start = _video_time_for_song_time(r, start_s)
    video_end = video_start + length
    avail_start = max(0.0, video_start)
    avail_end = min(video_len, video_end)
    avail = avail_end - avail_start
    if avail < 1.0:
        die("The preview window maps outside the video (song starts after the video ends, or vice versa). "
            "Try --at with a different song time.")
    pad_start = max(0.0, -video_start)
    pad_end = max(0.0, video_end - video_len)
    out_dir = folder / "sync_preview"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "preview.mp4"
    tmp = out_dir / "preview.tmp.mp4"
    # Segment labels, when this video was repaired: the plan rides
    # in the measure cache (see save_cache), so a preview of a
    # repaired video burns in what was done to each segment.
    srt_path = None
    plan = r.get("repair_plan")
    if plan:
        cand = out_dir / "labels.srt"
        if _repair_labels_srt(plan, start_s, end_s, cand):
            srt_path = cand
    # Window-cut, not a delay filter: the song audio is cut starting
    # at start_s and the video picture starting at avail_start, then
    # muxed. The sync comes from the different start points, so no
    # silence is baked into anything. The video is re-encoded (CRF 18,
    # like fix/trim) so the cut is frame-accurate; a stream copy would
    # seek to the nearest keyframe and shift the start.
    # The audio laid over the picture: the measure reference by
    # default, or the full mix with --full-mix (song.*, or every
    # non-blank stem mixed with amix). Several inputs need a
    # filter_complex — the video filters (tpad, subtitles) ride in
    # the same graph, and the mixed audio is mapped from it.
    audio_inputs = preview_audio_inputs(folder, args, song)
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-ss", f"{avail_start:.3f}", "-t", f"{avail:.3f}", "-i", str(video)]
    for a in audio_inputs:
        cmd += ["-ss", f"{start_s:.3f}", "-t", f"{length:.3f}", "-i", str(a)]
    vf = []
    # 1.27.17: -t with the length -shortest used to give (see _preview_compare), not -shortest
    T = min(_preview_side_len(video, avail_start, avail, pad_start, pad_end),
            _preview_audio_len(audio_inputs, start_s, length))
    trim = _preview_trim(T, [video])
    if pad_start > 0 or pad_end > 0:
        vf.append(f"tpad=start_duration={pad_start:.3f}:stop_duration={pad_end:.3f}")
    if srt_path is not None:
        vf.append(_subtitles_filter_arg())
    if trim:
        vf.append(trim)
    if len(audio_inputs) == 1:
        cmd += ["-map", "0:V:0", "-map", "1:a:0",
                "-c:v", "libx264", "-crf", "18", "-ac", "2", "-c:a", "aac", "-b:a", "192k"]
        if vf:
            cmd += ["-vf", ",".join(vf)]
    else:
        # Mix the stems (equal sum, default normalisation) and put
        # the video filters in the same filter graph.
        amix = "".join(f"[{i + 1}:a]" for i in range(len(audio_inputs)))
        amix += f"amix=inputs={len(audio_inputs)}:normalize=1[aout]"
        if vf:
            cmd += ["-filter_complex",
                    f"[0:V]{','.join(vf)}[vout];{amix}",
                    "-map", "[vout]", "-map", "[aout]"]
        else:
            cmd += ["-filter_complex", amix,
                    "-map", "0:V:0", "-map", "[aout]"]
        cmd += ["-c:v", "libx264", "-crf", "18", "-ac", "2", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-t", f"{T:.3f}", str(tmp)]
    # When the subtitles filter is in the chain, ffmpeg runs from
    # the song folder so the relative SRT path resolves there (see
    # _subtitles_filter_arg). The video, song and output paths are
    # absolute, so the working directory does not affect them.
    run_kwargs = {"stdin": subprocess.DEVNULL}
    if srt_path is not None:
        run_kwargs["cwd"] = folder
    p = subprocess.run(cmd, **run_kwargs)
    if p.returncode != 0 or not tmp.is_file():
        try:
            tmp.unlink()
        except OSError:
            pass
        die("ffmpeg failed to build the preview clip.")
    tmp.replace(out)
    print(f"\nPreview: {out}")
    pad_note = ""
    if pad_start > 0:
        pad_note += f", {pad_start:.1f} s black before the video"
    if pad_end > 0:
        pad_note += f", {pad_end:.1f} s black after the video"
    print(f"  Song {start_s:.1f} s to {end_s:.1f} s over video {avail_start:.1f} s to {avail_end:.1f} s "
          f"({length:.1f} s, offset {r['offset_ms']:.2f} ms{pad_note})")
    if srt_path is not None:
        print("  Segment labels burnt in at the bottom (what repair did to each part).")
    print("  video.mp4 and song.ini were not touched. Delete sync_preview/ when you are done checking.")
    if getattr(args, "open", False):
        vlc = _find_vlc()
        if vlc:
            _popen_apart([vlc, str(out)])
            print(f"Opened the preview in VLC ({vlc}).")
        else:
            print("VLC was not found, so opening the clip in the default player instead.")
            try:
                if os.name == "nt":
                    os.startfile(out)  # noqa: S606 - local file the tool just wrote
                elif shutil.which("xdg-open"):
                    subprocess.Popen(["xdg-open", str(out)])
                else:
                    print("Could not open the preview on this platform; play it from the path above.")
            except OSError as e:
                print(f"Could not open the preview ({e}); play it from the path above.")


def _strip_one(folder, args, quiet=False):
    """Strip one folder's video audio. Returns (status, saved_bytes, note).
    status is "stripped", "would_save" (dry run), "skipped", or "failed".
    Never dies here — the caller decides whether a failure is fatal
    (single-folder mode) or just one row in a bulk summary."""
    folder = Path(folder)
    video = folder / "video.mp4"
    if not video.is_file():
        return "skipped", 0, "no video.mp4"
    try:
        song, _v, _n = find_audio(folder)
    except SystemExit as e:
        return "skipped", 0, f"no usable audio: {e}"
    ini_status, _ini_val = read_ini_status(folder / "song.ini")
    if ini_status in ("missing", "blank", "no_line"):
        return "skipped", 0, f"delay not set ({ini_status}) — sync it first"
    if not _has_audio_stream(video):
        return "skipped", 0, "already silent (e.g. album art)"
    try:
        if getattr(args, "no_cache", False):
            r = measure(song, video)
        else:
            r, _from_cache, _at = measure_cached(folder, song, video, force=getattr(args, "remeasure", False))
    except SystemExit as e:
        return "failed", 0, f"could not measure: {e}"
    if not quiet:
        print_result(r, verbose=False)
        if r["confidence"] < (MIN_CONFIDENCE_VOCALS if r["vocals_mode"] else MIN_CONFIDENCE):
            print(f"\nWarning: low confidence (score {r['confidence']:.1f}). Stripping now means "
                  "this folder can never be re-measured to check a shaky offset.")
        if r["speed_mismatch"]:
            print(f"\nWarning: speed mismatch (drift {r['drift_ms']:.0f} ms). The ini already "
                  "holds the middle offset, so stripping does not change sync — but a "
                  "retime later would need the original audio back (re-download).")
    orig_size = video.stat().st_size
    tmp = folder / "video.stripped.tmp.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(video),
           "-map", "0:V:0", "-c:v", "copy", "-an", str(tmp)]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL)
    if proc.returncode != 0 or not tmp.is_file():
        try:
            tmp.unlink()
        except OSError:
            pass
        return "failed", 0, "ffmpeg failed to strip the audio"
    new_size = tmp.stat().st_size
    saved = orig_size - new_size
    if getattr(args, "dry_run", False):
        tmp.unlink()
        if not quiet:
            print(f"\nDry run: stripping would save {saved / 1024 / 1024:.1f} MB "
                  f"({orig_size / 1024 / 1024:.1f} MB -> {new_size / 1024 / 1024:.1f} MB). Nothing was changed.")
        return "would_save", saved, ""
    if getattr(args, "keep_original", False):
        backup = _next_backup_name(folder, "orig")
        shutil.move(str(video), str(backup))
        tmp.replace(video)
        if not quiet:
            print(f"\nOriginal kept as {backup.name} (delete it with cleanup to actually save the space).")
    else:
        tmp.replace(video)
    marker = folder / AUDIO_STRIPPED_MARKER
    try:
        marker.write_text(
            f"Audio stripped on {datetime.now(timezone.utc).isoformat(timespec='seconds')} UTC.\n"
            f"Original video size: {orig_size} bytes; stripped size: {new_size} bytes; saved: {saved} bytes.\n"
            "The video is visual only in YARG. To restore the audio, re-download the video "
            "(the URL is in video_source.txt) and re-measure.\n")
    except OSError as e:
        print(f"Warning: could not write {AUDIO_STRIPPED_MARKER} ({e}); audit will report measure_failed instead of audio_stripped.")
    if not quiet:
        print(f"\nStripped the audio: {video.name} is now {new_size / 1024 / 1024:.1f} MB "
              f"(was {orig_size / 1024 / 1024:.1f} MB, saved {saved / 1024 / 1024:.1f} MB).")
        print("This folder can no longer be re-measured without re-downloading the video.")
    return "stripped", saved, ""


def cmd_strip_audio(args):
    """Remove the video's own audio track once a folder is synced.
    YARG plays only the song's audio — the video is visual only —
    so the track is dead weight (roughly 3-5 MB for a 3-4 min song
    at typical YouTube audio bitrates). The picture is stream-copied,
    so there is no quality loss and no re-encode.
    This is a final step: measure() needs the video's audio, and
    stripping changes the video's hash, so a stripped folder can
    never be re-measured without re-downloading (the URL is in
    video_source.txt). No backup is kept by default — keeping one
    would mean the space is only saved after a later cleanup — so
    --keep-original is the cautious path. A marker file
    (audio_stripped.txt) is left so audit reports 'audio_stripped'
    instead of measure_failed.
    On a library root (a folder that is not itself a song folder)
    this is a bulk run: it first dry-runs every folder and prints
    the total saving, then asks before stripping anything (terminal
    only). In the GUI, or anywhere without a terminal, pass
    --confirm to strip after the dry-run total, or --dry-run to
    see the total and change nothing."""
    root = Path(args.folder)
    if is_song_folder(root):
        folder, song, video = resolve_folder_song_video(args)
        if not video.is_file():
            die(f"Video not found: {video}")
        ini_status, _ini_val = read_ini_status(folder / "song.ini")
        if ini_status in ("missing", "blank", "no_line"):
            print(f"Refusing to strip audio: song.ini video_start_time is {ini_status}. "
                  "Strip only once a folder is synced — otherwise the video can never be measured.")
            return
        status, _saved, note = _strip_one(folder, args)
        if status == "failed":
            die(note)
        return
    folders = list(iter_song_folders(root))
    if not folders:
        print(f"No song folders under {root}.")
        return
    # First pass is always a dry run, whatever args were given: the
    # totals are printed and nothing is stripped until the user
    # confirms (terminal prompt, or --confirm in the GUI / scripts).
    dry_args = copy.copy(args)
    dry_args.dry_run = True
    print(f"Bulk strip-audio: {len(folders)} song folder(s) under {root}. Dry-running first:")
    results = {}
    total_would_save = 0
    for folder in folders:
        status, saved, note = _strip_one(folder, dry_args, quiet=True)
        results[folder] = (status, saved, note)
        if status == "would_save":
            total_would_save += saved
    stripped = sum(1 for st, _s, _n in results.values() if st == "would_save")
    skipped = [(f, n) for f, (st, _s, n) in results.items() if st == "skipped"]
    failed = [(f, n) for f, (st, _s, n) in results.items() if st == "failed"]
    for folder, (status, saved, note) in results.items():
        name = folder.name
        if status == "would_save":
            print(f"  {name}: would save {saved / 1024 / 1024:.1f} MB")
        elif status == "skipped":
            print(f"  {name}: skip — {note}")
        else:
            print(f"  {name}: FAILED — {note}")
    print(f"\n{stripped} folder(s) would be stripped, saving {total_would_save / 1024 / 1024:.1f} MB total; "
          f"{len(skipped)} skipped, {len(failed)} failed.")
    if getattr(args, "dry_run", False):
        print("Dry run: nothing was changed.")
        return
    if not stripped:
        print("Nothing to strip.")
        return
    if getattr(args, "confirm", False):
        go = True
    elif sys.stdin.isatty():
        ans = input(f"\nStrip the audio in {stripped} folder(s) and save {total_would_save / 1024 / 1024:.1f} MB? [y/N] ").strip().lower()
        go = ans in ("y", "yes")
    else:
        print("Not a terminal: re-run with --confirm to strip, or --dry-run to see the total only.")
        return
    if not go:
        print("Nothing stripped.")
        return
    total_saved = 0
    done = 0
    for folder in folders:
        if results[folder][0] != "would_save":
            continue
        status, saved, note = _strip_one(folder, args, quiet=True)
        if status == "stripped":
            done += 1
            total_saved += saved
            print(f"  {folder.name}: stripped, saved {saved / 1024 / 1024:.1f} MB")
        else:
            print(f"  {folder.name}: FAILED — {note}")
    print(f"\nStripped {done} folder(s), saved {total_saved / 1024 / 1024:.1f} MB total.")


def cmd_search(args):
    folder = Path(args.folder)
    ini = folder / "song.ini"
    artist, title = read_ini_meta(ini)
    query = args.query or (f"{artist} {title}".strip() if (artist or title) else None)
    if not query:
        die("Could not find artist/title in song.ini. Pass --query 'Artist Song'.")
    song_len = None
    try:
        audio, _v, _n = find_audio(folder)
        song_len = len(decode(audio)) / SR
    except SystemExit:
        pass
    # Direct URL download: no search at all, not even a cached one.
    if getattr(args, "download_url", None):
        url = clean_video_url({"webpage_url": args.download_url}) or args.download_url
        chosen = {"title": "", "channel": "", "tier_name": "direct",
                  "duration_diff_pct": None, "relevance": None}
        download_candidate(folder, chosen, url, force=args.force, label="direct")
        return
    ranked = None
    searched_at = None
    if args.download is not None and not getattr(args, "fresh", False):
        ranked, searched_at = load_search_cache(folder, query)
        if ranked is not None:
            print(f"Using cached search results from {searched_at} for: {query}")
            print("(No new search was run, so these are exactly the results you saw before. "
                  "Use --fresh to search again.)")
    if ranked is None:
        print(f"Searching YouTube for: {query}")
        if song_len:
            print(f"Song length: {song_len:.1f} s (used for duration ranking)")
        entries = yt_dlp_search_entries(query, args.limit)
        ranked = rank_candidates(entries, artist, song_len, title)
        if getattr(args, "tie_heights", False):
            ranked = fill_tie_heights(ranked, artist, song_len, title)
        save_search_cache(folder, query, artist, title, song_len, ranked)
    if not ranked:
        print("No suitable candidates found. Nothing downloaded.")
        return
    print()
    for i, e in enumerate(ranked):
        dur = f"{e.get('duration') or '?'}s"
        diff = f" ({e['duration_diff_pct']:.0f}% diff)" if e['duration_diff_pct'] is not None else ""
        print(f"[{i}] tier {e['tier']} ({e['tier_name']}) score {e.get('relevance', '?')}: {e.get('title')} -- {e.get('channel')} -- {dur}{diff} -- {e.get('clean_url') or e.get('webpage_url')}")
        print(f"     relevance: {e.get('relevance_breakdown', '')}")
    if getattr(args, "report", None):
        try:
            Path(args.report).write_text(json.dumps(
                {"query": query, "searched_at": searched_at,
                 "ranked": [_strip_search_entry(e) for e in ranked]}, indent=2))
            print(f"\nSearch report written to {args.report}")
        except OSError as e:
            print(f"\nCould not write search report: {e}")
    if args.download is not None:
        idx = args.download
        if idx < 0 or idx >= len(ranked):
            die(f"--download index out of range (0-{len(ranked)-1}).")
        chosen = ranked[idx]
        url = chosen.get("clean_url") or clean_video_url(chosen)
        download_candidate(folder, chosen, url, force=args.force, label=f"[{idx}]")
        return
    # Same-run prompt, terminal only: one run can list AND download,
    # with no second command. GUI / piped runs (stdin not a tty, or
    # EOF) skip the prompt and rely on the cache instead.
    try:
        if sys.stdin.isatty():
            ans = input("\nDownload which index? (blank = none, q = quit): ").strip().lower()
            if ans in ("", "q", "quit", "exit"):
                print("Nothing downloaded.")
                return
            idx = int(ans)
            if not (0 <= idx < len(ranked)):
                raise ValueError
            chosen = ranked[idx]
            url = chosen.get("clean_url") or clean_video_url(chosen)
            download_candidate(folder, chosen, url, force=args.force, label=f"[{idx}]")
            return
    except (EOFError, KeyboardInterrupt, ValueError):
        print("Nothing downloaded.")
        return
    print("\nPick one with: search --download <index>  (uses the cached results from this search, no re-search)")
    print("Nothing downloaded yet.")


def download_candidate(folder, chosen, url, force=False, label=""):
    """Download one ranked search candidate as video.mp4, verify it
    has audio, write video_source.txt, and auto-measure it. Shared by
    `video-search --download` and `bulk-video-search`."""
    folder = Path(folder)
    out = folder / "video.mp4"
    if out.exists() and not force:
        die(f"{out} already exists. Use --force to overwrite it, or move it first.")
    if chosen.get("duration_diff_pct") is not None and chosen["duration_diff_pct"] > 50:
        print(f"\nWARNING: this candidate is {chosen['duration_diff_pct']:.0f}% different in "
              "length from the song — it may be an album / extended cut, not the "
              "single song. Downloading only this one video (not a playlist); "
              "press Ctrl+C now if that is not what you want.")
    print(f"\nDownloading {label} {chosen.get('title')} -> {out} (single video only)")
    # 1.24.3: download to a fresh temporary file, then swap it in. With
    # -o video.mp4 and an existing video.mp4, yt-dlp printed "has
    # already been downloaded" and kept the OLD file even with --force,
    # while video_source.txt was rewritten to the new URL (KennyHoopla:
    # the wrong video stayed, labelled as the right one). The replaced
    # video is kept as a backup (video.orig*.mp4).
    dl = folder / "video.download.mp4"
    for stale in folder.glob("video.download*"):
        try:
            stale.unlink()
        except OSError:
            pass
    # NOTE: bestvideo alone is video-only on YouTube (1080p is a separate
    # video-only stream), which is how downloads used to come out silent.
    # Always request bestaudio alongside it, so the merged mp4 has audio.
    # H.264 / H.265 chosen: prefer YouTube's H.264 (avc1) stream; the best .mp4 stream is often AV1.
    avc = "bestvideo[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]/" if VIDEO_CODEC != "av1" else ""
    cmd = ["yt-dlp", "--no-playlist", "--force-overwrites", "-f",
           avc + "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]",
           "--merge-output-format", "mp4", "-o", str(dl),
           # "--" ends yt-dlp's options, so a URL that starts with "-"
           # can never be read as an option (e.g. --exec).
           "--", url]
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL)
    if p.returncode != 0 or not dl.is_file():
        die("yt-dlp download failed.")
    # Verify the download actually has an audio stream. A silent video is
    # useless for sync, and the old bestvideo-only format proved it can
    # happen silently, so refuse to call this a success if there is none.
    has_audio = False
    if shutil.which("ffprobe"):
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(dl)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        has_audio = "audio" in (probe.stdout or "")
    if not has_audio:
        try:
            dl.unlink()
            print("Downloaded video had no audio stream, so it was deleted.")
        except OSError:
            pass
        die("Download failed: the downloaded video has no audio stream. "
            "It was deleted; the existing video.mp4 (if any) is untouched.")
    if out.exists():
        # The orig stack, so 'restore' brings the previous video back
        # and 'cleanup' removes it like any other video backup.
        backup = _swap_in(folder, out, dl, "orig")
        print(f"Replaced: previous video.mp4 -> {backup.name} (restore brings it back)")
    else:
        dl.rename(out)
    (folder / "video_source.txt").write_text(
        f"url: {url}\ntitle: {chosen.get('title')}\nchannel: {chosen.get('channel')}\ntier: {chosen['tier_name']}\nrelevance: {chosen.get('relevance')}\n")
    print("Saved video.mp4 and video_source.txt.")
    # Auto-measure the download right away, so a wrong-version video
    # is caught here instead of in YARG. This also populates the
    # measure cache for the next apply/audacity run.
    try:
        audio, _v, _n = find_audio(folder)
        r, _from_cache, _at = measure_cached(folder, audio, out)
        print(f"\nAuto-measure of the downloaded video:")
        print_result(r, verbose=False)
        if r["speed_mismatch"]:
            print("Note: speed mismatch — the middle offset above lines up the middle only; consider 'fix' before relying on it.")
        print(f"\nNext: apply (to write video_start_time = {r['offset_ms']:.2f})")
    except SystemExit as e:
        print(f"\nCould not auto-measure the download ({e}). Next: measure, then apply.")


def search_youtube(query, limit, artist, title, song_len):
    """Run a yt-dlp search and return the ranked list (may be empty).
    Partial failures (unavailable results) are tolerated, same as
    in cmd_search — see yt_dlp_search_entries."""
    entries = yt_dlp_search_entries(query, limit)
    return rank_candidates(entries, artist, song_len, title)


def print_ranked(ranked):
    for i, e in enumerate(ranked):
        dur = f"{e.get('duration') or '?'}s"
        diff = f" ({e['duration_diff_pct']:.0f}% diff)" if e['duration_diff_pct'] is not None else ""
        print(f"[{i}] tier {e['tier']} ({e['tier_name']}) score {e.get('relevance', '?')}: {e.get('title')} -- {e.get('channel')} -- {dur}{diff} -- {e.get('clean_url') or e.get('webpage_url')}")
        print(f"     relevance: {e.get('relevance_breakdown', '')}")


SORT_BUCKETS = ("Yes-video", "No-video", "Failed video")


def _sort_bucket_root(folder):
    """Parent folder to sort into. If the song folder already sits
    inside a bucket (a re-run), its bucket's parent is the root, so
    a second-try success moves it from No-video/ or Failed video/
    into Yes-video/ at the same level, never nested."""
    folder = Path(folder)
    parent = folder.parent
    if parent.name in SORT_BUCKETS:
        return parent.parent
    return parent


def sort_folder(folder, bucket):
    """Move a whole song folder into <bucket> under its bucket root.
    Returns (destination Path or None, note). Never overwrites: if a
    folder with the same name already exists there, the folder is
    left in place. A folder already in the right bucket is a no-op."""
    folder = Path(folder)
    root = _sort_bucket_root(folder)
    dest_dir = root / bucket
    if dest_dir == folder.parent:
        return folder, "already in " + bucket
    dest = dest_dir / folder.name
    if dest.exists():
        return None, f"target {dest} already exists; left in place"
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(folder), str(dest))
    return dest, ""


def _art_missing(root):
    """Song folders under root (via iter_song_folders) that have
    neither a video.mp4 nor a background image (background.jpg /
    .jpeg / .png). A folder with a background already has art, so
    the bulk art batch only touches folders with neither."""
    out = []
    for f in iter_song_folders(root):
        if (f / "video.mp4").is_file():
            continue
        if any((f / ("background" + ext)).is_file() for ext in (".jpg", ".jpeg", ".png")):
            continue
        out.append(f)
    return out


def _print_album_candidates(candidates, art_cache=None):
    """List album candidates in best-first order. When art_cache is
    given, a candidate whose finished background is already there is
    marked 'cached'."""
    for i, c in enumerate(candidates):
        rel = (c.get("releaseDate") or "")[:10]
        cache_note = " — cached" if art_cache and _art_cache_status(str(c.get("collectionId")), art_cache) else ""
        print(f"  [{i}] {c.get('artistName')} - {c.get('collectionName')} ({rel}, {c.get('trackCount', '?')} tracks) (id {c.get('collectionId')}){cache_note}")


def cmd_bulk_albumart(args):
    """Walk a library, and for each folder with neither a video nor
    a background image, resolve the album-art candidates and ask
    which edition to apply — one folder at a time, with approval
    per folder. Nothing is applied blindly: b = best (first), an
    index picks that edition, blank = skip this folder, q = stop
    the whole run. The pick becomes the still background.jpg."""
    root = Path(args.folder)
    missing = _art_missing(root)
    if not missing:
        print("No folders without a video or background image found.")
        return
    print(f"{len(missing)} folder(s) without a video or background image.")
    art_cache = Path(args.art_cache) if getattr(args, "art_cache", None) else DEFAULT_ART_CACHE
    applied_still = skipped = failed = 0
    for folder in missing:
        print(f"\n=== {folder} ===")
        artist, title = read_ini_meta(folder / "song.ini")
        album = read_ini_album(folder / "song.ini")
        if not album:
            print("  No album in song.ini; skipping.")
            skipped += 1
            continue
        print(f"  Album from song.ini: {album} (artist: {artist or '?'})")
        candidates = _album_candidates(artist, album, args.storefront, limit=args.limit)
        if not candidates:
            print("  No suitable candidates; skipping.")
            skipped += 1
            continue
        candidates = _album_sort_best_first(candidates, album)
        _print_album_candidates(candidates, art_cache)
        idx = None
        quit_run = False
        while True:
            try:
                ans = input("  Apply which? (b = best, <index> = that edition, blank = skip, q = quit): ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nStopping batch album art.")
                quit_run = True
                break
            if ans in ("q", "quit", "exit"):
                print("Stopping batch album art.")
                quit_run = True
                break
            if ans == "":
                skipped += 1
                break
            if ans in ("b", "best"):
                idx = 0
                break
            try:
                idx = int(ans)
                if not (0 <= idx < len(candidates)):
                    raise ValueError
            except ValueError:
                print("  Not a valid index; skipping this folder.")
                skipped += 1
                break
        if quit_run:
            break
        if idx is None:
            continue
        chosen = candidates[idx]
        album_id = str(chosen["collectionId"])
        print(f"  Applying: {chosen.get('artistName')} - {chosen.get('collectionName')} (id {album_id})")
        try:
            result = _albumart_still(folder, artist, title, album, album_id, chosen.get("artworkUrl100"),
                                     art_cache=art_cache, force=args.force)
        except SystemExit:
            # _albumart_still refuses (die) on an existing
            # video/background or a failed conversion; count it as
            # failed, not a crash, and move on.
            failed += 1
            continue
        if result == "still":
            applied_still += 1
        else:
            failed += 1
    print(f"\nDone: {applied_still} still background(s), {skipped} skipped, {failed} failed.")


def cmd_search_missing(args):
    """Walk a library, and for each folder with no video.mp4, search
    YouTube and ask which candidate to download — one folder at a
    time, with approval per folder. Nothing is downloaded blindly:
    blank = skip this folder, q = stop the whole run."""
    root = Path(args.folder)
    missing = [f for f in iter_song_folders(root) if not (f / "video.mp4").is_file()]
    if not missing:
        print("No folders without video.mp4 found.")
        return
    print(f"{len(missing)} folder(s) without a video.")
    if getattr(args, "sort", False):
        print("  Sorting on: processed folders move into Yes-video / No-video / Failed video under their parent, as you go.")
    downloaded = skipped = failed = 0

    def _decide(folder, bucket):
        """Count one decided folder and, with --sort, move it."""
        nonlocal downloaded, skipped, failed
        if bucket == "Yes-video":
            downloaded += 1
        elif bucket == "Failed video":
            failed += 1
        else:
            skipped += 1
        if getattr(args, "sort", False):
            dest, note = sort_folder(folder, bucket)
            if dest is not None and note:
                print(f"  Already in {bucket}; left in place.")
            elif dest is not None:
                print(f"  Sorted to: {dest}")
            else:
                print(f"  Not sorted: {note}")

    for folder in missing:
        print(f"\n=== {folder} ===")
        artist, title = read_ini_meta(folder / "song.ini")
        query = f"{artist} {title}".strip() if (artist or title) else None
        if not query:
            print("  No artist/title in song.ini; skipping (pass a query with single-folder search).")
            _decide(folder, "No-video")
            continue
        song_len = None
        try:
            audio, _v, _n = find_audio(folder)
            song_len = len(decode(audio)) / SR
        except SystemExit:
            pass
        print(f"  Searching YouTube for: {query}")
        ranked = search_youtube(query, args.limit, artist, title, song_len)
        if not ranked:
            print("  No suitable candidates; skipping.")
            _decide(folder, "No-video")
            continue
        print_ranked(ranked)
        try:
            ans = input("  Download which index? (blank = skip, q = quit): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nStopping batch search.")
            break
        if ans in ("q", "quit", "exit"):
            print("Stopping batch search.")
            break
        if ans == "":
            _decide(folder, "No-video")
            continue
        try:
            idx = int(ans)
            if not (0 <= idx < len(ranked)):
                raise ValueError
        except ValueError:
            print("  Not a valid index; skipping this folder.")
            _decide(folder, "No-video")
            continue
        chosen = ranked[idx]
        url = chosen.get("clean_url") or clean_video_url(chosen)
        try:
            download_candidate(folder, chosen, url, force=args.force, label=f"[{idx}]")
            _decide(folder, "Yes-video")
        except SystemExit as e:
            print(f"  Download failed: {e}")
            _decide(folder, "Failed video")
    print(f"\nBatch search done: {downloaded} downloaded, {skipped} skipped, {failed} failed.")


# ---------------- album art (Apple Motion Art) ----------------

def read_ini_album(ini_path):
    """Best-effort album name from song.ini, or None."""
    p = Path(ini_path)
    if not p.is_file():
        return None
    for line in p.read_text(errors="replace").splitlines():
        m = re.match(r"^\s*album\s*=\s*(.+?)\s*$", line, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return None


def apple_album_id_from_url(url):
    """Extract the numeric album id from an Apple Music album URL, or None.
    Handles /album/<slug>/<id> and /album/<slug>/<id>?i=<track>."""
    if not url:
        return None
    m = re.search(r"/album/[^/]+/(\d+)", url)
    return m.group(1) if m else None


def parse_album_id_input(text):
    """Album id from whatever was typed in the album ID box or passed
    to --album-id (1.23.0): a bare number, an Apple Music album URL
    (/album/<slug>/<id>, with or without ?i=<track>), or a song URL
    (/song/<slug>/<id>, whose number is a TRACK id; the caller's
    track-id check turns it into the album). Returns the digits as a
    string, or None when nothing usable is in the text."""
    t = (text or "").strip()
    if not t:
        return None
    if t.isdigit():
        return t
    aid = apple_album_id_from_url(t)
    if aid:
        return aid
    m = re.search(r"/song/(?:[^/?#]+/)?(\d+)", t)
    if m:
        return m.group(1)
    return None


def _album_from_track_id(entered_id, storefront):
    """Catch a track id typed where an album id belongs (1.23.0).

    In an Apple Music link the album id is the path number and
    ?i=<n> is the TRACK id; entering the track id used to 404 on the
    animated route and quietly fall back to a still. iTunes Lookup
    answers a track id with the track's own record, whose collectionId
    is its album. Returns (album_id, album_record_or_None) when
    entered_id is a track, else (None, lookup_result). Network
    failures return (None, None) and leave the id as entered."""
    try:
        found = itunes_lookup_album(entered_id, storefront)
    except Exception:
        return None, None
    if found is None:
        return None, None
    coll = found.get("collectionId")
    if coll is not None and str(coll) != str(entered_id):
        return str(coll), found
    return None, found


ART_UA = "rhythmsync"


def pillarbox_to_16x9(src, dst, width=1920, height=1080):
    """Convert a (usually square) animated-art video to a 16:9 file
    with the art centred and black bars left/right — no stretching.
    Uses ffmpeg scale (preserving aspect) + pad, and drops any audio
    (animated art is silent; YARG needs a video, not its audio)."""
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src),
           "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black",
           "-an", *_venc(None),
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        die(f"ffmpeg pillarbox failed:\n{p.stderr}")


def _probe_frame_count(path):
    """Number of video frames in a local file, or None. Tries the
    fast nb_frames field first, then a full frame count."""
    for extra in ([], ["-count_frames"]):
        cmd = ["ffprobe", "-v", "error", "-select_streams", "V:0"] + extra + [
            "-show_entries", "stream=nb_frames,nb_read_frames", "-of", "csv=p=0", str(path)]
        try:
            probe = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        except OSError:
            return None
        for token in (probe.stdout or "").replace(",", " ").split():
            try:
                n = int(token)
            except ValueError:
                continue
            if n > 0:
                return n
    return None


def pillarbox_pingpong_to_16x9(src, dst):
    """Pillarbox to 1920x1080 AND ping-pong (forward + reversed) in a
    single re-encode, so the art loops without a jump cut: forward
    frames 0..N-1, then reversed frames N-2..1, so YARG looping from
    the last frame (1) back to the first (0) is a single smooth step,
    not a jump, and no frame is duplicated at either turnaround.
    Falls back to a full reverse (with one duplicated frame at each
    join) if the frame count cannot be determined. Silent, like the
    plain pillarbox; reverse buffers the whole short clip in memory,
    which is fine for a few seconds of art."""
    n = _probe_frame_count(src)
    if n is not None and n >= 3:
        vf = (f"scale=1920:1080:force_original_aspect_ratio=decrease,"
              f"pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,"
              f"split=2[f][r];"
              f"[r]reverse,trim=start_frame=1:end_frame={n - 1},setpts=PTS-STARTPTS[rev];"
              f"[f][rev]concat=n=2:v=1:a=0[v]")
        filt, mapping = vf, "[v]"
    else:
        if n is not None:
            print("  Note: art has fewer than 3 frames; ping-pong would be empty, using the plain clip.")
            pillarbox_to_16x9(src, dst)
            return
        print("  Note: could not determine the art frame count; ping-pong will duplicate one frame at each turnaround.")
        vf = (f"scale=1920:1080:force_original_aspect_ratio=decrease,"
              f"pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,"
              f"split=2[f][r];[r]reverse[rev];[f][rev]concat=n=2:v=1:a=0[v]")
        filt, mapping = vf, "[v]"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src),
           "-filter_complex", filt, "-map", mapping,
           "-an", *_venc(None),
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        die(f"ffmpeg pillarbox/ping-pong failed:\n{p.stderr}")


def _default_art_cache():
    """Default album-art cache folder: the YARG_ART_CACHE environment
    variable, else the one chosen in the settings, else none (art is
    built per folder). --art-cache still overrides this."""
    p = os.environ.get("YARG_ART_CACHE", "").strip() or cfg.get("art_cache")
    return Path(p) if p else None


DEFAULT_ART_CACHE = _default_art_cache()


def _art_cache_key(album_id, variant, pingpong, src_kind, src_value):
    """Cache filename stem for one finished art file. The album id
    is the key when known (API route); for manual routes the file
    content hash or the URL hash stands in. Returns None when no
    usable identity exists."""
    if album_id:
        base = f"{album_id}_{variant}"
    elif src_kind == "file":
        try:
            base = "file_" + _file_sha256(src_value)
        except OSError:
            return None
    elif src_kind == "url":
        base = "url_" + hashlib.sha256(str(src_value).encode("utf-8")).hexdigest()
    else:
        return None
    return base + ("_pingpong" if pingpong else "_plain")


def _art_cache_status(album_id, art_cache):
    """True when the finished still background of this album is
    already in the art cache (a hardlink, no download)."""
    return bool(album_id and art_cache) and (Path(art_cache) / f"{album_id}_still_plain.jpg").is_file()


def _albumart_finish(folder, artist, title, album, album_id, variant, src, src_desc, pingpong=True, art_cache=None, cache_key=None, bypass_cache=False):
    """Pillarbox src (a file path or a stream URL) to video.mp4 and
    write video_source.txt. src_desc is a short human description.
    Ping-pong is the default (see pillarbox_pingpong_to_16x9); with
    pingpong=False the plain pillarbox clip is used instead.
    With art_cache + cache_key, a cached finished file is hardlinked
    in instead of downloading/converting, and a fresh conversion is
    saved to the cache for later songs from the same album. A failed
    hardlink (cross-volume, non-NTFS filesystem, permissions) falls
    back to a fresh copy with a warning, never an error."""
    out = folder / "video.mp4"
    tmp = folder / ".albumart_tmp.mp4"
    cache_path = (Path(art_cache) / (cache_key + ".mp4")) if (art_cache and cache_key) else None
    cache_note = ""
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(f"  Warning: could not create art cache folder {cache_path.parent} ({e}); proceeding without the cache.")
            cache_path = None
    if cache_path is not None and cache_path.is_file() and not bypass_cache:
        # Never overwrite an existing video.mp4 in place (see below);
        # unlinking first is safe: other links keep the old data.
        if out.is_file():
            out.unlink()
        try:
            os.link(cache_path, out)
            (folder / "video_source.txt").write_text(
                f"source: animated artwork ({variant})\n{src_desc}\nalbum_id: {album_id}\nartist: {artist}\ntitle: {title}\nalbum: {album}\npingpong: {'yes' if pingpong else 'no'}\nart_cache: hardlinked from {cache_path}\n")
            print(f"Reused cached animated art (hardlink, no download): {cache_path}")
            print(f"Saved video.mp4 (hardlink, ping-pong {'on' if pingpong else 'off'}) and video_source.txt.")
            return
        except OSError as e:
            print(f"  Warning: could not hardlink cached art {cache_path} ({e}); downloading/converting a fresh copy instead.")
            cache_note = f"art_cache: link failed ({e}), used a fresh copy\n"
    try:
        # Never overwrite an existing video.mp4 in place: it may be a
        # hardlink shared with other song folders (see the art cache),
        # and an in-place write would corrupt every linked copy.
        # cmd_albumart only reaches here with --force when out exists,
        # so unlinking first is safe: the other links keep the old data.
        if out.is_file():
            out.unlink()
        if Path(src).is_file():
            tmp_src = Path(src)
        else:
            # ffmpeg reads HLS (m3u8) directly; an mp4 URL copies too.
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c", "copy", str(tmp)]
            p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if p.returncode != 0 or not tmp.is_file():
                die(f"ffmpeg could not download the animated artwork stream:\n{p.stderr}")
            tmp_src = tmp
        if pingpong:
            print("Converting to 1920x1080 pillarbox with ping-pong loop (art centred, black bars, no stretch, no audio)...")
            pillarbox_pingpong_to_16x9(tmp_src, out)
        else:
            print("Converting to 1920x1080 pillarbox (art centred, black bars, no stretch, no audio)...")
            pillarbox_to_16x9(tmp_src, out)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    cache_line = cache_note
    if cache_path is not None and bypass_cache and cache_path.is_file():
        # Forced re-download: drop only the cache's own link (other
        # songs keep the old data via their links), so the fresh
        # conversion below can take the cache name.
        try:
            cache_path.unlink()
        except OSError:
            pass
    if cache_path is not None and not cache_path.is_file():
        # Link, don't copy: the song's video and the cache entry then
        # share one inode, so the first song costs no extra copy either.
        # Only fall back to a copy when linking is impossible
        # (e.g. the cache is on another volume).
        try:
            os.link(out, cache_path)
            cache_line = f"art_cache: saved to {cache_path}\n"
            print(f"Linked this video into the art cache for later songs: {cache_path}")
        except OSError:
            try:
                shutil.copyfile(out, cache_path)
                cache_line = f"art_cache: saved to {cache_path} (copy; linking failed, cache may be on another volume)\n"
                print(f"Saved a copy to the art cache for later songs: {cache_path}")
            except OSError as e:
                cache_line = f"art_cache: could not save ({e})\n"
                print(f"  Warning: could not save to the art cache ({e}); this song's video is unaffected.")
    (folder / "video_source.txt").write_text(
        f"source: animated artwork ({variant})\n{src_desc}\nalbum_id: {album_id}\nartist: {artist}\ntitle: {title}\nalbum: {album}\npingpong: {'yes' if pingpong else 'no'}\n{cache_line}")
    print(f"Saved video.mp4 (pillarbox 1920x1080, silent, {variant} animated art, ping-pong {'on' if pingpong else 'off'}) and video_source.txt.")


def itunes_search_albums(artist, album, storefront="us", limit=10):
    """Public iTunes Search API: albums matching artist + album.
    Returns the raw result dicts (collectionId, collectionName,
    artistName, releaseDate, trackCount). No key, no token."""
    import urllib.parse
    import urllib.request
    term = f"{artist} {album}".strip() if artist else album
    country = storefront.upper() if storefront and len(storefront) == 2 else "US"
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": term, "entity": "album", "limit": limit, "country": country})
    req = urllib.request.Request(url, headers={"User-Agent": ART_UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return data.get("results") or []


def itunes_search_artists(artist, storefront="us", limit=10):
    """Public iTunes Search API: artists with this exact-ish name.
    Returns the raw result dicts (artistName, artistId)."""
    import urllib.parse
    import urllib.request
    country = storefront.upper() if storefront and len(storefront) == 2 else "US"
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": artist, "entity": "musicArtist", "limit": limit, "country": country})
    req = urllib.request.Request(url, headers={"User-Agent": ART_UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return data.get("results") or []


def itunes_lookup_artist_albums(artist_id, storefront="us", limit=200):
    """Public iTunes Lookup API: every album for one artist id.
    Returns the raw album result dicts."""
    import urllib.parse
    import urllib.request
    country = storefront.upper() if storefront and len(storefront) == 2 else "US"
    url = "https://itunes.apple.com/lookup?" + urllib.parse.urlencode(
        {"id": artist_id, "entity": "album", "limit": limit, "country": country})
    req = urllib.request.Request(url, headers={"User-Agent": ART_UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return [r for r in (data.get("results") or []) if r.get("collectionId")]


def itunes_lookup_album(album_id, storefront="us"):
    """Public iTunes Lookup API: one album by collection id.
    Returns the album result dict, or None. Used to get the static
    cover (artworkUrl100) for an album given by --album-id or an
    Apple Music URL, which never went through iTunes Search."""
    import urllib.parse
    import urllib.request
    country = storefront.upper() if storefront and len(storefront) == 2 else "US"
    url = "https://itunes.apple.com/lookup?" + urllib.parse.urlencode(
        {"id": str(album_id), "country": country})
    req = urllib.request.Request(url, headers={"User-Agent": ART_UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    for r in (data.get("results") or []):
        if r.get("collectionId") is not None and str(r.get("collectionId")) == str(album_id):
            return r
    for r in (data.get("results") or []):
        if r.get("collectionId") is not None:
            return r
    return None


def _artwork_url_1200(artwork_url100):
    """Upscale an iTunes artworkUrl100 to 1200x1200 (the largest
    size the static cover is fetched at for the still wallpaper).
    Returns None when there is no usable URL."""
    if not artwork_url100:
        return None
    if "100x100bb.jpg" in artwork_url100:
        return artwork_url100.replace("100x100bb.jpg", "1200x1200bb.jpg")
    return artwork_url100


def _album_candidates(artist, album, storefront, limit=8):
    """Candidate albums for song.ini artist/album via iTunes Search
    plus artist-lookup expansion. Returns up to `limit` raw iTunes
    album dicts (collectionId, collectionName, artistName,
    releaseDate, trackCount, artworkUrl100), exact-name matches
    first, editions after, original order preserved within each
    group. Returns [] (with a message printed) when iTunes fails
    or nothing matches. Shared by the single albumart command, the
    bulk album art command, and the albumart-resolve report, so the
    pool is the same everywhere."""
    try:
        results = itunes_search_albums(artist, album, storefront)
    except Exception as e:
        print(f"iTunes album search failed: {e}")
        print("Re-run with: albumart --apple-music-url \"https://music.apple.com/.../album/.../<id>\"")
        return []

    def _norm(x):
        return (x or "").strip().lower()
    exact = [r for r in results
             if _norm(r.get("collectionName")) == _norm(album)
             and (not artist or _norm(r.get("artistName")) == _norm(artist))]
    # No exact match: prefer albums by the same artist over unrelated
    # albums that merely share a word in the title.
    artist_matches = [r for r in results
                      if artist and _norm(r.get("artistName")) == _norm(artist)]
    pool = exact if exact else (artist_matches if artist_matches else results)
    # Artist-lookup expansion: term search ranks by popularity and
    # can hide the very album wanted (Nov 2026: 'Oasis Definitely
    # Maybe' returned only the Deluxe Edition Remastered, not the
    # standard edition that actually has animated art). So, unless
    # the search already gave a single exact match, also walk the
    # artist's full discography and collect every edition whose
    # name equals the ini album or starts with it plus ' ('.
    # Same-name artists exist (several 'Oasis' artist ids), so each
    # exact-name artist candidate is looked up (at most 5), and
    # only albums matching the name rule are kept.
    if len(pool) != 1 or not exact:
        try:
            expanded = []
            if artist:
                seen_artist_ids = []
                for ar in itunes_search_artists(artist, storefront, limit=10):
                    if _norm(ar.get("artistName")) != _norm(artist):
                        continue
                    artist_id = ar.get("artistId")
                    if artist_id is None or artist_id in seen_artist_ids:
                        continue
                    seen_artist_ids.append(artist_id)
                    if len(seen_artist_ids) > 5:
                        break
                    try:
                        albums = itunes_lookup_artist_albums(artist_id, storefront)
                    except Exception:
                        continue
                    for alb in albums:
                        name = _norm(alb.get("collectionName"))
                        if name == _norm(album) or name.startswith(_norm(album) + " ("):
                            expanded.append(alb)
            if expanded:
                merged = {}
                for r in pool + expanded:
                    merged.setdefault(str(r.get("collectionId")), r)
                pool = list(merged.values())
                # Exact-name matches first, editions after, original
                # order preserved within each group (sort is stable).
                pool.sort(key=lambda r: 0 if _norm(r.get("collectionName")) == _norm(album) else 1)
        except Exception as e:
            print(f"  Note: artist-lookup expansion failed ({e}); using the search results only.")
    if not pool:
        print(f"No Apple Music albums found for '{artist} - {album}' via iTunes Search or artist lookup.")
        print("Re-run with: albumart --apple-music-url \"https://music.apple.com/.../album/.../<id>\"")
        return []
    if len(pool) > limit:
        print(f"Note: showing the first {limit} of {len(pool)} matches.")
    return pool[:limit]


def _album_sort_best_first(candidates, album):
    """Order candidates so index 0 is the best pick: exact-name
    albums first, then other editions. Original order is preserved
    within each group (sort is stable)."""
    def _norm(x):
        return (x or "").strip().lower()
    return sorted(candidates, key=lambda c: 0 if _norm(c.get("collectionName")) == _norm(album) else 1)


def _resolve_album_id_via_itunes(artist, album, storefront):
    """Resolve an album id from song.ini artist/album via iTunes
    Search. Returns (album_id, artwork_url100), or (None, None)
    (with a message printed) when there is no match or the user
    cancels. A single exact match is used directly; several
    matches are listed and the user picks one in the terminal. Without a terminal (e.g. the
    GUI, whose jobs have no stdin), the list is printed
    and the user is asked to re-run with the chosen album's URL
    (or --album-id)."""
    pool = _album_candidates(artist, album, storefront)
    if not pool:
        return None, None

    def _norm(x):
        return (x or "").strip().lower()
    exact = [r for r in pool
             if _norm(r.get("collectionName")) == _norm(album)
             and (not artist or _norm(r.get("artistName")) == _norm(artist))]
    if len(pool) == 1 and exact:
        # Fast path: one exact match needs no further expansion.
        c = pool[0]
        print(f"Resolved album via iTunes Search: {c.get('artistName')} - {c.get('collectionName')} (id {c.get('collectionId')})")
        return str(c["collectionId"]), c.get("artworkUrl100")
    print(f"Multiple Apple Music albums match '{artist} - {album}':")
    for i, c in enumerate(pool):
        rel = (c.get("releaseDate") or "")[:10]
        print(f"  [{i}] {c.get('artistName')} - {c.get('collectionName')} ({rel}, {c.get('trackCount', '?')} tracks) (id {c.get('collectionId')})")
    if not sys.stdin.isatty():
        print("Pick one by re-running with --album-id <id> or --apple-music-url \"https://music.apple.com/.../album/.../<id>\" for the chosen album.")
        return None, None
    try:
        ans = input("  Pick an album index (blank = cancel): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("Cancelled.")
        return None, None
    if ans == "":
        print("Cancelled.")
        return None, None
    try:
        c = pool[int(ans)]
    except (ValueError, IndexError):
        print("Not a valid index; cancelled.")
        return None, None
    return str(c["collectionId"]), c.get("artworkUrl100")


def _albumart_still(folder, artist, title, album, album_id, artwork_url, art_cache=None, force=False):
    """Build the still widescreen background from a static album
    cover and save it as background.jpg. The cover is scaled to
    fill 1920x1080 and heavily blurred as the background, with the
    sharp square cover centred on top at 1080x1080 (the 'album art
    wallpaper' effect). Returns 'still'. Refuses (die) when a
    background image already exists and --force was not given, and
    when the cover cannot be downloaded. The finished still is
    cached in the art cache (keyed by album id) and hardlinked back
    on later runs, like the animated video cache."""
    out = folder / "background.jpg"
    if not force:
        for ext in (".jpg", ".jpeg", ".png"):
            existing = folder / ("background" + ext)
            if existing.is_file():
                die(f"{existing} already exists. Use --force to overwrite it, or move it first.")
    if not artwork_url:
        die("No static cover URL is known for this album, so the still background cannot be built.")
    cover_url = _artwork_url_1200(artwork_url)
    cache_key = _art_cache_key(album_id, "still", False, None, None) if album_id else None
    cache_path = (Path(art_cache) / (cache_key + ".jpg")) if (art_cache and cache_key) else None
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(f"  Warning: could not create art cache folder {cache_path.parent} ({e}); proceeding without the cache.")
            cache_path = None
    if cache_path is not None and cache_path.is_file() and not force:
        # Never overwrite an existing background.jpg in place: it
        # may be a hardlink shared with other song folders.
        if out.is_file():
            out.unlink()
        try:
            os.link(cache_path, out)
            (folder / "background_source.txt").write_text(
                f"source: apple music album art (still)\nartwork_url: {cover_url}\nalbum_id: {album_id}\nartist: {artist}\ntitle: {title}\nalbum: {album}\nart_cache: hardlinked from {cache_path}\n")
            print(f"Reused cached still background (hardlink, no download): {cache_path}")
            print("Saved background.jpg (hardlink) and background_source.txt.")
            return "still"
        except OSError as e:
            print(f"  Warning: could not hardlink cached still {cache_path} ({e}); building a fresh copy instead.")
    # Download the static cover to a temp file, then build the
    # wallpaper with ffmpeg: blurred cover filling the frame,
    # sharp cover centred on top.
    import urllib.request
    fd, cover_path = tempfile.mkstemp(suffix=".jpg", prefix="yarg_cover_")
    os.close(fd)
    try:
        req = urllib.request.Request(cover_url, headers={"User-Agent": ART_UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
        except Exception as e:
            die(f"Could not download the static cover ({cover_url}): {e}")
        with open(cover_path, "wb") as f:
            f.write(data)
        if out.is_file():
            out.unlink()
        filt = ("[0:v]split[a][b];"
                "[a]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,gblur=sigma=40[bg];"
                "[b]scale=1080:1080:force_original_aspect_ratio=decrease[fg];"
                "[bg][fg]overlay=(W-w)/2:(H-h)/2")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", cover_path,
               "-filter_complex", filt, "-frames:v", "1", "-q:v", "2", str(out)]
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0 or not out.is_file():
            die(f"ffmpeg still-background build failed:\n{p.stderr}")
    finally:
        try:
            os.unlink(cover_path)
        except OSError:
            pass
    if cache_path is not None and not cache_path.is_file():
        try:
            os.link(out, cache_path)
            print(f"Linked this background into the art cache for later songs: {cache_path}")
        except OSError:
            try:
                shutil.copyfile(out, cache_path)
                print(f"Saved a copy to the art cache for later songs: {cache_path}")
            except OSError as e:
                print(f"  Warning: could not save to the art cache ({e}); this song's background is unaffected.")
    (folder / "background_source.txt").write_text(
        f"source: apple music album art (still)\nartwork_url: {cover_url}\nalbum_id: {album_id}\nartist: {artist}\ntitle: {title}\nalbum: {album}\n")
    print("Saved background.jpg (1920x1080 still, blurred cover + centred sharp cover) and background_source.txt.")
    return "still"


def _print_albumart_loop_note():
    print("No video_start_time was set: a short looping background does not need a sync")
    print("offset, and leaving start/end times unset is what lets YARG loop it")
    print("(it loops videos shorter than 85% of the song when no explicit times are given).")
    print("Next: play the song in YARG and check that the art loops without stretching.")
    print("Note: if YARG does not loop it, that loop rule needs re-checking in-game —")
    print("the art file itself is a normal short looping video, so it can also be")
    print("extended to song length with ffmpeg -stream_loop if YARG ever needs it.")


def cmd_albumart(args):
    folder = Path(args.folder)
    ini = folder / "song.ini"
    artist, title = read_ini_meta(ini)
    album = read_ini_album(ini)
    out = folder / "video.mp4"
    if out.exists() and not args.force:
        die(f"{out} already exists. Use --force to overwrite it, or move it first.")
    pingpong = not getattr(args, "no_pingpong", False)
    art_cache = Path(args.art_cache) if getattr(args, "art_cache", None) else DEFAULT_ART_CACHE
    # An animated-art file or link of the user's own comes first.
    if getattr(args, "art_file", None):
        src = Path(args.art_file)
        if not src.is_file():
            die(f"Animated art file not found: {src}")
        print(f"Using animated art file: {src}")
        _albumart_finish(folder, artist, title, album, None, "file", src, f"art_file: {src}",
                         pingpong=pingpong, art_cache=art_cache,
                         cache_key=_art_cache_key(None, "file", pingpong, "file", src), bypass_cache=args.force)
        return
    if getattr(args, "art_url", None):
        print(f"Downloading animated artwork from: {args.art_url}")
        _albumart_finish(folder, artist, title, album, None, "url", args.art_url, f"art_url: {args.art_url}",
                         pingpong=pingpong, art_cache=art_cache,
                         cache_key=_art_cache_key(None, "url", pingpong, "url", args.art_url), bypass_cache=args.force)
        return
    # Album id, in precedence order: --album-id (a bare number),
    # --apple-music-url (the id is the number at the end of the
    # link), then auto-resolution via iTunes Search.
    album_id = getattr(args, "album_id", None)
    artwork_url = None
    looked_up = None
    if album_id or getattr(args, "apple_music_url", None):
        raw = album_id if album_id else args.apple_music_url
        album_id = parse_album_id_input(str(raw))
        if not album_id:
            die(f"Could not find an Apple Music album id in: {raw}\n"
                "Paste the album number, or a link like https://music.apple.com/us/album/<name>/<id>")
        print(f"Apple Music album id: {album_id}")
        # Track-id trap (1.23.0): ?i=<n> in a link, or a song link, is
        # a track id. Switch to its album instead of 404ing.
        album_from_track, looked_up = _album_from_track_id(album_id, args.storefront)
        if album_from_track:
            print(f"  {album_id} is a TRACK id ({looked_up.get('trackName') or 'a track'}), not an album id.")
            print(f"  Using its album instead: {looked_up.get('collectionName') or '?'} (album id {album_from_track}).")
            album_id = album_from_track
            artwork_url = looked_up.get("artworkUrl100")
        elif looked_up is not None:
            artwork_url = looked_up.get("artworkUrl100")
    if not album_id:
        if album:
            print(f"Album from song.ini: {album} (artist: {artist or '?'})")
            print("No Apple Music album link given — resolving the album id via iTunes Search...")
            album_id, artwork_url = _resolve_album_id_via_itunes(artist, album, args.storefront)
            if not album_id:
                print("Nothing was downloaded and the folder was left unchanged.")
                return
        else:
            print("No album in song.ini and no --apple-music-url or --album-id given.")
            print("Run: albumart --album-id <id> or --apple-music-url \"https://music.apple.com/.../album/.../<id>\"")
            return
    if artwork_url is None:
        # Album given by id or URL, not by search: look its cover up.
        try:
            found = itunes_lookup_album(album_id, args.storefront)
            if found is not None:
                artwork_url = found.get("artworkUrl100")
        except Exception as e:
            print(f"  Note: could not look up the static cover for album {album_id} ({e}).")
    _albumart_still(folder, artist, title, album, album_id, artwork_url, art_cache=art_cache, force=args.force)


def main():
    # Windows consoles default to cp1252, which cannot encode emoji
    # in video titles/channels (e.g. 🎸) and used to crash search
    # with UnicodeEncodeError mid-listing, before any download.
    # UTF-8 with replacement never crashes a print; a console that
    # cannot display a character shows a replacement instead.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        from app_name import APP_NAME       # the visible name
    except ImportError:
        APP_NAME = "RhythmSync"
    ap = argparse.ArgumentParser(prog="yarg_sync", description=f"{APP_NAME}, tool {__version__}\n" + __doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"{APP_NAME} (yarg_sync) " + __version__)
    ap.add_argument("--folder", default=".", help="song folder, or library root for audit (default: current folder)")
    ap.add_argument("--codec", choices=("av1", "h265", "h264"), default=None,
                    help="codec for re-encoded song videos (repair, fix, retime, cut/pad, art); default: the "
                         "video type in the settings (or YARG_SYNC_VIDEO_CODEC); previews are always H.264")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("measure", help="print the offset for one song folder")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.set_defaults(fn=cmd_measure)
    p = sub.add_parser("apply", help="measure and write video_start_time in song.ini")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--force", action="store_true", help="overwrite an already-set delay (blank delays never need this)")
    p.add_argument("--overwrite", action="store_true", help="overwrite an already-set delay, without bypassing the low-confidence or speed-mismatch refusals (used by the GUI audit row Apply)")
    p.add_argument("--add-line", action="store_true", help="legacy, no longer needed: apply now adds a missing video_start_time line by default")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.set_defaults(fn=cmd_apply)
    p = sub.add_parser("audit", help="walk a library and flag folders that need work")
    p.add_argument("--report", help="write a CSV report to this path")
    p.add_argument("--write-ini", action="store_true", help="write blank delays only, for clean high-confidence folders")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--use-cache", action="store_true", help="reuse cached measurements instead of re-measuring (fast pass; audit still re-measures by default)")
    p.add_argument("--diff", help="path to a previous audit CSV report; print only folders whose status/measured value changed since then")
    p.add_argument("--verify", action="store_true", help="also check the song.ini delay independently across the whole song (note onsets of all stems, 15 s windows every 5 s) and add verify columns: windows landing within 60 ms, typical miss, drift, verdict")
    p.add_argument("--chords", action="store_true", help="also run the chord (harmony) alignment on every flagged folder and add a chords column: tells a different performance that can be repaired (steady line) from one that cannot (wanders)")
    p.set_defaults(fn=cmd_audit)
    p = sub.add_parser("fix", help="retime a speed-mismatched video")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--swap", action="store_true", help="legacy: same as the default — replace video.mp4 with the retimed file, keeping the original as video.originaltiming*.mp4")
    p.add_argument("--no-swap", action="store_true", help="preview only: write video.retimed*.mp4, leave video.mp4 and song.ini alone")
    p.add_argument("--write-ini", action="store_true", help="legacy: the new offset is now written to song.ini automatically on swap")
    p.add_argument("--force", action="store_true", help="retime even below the drift threshold, or with no mismatch")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.set_defaults(fn=cmd_fix)
    p = sub.add_parser("trim", help="cut extra intro/outro video, keeping at most 10 s before/after the song audio")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--swap", action="store_true", help="legacy: same as the default — replace video.mp4 with the trimmed file, keeping the original as video.orig*.mp4")
    p.add_argument("--no-swap", action="store_true", help="preview only: write video.trimmed.mp4, leave video.mp4 and song.ini alone")
    p.add_argument("--write-ini", action="store_true", help="legacy: the new offset is now written to song.ini automatically on swap")
    p.add_argument("--force", action="store_true", help="trim despite a suspected different version or low confidence")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.add_argument("--offset", type=float, default=None, metavar="MS",
                   help="trim around this video_start_time (ms) instead of the one in song.ini")
    p.add_argument("--use-measured", action="store_true",
                   help="old behaviour: trim around a fresh measurement and write the re-measured offset, ignoring song.ini")
    p.set_defaults(fn=cmd_trim)
    p = sub.add_parser("repair", help="fix a video however it needs it — warps smooth drift, cuts extra video, pads missing video — from one dense measurement")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--swap", action="store_true", help="legacy: same as the default — replace video.mp4 with the repaired file, keeping the original as video.orig*.mp4")
    p.add_argument("--no-swap", action="store_true", help="preview only: write video.repaired.mp4, leave video.mp4 and song.ini alone")
    p.add_argument("--write-ini", action="store_true", help="legacy: the new offset is now written to song.ini automatically on swap")
    p.add_argument("--pad-black", action="store_true", help="pad with black instead of holding the last frame")
    p.add_argument("--pad-cover", action="store_true", help="pad missing video with a fade to the album cover (now the default whenever a repair pads; kept for compatibility)")
    p.add_argument("--pad-image", help="explicit cover image file to fade to during pads")
    only = p.add_mutually_exclusive_group()
    only.add_argument("--warp-only", action="store_true", help="only retime sections by their local speed; refuse when the delay curve has sudden jumps")
    only.add_argument("--cut-only", action="store_true", help="only remove extra video where the delay curve jumps; refuse when video is also missing")
    only.add_argument("--pad-only", action="store_true", help="only fill gaps where video is missing; refuse when video is also extra")
    p.add_argument("--force", action="store_true", help="repair even when the folder is marked as a different version in different_version.txt, or when the delay curve jumps too fast for a tempo drift (treated as an edit point)")
    p.add_argument("--live", action="store_true", help="live performance: track the tempo continuously from the best match outwards and allow up to 15% local speed change")
    p.add_argument("--chords", action="store_true", help="different performance of the song (TV mime, re-recording, steady live take): align by harmony (chords) instead of loudness/onsets, allow up to 15% local speed change")
    p.add_argument("--no-chord-fallback", action="store_true", help="do not try the chord method when the regular repair checks Poor")
    p.add_argument("--anchors", help="prototype: a JSON file of song-time delay anchors (ground truth); default "
                                     "sync_anchors.json in the folder when --anchors is given without a path",
                   nargs="?", const=ANCHOR_FILE)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.set_defaults(fn=cmd_repair)
    p = sub.add_parser("restore", help="undo the last swap: bring the latest video.orig*.mp4 or video.originaltiming*.mp4 back as video.mp4 and restore song.ini.bak")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--only-video", action="store_true", help="restore the video only, leave song.ini alone")
    p.add_argument("--only-ini", action="store_true", help="restore song.ini only, leave the video alone")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("audit-review", help="walk flagged folders and ask per folder: fix / apply / skip / mark reviewed (terminal only)")
    p.add_argument("--report", help="use a previous audit CSV report instead of re-measuring")
    p.add_argument("--use-cache", action="store_true", help="reuse cached measurements (only without --report)")
    p.add_argument("--all", action="store_true", help="review every folder, not just flagged ones")
    p.add_argument("--swap", action="store_true", help="legacy: fix in this run swaps (now the default)")
    p.add_argument("--no-swap", action="store_true", help="fix in this run previews only (no swap, no ini write)")
    p.add_argument("--write-ini", action="store_true", help="legacy: fix now writes song.ini automatically on swap")
    p.set_defaults(fn=cmd_audit_review)
    p = sub.add_parser("cleanup", help="delete backup videos/ini files after testing")
    p.add_argument("--confirm", action="store_true", help="actually delete; without this, cleanup only lists what it would delete")
    p.add_argument("--dry-run", action="store_true", help="same as the default: list only, delete nothing")
    p.add_argument("--include-retimed", action="store_true", help="also delete video.retimed*.mp4 files (only do this if you have already swapped one into video.mp4, or do not need it)")
    p.add_argument("--only-video", action="store_true", help="delete video backups only, keep song.ini.bak")
    p.add_argument("--only-ini", action="store_true", help="delete song.ini.bak only, keep video backups")
    p.add_argument("--only-audacity", action="store_true", help="delete audacity_preview/ only, keep video/ini backups")
    p.add_argument("--keep-audacity", action="store_true", help="delete video/ini backups but keep audacity_preview/")
    p.set_defaults(fn=cmd_cleanup)
    p = sub.add_parser("audacity", help="measure, then open the song/vocals and video audio in Audacity with the delayed clip moved to its delay position")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--preview-dir", help="where to write the clean wavs and macro (default: <folder>/audacity_preview)")
    p.add_argument("--no-launch", action="store_true", help="write the files only, do not try to launch Audacity")
    p.add_argument("--audacity-exe", help="full path to audacity.exe, if it is not on PATH and not found in the usual install folders")
    p.add_argument("--pipe", action="store_true", help="deprecated: the LOF already moves the clip on open, so this does nothing now")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.add_argument("--offset", type=float, default=None, metavar="MS", help="use this video_start_time (ms) instead of the one in song.ini")
    p.add_argument("--use-measured", action="store_true", help="old behaviour: use a fresh measurement instead of song.ini")
    p.set_defaults(fn=cmd_audacity)
    p = sub.add_parser("preview", help="build a short clip with the song audio over the video picture at the measured delay, to judge sync by watching it")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--length", type=float, default=None, help="clip length in seconds (default: the full song, centred on the middle of the song)")
    p.add_argument("--at", type=float, default=None, help="song time in seconds to centre the clip on (default: middle of the song)")
    p.add_argument("--compare", action="store_true", help="side-by-side compare: the backup video (before the fix/repair) on the left, the current video.mp4 (after) on the right, both covering the same song window, labelled BEFORE / AFTER; writes sync_preview/preview_compare.mp4")
    p.add_argument("--compare-before", help="with --compare, the video file to put on the left (a filename in this folder, e.g. video.orig.mp4); needs --compare-after too")
    p.add_argument("--compare-after", help="with --compare, the video file to put on the right (a filename in this folder, e.g. video.repaired.mp4); needs --compare-before too")
    p.add_argument("--full-mix", action="store_true", help="lay the full mix over the clip instead of just the vocals: if song.* exists it is used (it already is the full mix); otherwise every non-blank stem in the folder (vocals, drums, guitar, rhythm, bass/keys) is mixed together. --song still wins outright.")
    p.add_argument("--open", action="store_true", help="open the finished clip in VLC (falls back to the default player if VLC is not found)")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.add_argument("--offset", type=float, default=None, metavar="MS", help="use this video_start_time (ms) instead of the one in song.ini")
    p.add_argument("--use-measured", action="store_true", help="old behaviour: use a fresh measurement instead of song.ini")
    p.set_defaults(fn=cmd_preview)
    p = sub.add_parser("strip-audio", help="remove the video's own audio track once a folder is synced (YARG plays only the song audio); final step, cannot re-measure afterwards without re-downloading")
    p.add_argument("--song"); p.add_argument("--video")
    p.add_argument("--dry-run", action="store_true", help="report how much space stripping would save, change nothing")
    p.add_argument("--keep-original", action="store_true", help="keep the original as video.orig*.mp4 (delete it with cleanup to actually save the space)")
    p.add_argument("--confirm", action="store_true", help="bulk mode only: strip without asking (terminal asks first; without a terminal, --confirm is required)")
    p.add_argument("--remeasure", action="store_true", help="ignore the measure cache and measure fresh")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the measure cache")
    p.set_defaults(fn=cmd_strip_audio)
    p = sub.add_parser("video-search", help="search YouTube and rank candidates")
    p.add_argument("--query", help="search query; default is artist + title from song.ini")
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--download", type=int, default=None, help="index from the ranked list to download as video.mp4 (uses the cached search in this folder if the query matches, no re-search)")
    p.add_argument("--download-url", help="download this YouTube URL directly, with no search at all")
    p.add_argument("--fresh", action="store_true", help="ignore the cached search and search again")
    p.add_argument("--report", help="write the ranked search results as JSON to this path (used by the GUI results table)")
    p.add_argument("--tie-heights", action="store_true", help="when the best results tie, look up their resolution (opens up to 4 video pages)")
    p.add_argument("--force", action="store_true", help="overwrite an existing video.mp4 on download")
    p.set_defaults(fn=cmd_search)
    p = sub.add_parser("bulk-video-search", help="walk a library and search for folders with no video, with per-folder approval")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--force", action="store_true", help="overwrite an existing video.mp4 on download")
    p.add_argument("--sort", action="store_true", help="opt-in: move each processed folder into Yes-video / No-video / Failed video under its parent, as you go")
    p.set_defaults(fn=cmd_search_missing)
    p = sub.add_parser("albumart", help="build a still background.jpg from the album cover, or a looping video.mp4 from an animated-art file or link of your own")
    p.add_argument("--apple-music-url", help="Apple Music album link (fallback if song.ini has no usable album id; album ids are not in song.ini)")
    p.add_argument("--album-id", help="numeric Apple Music album id, used directly instead of a link or auto-resolution (the number at the end of an Apple Music album URL)")
    p.add_argument("--storefront", default="us", help="Apple Music storefront, e.g. us, gb, ca (default: us)")
    p.add_argument("--art-url", help="link to an animated-art mp4/m3u8 of your own")
    p.add_argument("--art-file", help="animated-art mp4 file of your own to pillarbox")
    p.add_argument("--no-pingpong", action="store_true", help="do not ping-pong the art; use the plain clip (ping-pong is the default)")
    p.add_argument("--art-cache", help="art cache folder for hardlink reuse (default: $YARG_ART_CACHE, else the one in the settings, else none)")
    p.add_argument("--force", action="store_true", help="overwrite an existing video.mp4")
    p.set_defaults(fn=cmd_albumart)

    p = sub.add_parser("bulk-albumart", help="walk a library and apply album art for folders with no video or background, with per-folder approval")
    p.add_argument("--limit", type=int, default=5, help="album candidates to list per folder (default: 5)")
    p.add_argument("--storefront", default="us", help="Apple Music storefront, e.g. us, gb, ca (default: us)")
    p.add_argument("--art-cache", help="art cache folder for hardlink reuse (default: $YARG_ART_CACHE, else the one in the settings, else none)")
    p.add_argument("--force", action="store_true", help="overwrite an existing background and bypass the art cache")
    p.set_defaults(fn=cmd_bulk_albumart)

    # Hidden aliases for the renamed search commands: `search` and
    # `search-missing` still work, but they are not listed in --help.
    # Remap the first positional (the subcommand) before parsing, so
    # the parser only ever sees the new names. --folder's value is
    # skipped, so a folder literally named "search" is not remapped.
    _argv = sys.argv[1:]
    _i = 0
    while _i < len(_argv):
        _a = _argv[_i]
        if _a == "--folder":
            _i += 2
            continue
        if _a.startswith("-"):
            _i += 1
            continue
        if _a == "search":
            _argv[_i] = "video-search"
        elif _a == "search-missing":
            _argv[_i] = "bulk-video-search"
        break
    args = ap.parse_args(_argv)
    if getattr(args, "codec", None):
        globals()["VIDEO_CODEC"] = args.codec
    check_ffmpeg()
    args.fn(args)


if __name__ == "__main__":
    main()
