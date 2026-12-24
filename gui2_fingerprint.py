"""RhythmSync GUI 2 - audio fingerprint check: is the video's own audio the
same RECORDING as the song?

Uses Chromaprint (built into ffmpeg: -f chromaprint, raw fingerprint),
compares the song's mixed stems with the video's audio track, finds the
best alignment, then checks each ~15 s part of the song at its own best
alignment (so small drifts and edits don't hide a match). Read-only.

Result: same recording / different recording / partly the same (edits or a
part from another recording) / uncertain, with the share of the song that
matches and the time ranges that don't.
"""
import subprocess
from pathlib import Path

import numpy as np

AUDIO_EXTS = {".ogg", ".opus", ".mp3", ".wav", ".flac", ".m4a"}
SKIP = ("crowd", "preview", "video")
FRAME_S = 4096 / 3 / 11025          # chromaprint item step: 0.1238 s


def _stems(folder):
    out = []
    for p in sorted(Path(folder).iterdir()):
        if p.suffix.lower() in AUDIO_EXTS and not any(s in p.stem.lower() for s in SKIP):
            out.append(p)
    return out


def _fp(inputs, filt=None, timeout=300):
    args = ["ffmpeg", "-v", "error"]
    for i in inputs:
        args += ["-i", str(i)]
    if filt:
        args += ["-filter_complex", filt, "-map", "[m]"]
    else:
        args += ["-map", "0:a:0"]
    args += ["-ac", "1", "-f", "chromaprint", "-fp_format", "raw", "-"]
    p = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("ffmpeg could not fingerprint: " + p.stderr.decode(errors="replace")[-300:])
    return np.frombuffer(p.stdout, dtype="<u4").astype(np.uint32)


def song_fingerprint(folder):
    st = _stems(folder)
    if not st:
        raise RuntimeError("no song audio found")
    if len(st) == 1:
        return _fp(st)
    filt = "".join(f"[{i}:a:0]" for i in range(len(st))) + f"amix=inputs={len(st)}:normalize=0[m]"
    return _fp(st, filt)


def video_fingerprint(video):
    return _fp([video])


_POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def _ber(a, b):
    x = np.bitwise_xor(a, b)
    by = x.view(np.uint8)
    return _POP[by].sum() / (32.0 * len(a))


def _best_lag(s, v, lags, min_overlap=None):
    best = (1.0, 0)
    # a tiny overlap can look like a match by chance: insist on a real share of the song
    min_overlap = min_overlap or max(40, int(0.3 * min(len(s), len(v))))
    for lag in lags:
        # song frame i <-> video frame i + lag
        i0, i1 = max(0, -lag), min(len(s), len(v) - lag)
        if i1 - i0 < min_overlap:
            continue
        b = _ber(s[i0:i1], v[i0 + lag:i1 + lag])
        if b < best[0]:
            best = (b, lag)
    return best


def compare(folder, video=None, seg_s=8.0, search_s=3.0, delay_ms=None):
    # 8 s parts: still matches with a 3 % speed+pitch difference (tested: 15 s parts
    # dropped to 64 % there), and unrelated audio stays near the random level
    folder = Path(folder)
    video = Path(video) if video else folder / "video.mp4"
    s = song_fingerprint(folder)
    v = video_fingerprint(video)
    # global alignment: around the song.ini delay if given, else over the whole video
    if delay_ms is not None:
        c = int(round(delay_ms / 1000.0 / FRAME_S))
        span = int(20 / FRAME_S)
        lags = range(c - span, c + span + 1)
    else:
        lags = range(-len(s) + 40, len(v) - 40)
    g_ber, g_lag = _best_lag(s, v, lags)
    if delay_ms is not None and g_ber > 0.40:          # not near the delay: search everything
        g_ber2, g_lag2 = _best_lag(s, v, range(-len(s) + 40, len(v) - 40, 2))
        if g_ber2 < g_ber:
            g_ber, g_lag = g_ber2, g_lag2
    # per-part check at its own best lag near the global one
    seg = int(seg_s / FRAME_S)
    w = int(search_s / FRAME_S)
    parts = []
    for i0 in range(0, len(s) - seg // 2, seg):
        piece = s[i0:i0 + seg]
        best = (1.0, 0)
        for lag in range(g_lag - w, g_lag + w + 1):
            j0 = i0 + lag
            if j0 < 0 or j0 + len(piece) > len(v):
                continue
            b = _ber(piece, v[j0:j0 + len(piece)])
            if b < best[0]:
                best = (b, lag)
        parts.append({"t0": round(i0 * FRAME_S, 1), "t1": round((i0 + len(piece)) * FRAME_S, 1),
                      "ber": round(best[0], 3), "lag_ms": round(best[1] * FRAME_S * 1000)})
    MATCH = 0.32
    m = [p for p in parts if p["ber"] <= MATCH]
    share = len(m) / len(parts) if parts else 0
    # Chromaprint tells "this exact recording" from "not this recording" well, but not a
    # different performance of the same song from a different song: both come out near
    # the random level. That second question is left to the length / title / curve rules.
    if len(parts) < 4:
        verdict = "uncertain"
    elif share >= 0.7:                       # with 8 s parts, clean official videos score 0.75-1.0
        verdict = "same recording"
    elif share >= 0.3:
        verdict = "partly the same"          # edits, an added section, or a mix of takes
    else:
        verdict = "different recording"      # another performance, another mix, or another song
    runs, cur = [], None
    for p in parts:
        bad = p["ber"] > MATCH
        if bad and cur is None:
            cur = [p["t0"], p["t1"]]
        elif bad:
            cur[1] = p["t1"]
        elif cur is not None:
            runs.append(cur)
            cur = None
    if cur is not None:
        runs.append(cur)
    return {"verdict": verdict, "match_share": round(share, 2), "global_ber": round(g_ber, 3),
            "global_lag_ms": round(g_lag * FRAME_S * 1000), "parts": parts,
            "no_match_ranges": [[round(a), round(b)] for a, b in runs],
            "song_len_s": round(len(s) * FRAME_S, 1), "video_len_s": round(len(v) * FRAME_S, 1)}
