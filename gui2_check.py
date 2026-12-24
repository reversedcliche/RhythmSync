"""The GUI's whole-song check: verify the song.ini delay window by window, and measure the delay curve.
Reads the song folder only."""
import contextlib
import io
from pathlib import Path

import numpy as np

import yarg_sync as y


def _quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        return fn(*a, **k)


def verify_with_windows(folder, offset_ms):
    """Same check as yarg_sync.verify_delay, but keeps every counted
    window's time, miss and prominence."""
    video = folder / "video.mp4"
    stems = [p for p in y._onset_stems(folder / "song.ini") if p.suffix.lower() in y.AUDIO_EXTS]
    parts = []
    for p in stems:
        try:
            if y.loudest_window_db(p) <= y.BLANK_DB:
                continue
            parts.append(y.decode(p, sr=y.ONSET_SR))
        except SystemExit:
            continue
    if not parts:
        return {"verdict": "no audio"}
    mix = np.zeros(max(len(x) for x in parts))
    for x in parts:
        mix[:len(x)] += x
    fs = y._onset_env(mix)
    fv = y._onset_env(y.decode(video, sr=y.ONSET_SR))
    fps = y.ONSET_SR / y.ONSET_HOP
    W, C, H = int(y.VERIFY_WIN_S * fps), int(y.VERIFY_CTX_S * fps), int(y.VERIFY_LOCAL_S * fps)
    base = int(round(offset_ms / 1000.0 * fps))
    rows, landed, counted = [], [], 0
    t = 0
    while t + W <= len(fs):
        lg, r = y._live_ncc(fs, fv, t, base - C, base + C, W)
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
                miss = ((lg[lo + j] + frac) - base) * 1000.0 / fps
                if prom >= y.VERIFY_MIN_PROM:
                    counted += 1
                    centre = (t + W / 2) / fps
                    ok = bool(abs(miss) <= y.VERIFY_LAND_MS)
                    rows.append([round(centre, 1), round(float(miss), 1), round(float(prom), 1), ok])
                    if ok:
                        landed.append((centre, miss))
        t += int(y.VERIFY_STEP_S * fps)
    n = len(landed)
    med = float(np.median([abs(m) for _t, m in landed])) if landed else None
    drift = None
    if n >= 3:
        drift = float(np.polyfit([a for a, _ in landed], [b for _, b in landed], 1)[0]
                      * (len(mix) / y.ONSET_SR))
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
    return {"verdict": verdict, "windows": f"{n}/{counted}",
            "miss_ms": None if med is None else round(med, 1),
            "drift_ms": None if drift is None else round(drift, 1),
            "windows_detail": rows}


def dense_curve(folder):
    video = folder / "video.mp4"
    stems = y.find_stems(folder)
    if stems:
        d = _quiet(y.dense_measure_stems, stems, video)
    else:
        import gui2_audio           # no song.*/vocals.*: the same fallback stem the GUI passes with --song
        ref = gui2_audio.fallback_ref(folder)
        song = ref or y.find_audio(folder)[0]
        d = _quiet(y.dense_measure, song, video)
        if ref is not None:
            d["stems"] = [ref]
    # "trusted" can hold points re-tracked near the main curve that are not
    # in "points" (filled gaps); match on time AND offset, and list the
    # re-tracked ones as their own rows.
    key = lambda p: (round(float(p[0]), 3), round(float(p[1]), 4))
    pts = {key(p) for p in d["points"]}
    trusted = {key(p) for p in d["trusted"]}
    rows = []
    for p in d["points"]:
        rows.append([round(float(p[0]), 1), round(float(p[1]) * 1000, 1), round(float(p[2]), 1),
                     "trusted" if key(p) in trusted else "untrusted"])
    for p in d["trusted"]:
        if key(p) not in pts:
            rows.append([round(float(p[0]), 1), round(float(p[1]) * 1000, 1), round(float(p[2]), 1),
                         "retracked"])
    rows.sort(key=lambda r: (r[0], r[3]))
    return {"stems": [Path(s).name for s in d.get("stems", [])],
            "song_len_s": round(d["song_len"], 1), "video_len_s": round(d["video_len"], 1),
            "rows": rows,
            "note": "rows: [song_t_s, offset_ms, z, status]; status = trusted | untrusted (weak/wild "
                    "match, kept for context) | retracked (a weak window re-matched near the main curve)"}
