"""GUI 2.12.0: propose anchors from the vocals.

Run by the GUI's "vocalpropose" helper with the Python of a separation venv (made by
gui2_separation.py), never by the tool: Sync / Repair / Verify do not use it.

  python vocal_propose.py <song folder> <original video> <anchors.json> <htdemucs|roformer> <out.json>

1. Separates the vocals from the ORIGINAL video's audio (htdemucs on the GPU, or the Mel-Band RoFormer
   karaoke model for best quality), once per video: cached as sync_preview/vocals_video_<model>.flac with
   the video's size+time (Send skips sync_preview).
2. Takes the start of every vocal line from the chart (notes.mid PART VOCALS phrases), or from the vocals
   stem's own entries when the chart has none.
3. Finds each line in the video's vocals (vocal-activity correlation, best 30 places), then picks one place per
   line with a path that allows steady speed changes, occasional jumps (edits) and skipped lines, and refines
   each one locally.
4. Flags proposals that break the pattern of the lines around them, or that disagree with the user's anchors.
Writes the proposals to <out.json>; nothing is applied: the user keeps or drops each one in the editor.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import fftconvolve, resample_poly

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yarg_config as cfg   # noqa: E402

SR = 16000
HOP = 160            # 10 ms frames
FPS = SR / HOP
ROFORMER_DIR = cfg.get("models_dir")
ROFORMER = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt"
CONFIDENT = 0.75
# 2.21.0: how the proposals were made (the GUI makes them again when this changes; separations are kept)
METHOD = "rule12-1"       # 3.9.0: the 12-second rule (pattern-1 = 2.21.0)


def sig(p):
    s = Path(p).stat()
    return [s.st_size, int(s.st_mtime)]


def ffmpeg(*args):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-400:])


# ---------------------------------------------------------------- separation (cached)
def separate(folder, video, model, side="video"):
    """side "video": the original video's audio; side "song": the song's own audio (2.12.2: songs without a
    vocals stem, e.g. a single song.ogg). `video` is then the list of the song's audio files."""
    sp = folder / "sync_preview"
    sp.mkdir(exist_ok=True)
    out = sp / f"vocals_{side}_{model}.flac"
    meta = sp / f"vocals_{side}_{model}.json"
    drums_out = sp / f"drums_{side}_{model}.flac"      # 2.16.0: htdemucs's drums from the same pass
    srcs = list(video) if side == "song" else [video]
    key = [sig(s) for s in srcs] if side == "song" else sig(video)
    label = "Song vocals" if side == "song" else "Video vocals"
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
        if m.get("source") == key and out.is_file() and (model != "htdemucs" or drums_out.is_file()):
            print(f"{label}: already separated ({model}, {m.get('seconds', 0):.0f} s then)", flush=True)
            return out, 0.0, m.get("device", "")
    except (OSError, ValueError):
        pass
    import torch
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    name = torch.cuda.get_device_name(0) if dev == "cuda" else "the processor (no usable graphics card)"
    tmp = sp / "_vocal_sep"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    wav = tmp / f"{side}_audio.wav"
    if side == "song":
        print(f"Song audio: {', '.join(s.name for s in srcs)} (no vocals stem: separating the song's vocals too)",
              flush=True)
        ins = [a for s in srcs for a in ("-i", s)]
        mix = ["-filter_complex", f"amix=inputs={len(srcs)}:duration=longest:normalize=0"] if len(srcs) > 1 else []
        ffmpeg(*ins, *mix, "-vn", "-ac", "2", "-ar", "44100", wav)
    else:
        print(f"Video audio: {video.name} (the original download)", flush=True)
        ffmpeg("-i", video, "-vn", "-ac", "2", "-ar", "44100", wav)
    print(f"Separating the vocals with {model} on {name}…", flush=True)
    t0 = time.time()
    if model == "roformer":
        from audio_separator.separator import Separator
        s = Separator(model_file_dir=ROFORMER_DIR, output_dir=str(tmp), output_format="WAV",
                      output_single_stem="Vocals")
        s.load_model(ROFORMER)
        s.separate(str(wav))
        got = next(tmp.glob("*Vocals*.wav"), None)
    else:
        import demucs.separate
        # 2.16.0: all four stems (the same model and pass; --two-stems only summed the other three): the drums
        # are kept for the editor's Drums view and the drum proposals
        demucs.separate.main(["-n", "htdemucs", "-d", dev, "-o", str(tmp), str(wav)])
        got = next(tmp.rglob("vocals.wav"), None)
        dw = next(tmp.rglob("drums.wav"), None)
        if dw is not None:
            ffmpeg("-i", dw, "-ac", "1", "-ar", "44100", "-c:a", "flac", drums_out)
    secs = time.time() - t0
    if got is None:
        raise RuntimeError("the separation wrote no vocals file")
    ffmpeg("-i", got, "-ac", "1", "-ar", "44100", "-c:a", "flac", out)
    shutil.rmtree(tmp, ignore_errors=True)
    meta.write_text(json.dumps({"source": key, "source_name": ", ".join(s.name for s in srcs), "model": model,
                                "seconds": round(secs, 1), "device": dev}), encoding="utf-8")
    print(f"Separated in {secs:.0f} s.", flush=True)
    return out, secs, dev


# ---------------------------------------------------------------- features
def load_mono(path):
    x, sr = sf.read(str(path), always_2d=True)
    x = x.mean(axis=1)
    if sr != SR:
        g = np.gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g)
    return x.astype(np.float32)


def activity(x):
    """vocal activity: 10 ms energy in dB, scaled from the track's quiet floor to its loud end, 0..1"""
    n = len(x) // HOP
    f = x[:n * HOP].reshape(n, HOP)
    e = 10 * np.log10(np.mean(f * f, axis=1) + 1e-10)
    e = np.convolve(e, np.ones(5) / 5, mode="same")
    lo, hi = np.percentile(e, 15), np.percentile(e, 98)
    return np.clip((e - lo) / max(hi - lo, 1e-6), 0, 1).astype(np.float64)


def ncc(a, b):
    """normalised correlation of template a against every position of b: out[L] ~ corr(a, b[L:L+n])"""
    n = len(a)
    if len(b) < n:
        return np.zeros(0)
    a = a - a.mean()
    na = np.linalg.norm(a) + 1e-9
    num = fftconvolve(b, a[::-1], mode="valid")
    c1 = np.concatenate([[0.0], np.cumsum(b)])
    c2 = np.concatenate([[0.0], np.cumsum(b * b)])
    s1 = c1[n:] - c1[:-n]
    s2 = c2[n:] - c2[:-n]
    var = np.maximum(s2 - s1 * s1 / n, 1e-9)
    return num / (na * np.sqrt(var))


# ---------------------------------------------------------------- song side: vocal line starts
def chart_phrases(folder):
    try:
        import mido
        mf = mido.MidiFile(str(folder / "notes.mid"))
    except Exception:
        return []
    tpb = mf.ticks_per_beat
    tempo = sorted((t, m.tempo) for tr in mf.tracks for t, m in _abs(tr) if m.type == "set_tempo")
    if not tempo or tempo[0][0] != 0:
        tempo.insert(0, (0, 500000))
    segs, s, lt, lu = [], 0.0, 0, tempo[0][1]
    for tt, u in tempo:
        s += (tt - lt) / tpb * lu / 1e6
        segs.append((tt, s, u))
        lt, lu = tt, u

    def sec(tick):
        best = segs[0]
        for sg in segs:
            if sg[0] > tick:
                break
            best = sg
        return best[1] + (tick - best[0]) / tpb * best[2] / 1e6
    voc = next((tr for tr in mf.tracks if tr.name.strip().upper() == "PART VOCALS"), None)
    if voc is None:
        return []
    phr, notes, open_ = [], [], {}
    for t, m in _abs(voc):
        if m.type == "note_on" and m.velocity > 0:
            if m.note in (105, 106):
                open_[m.note] = t
            elif 36 <= m.note <= 84:
                notes.append(t)
        elif m.type in ("note_off", "note_on") and m.note in (105, 106) and m.note in open_:
            phr.append((open_.pop(m.note), t))
    notes.sort()
    out = []
    for a, b in sorted(set(phr)):
        ns = [n for n in notes if a <= n < b]
        if ns:
            out.append((sec(ns[0]), sec(b)))
    res = []
    for s0, e0 in sorted(out):
        if res and abs(s0 - res[-1][0]) < 0.05:
            continue
        res.append((s0, e0))
    return res


def _abs(track):
    t = 0
    for m in track:
        t += m.time
        yield t, m


def stem_phrases(fs):
    """no chart phrases: the vocal stem's own entries (active after at least 0.6 s of quiet)"""
    on = fs > 0.35
    out, quiet = [], 0
    for i, v in enumerate(on):
        if not v:
            quiet += 1
            continue
        if quiet >= 60:
            out.append(i / FPS)
        quiet = 0
    ends = out[1:] + [len(fs) / FPS]
    return [(s, min(e, s + 6.0)) for s, e in zip(out, ends)]


# ---------------------------------------------------------------- pairing
def candidates(fs, fv, s0, s1, dlo, dhi, k=30):
    i0 = max(0, int((s0 - 0.3) * FPS))
    i1 = max(int(min(s1, s0 + 2.5) * FPS), i0 + 30)
    a = fs[i0:i1]
    if len(a) < 30 or a.std() < 0.05:
        return []
    r = ncc(a, fv)                                   # r[j]: template placed at video frame j
    if not len(r):
        return []
    lags = np.arange(len(r)) - i0                    # delay in frames
    ok = (lags >= dlo * FPS) & (lags <= dhi * FPS)
    r = np.where(ok, r, -1.0)
    cands = []
    for j in np.argsort(-r[::2])[:400] * 2:
        if r[j] < 0.25 or len(cands) >= k:
            break
        if any(abs(j - c) < 40 for c, _ in cands):
            continue
        cands.append((j, float(r[j])))
    return [(lags[j] / FPS, z) for j, z in cands]


def refine(fs, fv, s0, d):
    i0 = max(0, int((s0 - 0.2) * FPS))
    a = fs[i0:i0 + int(1.4 * FPS)]
    lo = max(0, i0 + int((d - 0.3) * FPS))
    hi = min(len(fv), i0 + int((d + 0.3) * FPS) + len(a) + 1)
    r = ncc(a, fv[lo:hi])
    if not len(r) or a.std() < 0.02:
        return d, 0.0
    j = int(np.argmax(r))
    return (lo + j - i0) / FPS, float(r[j])


def viterbi(phr, cands, prior=None, fixed=None):
    """one place (or a skip) per line: steady speed is cheap, a jump (edit) costs J, a skip costs K.
    2.21.0: prior(t, d) adds a (small, capped) cost per place; fixed lines (your anchors) have one place, no skip."""
    J, K = 1.2, 0.9
    fixed = fixed or [False] * len(cands)
    states = [list(c) if fx else [(None, 0.0)] + c for c, fx in zip(cands, fixed)]
    pc = [[0.0 if d is None or prior is None or fixed[i] else prior(phr[i][0], d) for d, _z in s]
          for i, s in enumerate(states)]
    n = len(states)
    cost = [np.zeros(len(s)) for s in states]
    back = [np.zeros(len(s), dtype=int) for s in states]
    last = [[None] * len(s) for s in states]
    for j, (d, z) in enumerate(states[0]):
        cost[0][j] = K if d is None else -z + pc[0][j]
        last[0][j] = None if d is None else (phr[0][0], d)
    for i in range(1, n):
        prevs = [last[i - 1][q] if dq is None else (phr[i - 1][0], dq) for q, (dq, _z) in enumerate(states[i - 1])]
        for j, (d, z) in enumerate(states[i]):
            best, bk = 1e18, 0
            for q, prev in enumerate(prevs):
                if d is None:
                    c = cost[i - 1][q] + K
                elif prev is None:
                    c = cost[i - 1][q] - z + pc[i][j]
                else:
                    gap = max(phr[i][0] - prev[0], 0.5)
                    dd = abs(d - prev[1])
                    tr = (dd / gap / 0.3) ** 2 if dd <= 0.3 * gap + 0.15 else J + 0.02 * dd
                    c = cost[i - 1][q] + tr - z + pc[i][j]
                if c < best:
                    best, bk = c, q
            cost[i][j], back[i][j] = best, bk
            last[i][j] = prevs[bk] if d is None else (phr[i][0], d)
    j = int(np.argmin(cost[-1]))
    path = []
    for i in range(n - 1, -1, -1):
        path.append(j)
        j = back[i][j]
    path.reverse()
    return [states[i][j] for i, j in enumerate(path)]


def agree(t1, d1, t2, d2):
    """two points (s) that one steady stretch can join: up to 20 % speed difference"""
    return abs(d2 - d1) <= 0.3 + 0.2 * abs(t2 - t1)


def flag(props, anchors):
    for p in props:
        p["flags"], p["aflags"] = [], []
    # a line that sits well off a straight run of its neighbours (up to 2 each side within 25 s, which lie on
    # one line themselves): most likely matched to a different repeat of that line. Live takes drift a lot, so
    # only clear jumps count (over 0.5 s), and neighbours that do not agree with each other prove nothing.
    for i, p in enumerate(props):
        nb = [q for q in props[max(0, i - 2):i] + props[i + 1:i + 3] if abs(q["t"] - p["t"]) <= 25]
        if len(nb) < 3 or not any(q["t"] < p["t"] for q in nb) or not any(q["t"] > p["t"] for q in nb):
            continue
        t = np.array([q["t"] for q in nb])
        d = np.array([q["d"] for q in nb])
        k, c = np.polyfit(t, d, 1)
        if np.max(np.abs(d - (k * t + c))) > 0.2:
            continue
        dev = abs(p["d"] - (k * p["t"] + c))
        if dev > 0.5:
            p["flags"].append(f"breaks the pattern of the lines around it by {dev:.1f} s "
                              "(maybe a different repeat of this line)")
    for p in props:
        A = [(a["t"], a["delay_ms"] / 1000.0) for a in anchors]
        lo = max((a for a in A if a[0] <= p["t"]), default=None, key=lambda a: a[0])
        hi = min((a for a in A if a[0] >= p["t"]), default=None, key=lambda a: a[0])
        if lo and hi and lo != hi and hi[0] - lo[0] <= 40 and agree(lo[0], lo[1], hi[0], hi[1]):
            want = lo[1] + (hi[1] - lo[1]) * (p["t"] - lo[0]) / (hi[0] - lo[0])
            if abs(p["d"] - want) > 0.25:
                p["aflags"].append(f"disagrees with your anchors around it by {(p['d'] - want) * 1000:+.0f} ms")
        elif lo and not hi and p["t"] - lo[0] <= 10 and abs(p["d"] - lo[1]) > 0.3 + 0.2 * (p["t"] - lo[0]):
            p["aflags"].append(f"disagrees with your anchor before it by {(p['d'] - lo[1]) * 1000:+.0f} ms")
        elif hi and not lo and hi[0] - p["t"] <= 10 and abs(p["d"] - hi[1]) > 0.3 + 0.2 * (hi[0] - p["t"]):
            p["aflags"].append(f"disagrees with your anchor after it by {(p['d'] - hi[1]) * 1000:+.0f} ms")


BLANK_DB = -60.0     # 2.14.1: as yarg_sync: a stem whose loudest 1-second window is quieter than this is blank


def stem_real(p):
    """2.16.0: a stem has real sound through the song (the 2.15.0 vocals rule, for any stem)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    x = np.frombuffer(r.stdout, dtype=np.float32)
    n = len(x) // 8000
    if n == 0:
        return False
    db = 20 * np.log10(np.sqrt(np.mean(x[:n * 8000].reshape(n, 8000).astype(np.float64) ** 2, axis=1)) + 1e-12)
    return float(db.max()) > BLANK_DB and float(np.mean(db > -50.0)) >= 0.05


def drums_stems(folder):
    """2.16.0: the chart's real drums stems (drums.*, or drums_1..4.* when split by kit piece), [] when none or
    only placeholders."""
    return [p for p in sorted(Path(folder).iterdir()) if p.suffix.lower() in (".ogg", ".opus", ".mp3", ".wav", ".flac")
            and (p.stem.lower() == "drums" or p.stem.lower().startswith("drums_")) and stem_real(p)]


def song_sources(folder):
    """the song's own audio to separate from: song.* (or every stem when there is none)"""
    song = [p for p in sorted(folder.iterdir()) if p.suffix.lower() in (".ogg", ".opus", ".mp3", ".wav", ".flac")
            and (p.stem.lower() == "song" or p.stem.lower().startswith(("guitar", "rhythm", "keys", "bass", "drums",
                                                                        "crowd")))]
    return [p for p in song if p.stem.lower() == "song"] or song


def song_drums(folder):
    """2.16.0: the song's drums: the chart's real drums stems (a list, to mix), or the drums separated from the
    song (cached). Returns (list of paths, separated?, separation seconds)."""
    st = drums_stems(folder)
    if st:
        return st, False, 0.0
    src = song_sources(folder)
    if not src:
        raise SystemExit("This song has no audio files (song.ogg or stems) to find the drums in.")
    _v, s2, _d = separate(folder, src, "htdemucs", side="song")
    return [folder / "sync_preview" / "drums_song_htdemucs.flac"], True, s2


def video_drums(folder, video):
    """2.16.0: the original video's drums (htdemucs, cached with its vocals)."""
    _v, s, dev = separate(folder, video, "htdemucs")
    return folder / "sync_preview" / "drums_video_htdemucs.flac", s, dev


def vocals_stem(folder):
    """2.14.1: the chart's vocals stem if it has real audio, else None. Some charts ship a silent vocals.ogg
    placeholder (Future Islands - Light House); that counts as no stem, as it does in the sync tool."""
    voc = next((p for p in sorted(Path(folder).glob("vocals.*"))
                if p.suffix.lower() in (".ogg", ".opus", ".mp3", ".wav", ".flac")), None)
    if voc is None:
        return None
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(voc), "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    x = np.frombuffer(r.stdout, dtype=np.float32)
    n = len(x) // 8000
    if n == 0:
        return None
    rms = np.sqrt(np.mean(x[:n * 8000].reshape(n, 8000).astype(np.float64) ** 2, axis=1))
    db = 20 * np.log10(rms + 1e-12)
    # 2.15.0: and sound through the song (5 % of windows over -50 dBFS): a blip then silence is a placeholder too
    return voc if float(db.max()) > BLANK_DB and float(np.mean(db > -50.0)) >= 0.05 else None


def song_vocals(folder, model="htdemucs"):
    """The song's vocals: the vocals stem, or (2.12.2) the vocals separated from song.ogg / the stems (cached).
    Returns (path, separation seconds)."""
    voc = vocals_stem(folder)
    if voc is not None:
        return voc, 0.0
    song = song_sources(folder)
    if not song:
        raise SystemExit("This song has no audio files (song.ogg or stems) to find the vocals in.")
    voc, s2, _d = separate(folder, song, model, side="song")
    return voc, s2


def steer_range(t, anchors, dlo, dhi):
    """2.16.1: where to look for a line at song time t, given the user's anchors. Between two anchors that one
    steady stretch can join (up to 60 s apart): near the delay they give, within 0.25 s + 5 % of the distance to
    the nearer one (at most 1 s). Within 15 s beyond the first or last anchor: near that anchor's delay, within
    0.3 s + 5 % of the distance. Anywhere else (or with no anchors): the whole video (dlo..dhi)."""
    A = sorted((a["t"], a["delay_ms"] / 1000.0) for a in anchors)
    lo = max((a for a in A if a[0] <= t), default=None)
    hi = min((a for a in A if a[0] >= t), default=None)
    if lo and hi and lo != hi and hi[0] - lo[0] <= 60 and agree(lo[0], lo[1], hi[0], hi[1]):
        dp = lo[1] + (hi[1] - lo[1]) * (t - lo[0]) / (hi[0] - lo[0])
        r = min(1.0, 0.25 + 0.05 * min(t - lo[0], hi[0] - t))
        return dp - r, dp + r
    if lo and hi and lo == hi:
        return lo[1] - 0.3, lo[1] + 0.3
    one = lo if (lo and not hi) else hi if (hi and not lo) else None
    if one and abs(t - one[0]) <= 15:
        r = min(1.0, 0.3 + 0.05 * abs(t - one[0]))
        return one[1] - r, one[1] + r
    return dlo, dhi


# ---------------------------------------------------------------- 2.21.0: the pattern your anchors make
# Tested on 15 songs with 18-65 of hand-set anchors (tuned on 4, scored on 11; given only 3-4 of the anchors,
# proposals compared with the hidden ones): within 250 ms 61 % -> 69 %, off by more than 1 s 34 % -> 23 %.
# The pattern only chooses between plausible vocal matches: the place itself is
# always the vocal match, nothing is moved onto the pattern or hidden for being off it.
PAT_STEP = (0.4, 0.08)        # neighbouring anchors further apart than this (s + share of the gap) are a step (edit)
PAT_S0, PAT_S1, PAT_SMAX = 0.25, 0.12, 4.0   # how sure the pattern is: s0 + s1 * seconds from the anchor it comes from
PAT_W, PAT_CAP = 0.03, 4.0    # cost w * (sigmas off)^2, at most w * cap: a strong, consistent match still wins
PAT_EXTRA = 6                 # extra places searched around the pattern, besides the whole-video search


def _pat_same(a, b):
    return abs(b[1] - a[1]) <= PAT_STEP[0] + PAT_STEP[1] * abs(b[0] - a[0])


def pattern_runs(anchors):
    """the anchors as runs of steady drift (a step between runs is an edit); one anchor that disagrees with both
    neighbours while they agree with each other is left out. Each run gets a drift (median of its anchor pairs at
    least 5 s apart, at most 10 %; a single anchor gets the other runs' median)."""
    A = sorted((a["t"], a["delay_ms"] / 1000.0) for a in anchors)
    if len(A) >= 3:
        keep = [A[0]]
        for i in range(1, len(A) - 1):
            a, b, c = A[i - 1], A[i], A[i + 1]
            if not _pat_same(a, b) and not _pat_same(b, c) and _pat_same(a, c):
                continue
            keep.append(b)
        keep.append(A[-1])
        A = keep
    runs = [[A[0]]] if A else []
    for a in A[1:]:
        if _pat_same(runs[-1][-1], a):
            runs[-1].append(a)
        else:
            runs.append([a])
    out, allsl = [], []
    for r in runs:
        sl = [(b[1] - a[1]) / (b[0] - a[0]) for i, a in enumerate(r) for b in r[i + 1:] if b[0] - a[0] >= 5]
        s = float(np.clip(np.median(sl), -0.1, 0.1)) if sl else None
        if s is not None:
            allsl.append(s)
        out.append({"pts": r, "slope": s})
    g = float(np.median(allsl)) if allsl else 0.0
    for r in out:
        if r["slope"] is None:
            r["slope"] = g
    return out


def pattern_predict(runs, t):
    """[(expected delay, sigma)] at song time t: one inside a run, the two sides' lines in a step gap, the nearest
    run's line carried on before the first / after the last anchor"""
    if not runs:
        return []
    for r in runs:
        pts = r["pts"]
        if pts[0][0] <= t <= pts[-1][0]:
            lo = max(a for a in pts if a[0] <= t)
            hi = min(a for a in pts if a[0] >= t)
            if lo == hi:
                return [(lo[1], PAT_S0 * 0.6)]
            d = lo[1] + (hi[1] - lo[1]) * (t - lo[0]) / (hi[0] - lo[0])
            return [(d, min(PAT_SMAX, PAT_S0 * 0.6 + PAT_S1 * min(t - lo[0], hi[0] - t)))]
    hyps = []
    left = max((r for r in runs if r["pts"][-1][0] < t), default=None, key=lambda r: r["pts"][-1][0])
    right = min((r for r in runs if r["pts"][0][0] > t), default=None, key=lambda r: r["pts"][0][0])
    if left:
        a = left["pts"][-1]
        hyps.append((a[1] + left["slope"] * (t - a[0]), min(PAT_SMAX, PAT_S0 + PAT_S1 * (t - a[0]))))
    if right:
        a = right["pts"][0]
        hyps.append((a[1] + right["slope"] * (t - a[0]), min(PAT_SMAX, PAT_S0 + PAT_S1 * (a[0] - t))))
    return hyps


def pattern_path(fs, fv, phr, anchors, dlo, dhi):
    """2.21.0: one delay (or None) per line, chosen with the anchors' pattern; [(delay, score) | (None, 0)]"""
    runs = pattern_runs(anchors)
    cands = []
    for s, e in phr:
        c = candidates(fs, fv, s, e, dlo, dhi)
        for d0, sg in pattern_predict(runs, s):
            for d, z in candidates(fs, fv, s, e, d0 - 2 * sg, d0 + 2 * sg, k=PAT_EXTRA):
                if all(abs(d - x) > 0.2 for x, _ in c):
                    c.append((d, z))
        cands.append(c)

    def prior(t, d):
        h = pattern_predict(runs, t)
        if not h:
            return 0.0
        return PAT_W * min(min(((d - d0) / sg) ** 2 for d0, sg in h), PAT_CAP)
    keep = [((s, e), c, False, i) for i, ((s, e), c) in enumerate(zip(phr, cands)) if c]
    keep += [((a["t"], a["t"]), [(a["delay_ms"] / 1000.0, 1.0)], True, None) for a in anchors]
    keep.sort(key=lambda x: x[0][0])
    out = [(None, 0.0)] * len(phr)
    if not keep:
        return out, []
    path = viterbi([k[0] for k in keep], [k[1] for k in keep], prior, [k[2] for k in keep])
    for k, st in zip(keep, path):
        if not k[2]:
            out[k[3]] = st
    return out, [p for p, c in zip(phr, cands) if c]


# ---------------------------------------------------------------- 3.9.0: the 12-second rule
# Besides matching each line itself, the ~12 s of song vocals around it are matched at the same place, and a line
# can be left blank when nothing fits well (a blank costs SKIP, so a weak, lonely match loses to leaving it blank).
# Tested on 57 songs with anchors set by hand (1,776 anchors): more than 1 s off,
# given 3-4 anchors 12.3 % -> 7.3 % (lines with a proposal 93 % -> 91 %), given none 27.8 % -> 12.7 % (93 % -> 81 %).
# The anchors' pattern still only says where to search and how to choose; the place is always the vocal match.
R12_JUMP, R12_SKIP = 1.2, 0.1        # a jump (edit) between lines; leaving a line blank (0.9 before 3.9.0)
R12_WIN, R12_SLACK = 6.0, 0.15       # +-6 s around the line's middle; best match within +-0.15 s of the place


def match12(fs, fv, s, e):
    """delay -> match of the 12 s of song vocals around the line (None: too short or silent there)"""
    from scipy.ndimage import maximum_filter1d
    c = (s + min(e, s + 6)) / 2
    i0, i1 = max(0, int((c - R12_WIN) * FPS)), min(len(fs), int((c + R12_WIN) * FPS))
    a = fs[i0:i1]
    if len(a) < 50 or a.std() < 1e-4:
        return lambda d: None
    pad = len(a)                     # the window may hang over the video's start or end
    r = maximum_filter1d(ncc(a, np.pad(fv, (pad, pad))), 2 * int(R12_SLACK * FPS) + 1)

    def at(d):
        j = int(round(d * FPS)) + i0 + pad
        return float(r[j]) if 0 <= j < len(r) else None
    return at


def rule12_path(fs, fv, phr, anchors):
    """3.9.0: [(line start, delay s, refine score)] chosen, and the best guess for each line left blank
    [(line start, delay s, refine score)]. Lines whose places were all left out (too weak) have no guess."""
    song_len, vid_len = len(fs) / FPS, len(fv) / FPS
    dlo, dhi = -max(song_len, 40.0), max(vid_len, 40.0)
    runs = pattern_runs(anchors)
    rows = []
    for s, e in phr:
        pr = pattern_predict(runs, s)
        c = list(candidates(fs, fv, s, e, dlo, dhi))
        for d0, sg in pr:
            for d, z in candidates(fs, fv, s, e, d0 - 2 * sg, d0 + 2 * sg, k=PAT_EXTRA):
                if all(abs(d - x) > 0.2 for x, _ in c):
                    c.append((d, z))
        m = match12(fs, fv, s, e)
        st = []
        for d, z in c:
            d2, z2 = refine(fs, fv, s, d)       # refined before the path: places never shown are left out here
            if z2 < 0.35 or s + d2 < 0 or s + d2 > vid_len:
                continue
            v = z - (PAT_W * min(min(((d - d0) / sg) ** 2 for d0, sg in pr), PAT_CAP) if pr else 0.0)
            w = m(d)
            st.append((d2, z2, v if w is None else (v + w) / 2))
        if st:
            rows.append((s, st, False))
    rows += [(a["t"], [(a["delay_ms"] / 1000.0, 1.0, 1.0)], True) for a in anchors]
    rows.sort(key=lambda x: x[0])
    if not rows:
        return [], []
    cost = lt = ld = None
    back = []
    for t, st, fixed in rows:                  # the last state of a line is "leave it blank" (never your anchors)
        d = np.array([x[0] for x in st])
        em = -np.array([x[2] for x in st])
        if cost is None:
            c, b, nt, nd = em, np.zeros(len(d), int), np.full(len(d), t), d
            if not fixed:
                c, b, nt, nd = np.append(c, R12_SKIP), np.append(b, 0), np.append(nt, t), np.append(nd, np.nan)
        else:
            gap = np.maximum(t - lt, 0.5)[:, None]
            dd = np.abs(d[None] - ld[:, None])
            tr = np.where(np.isnan(dd), 0, np.where(dd <= 0.3 * gap + 0.15, (dd / gap / 0.3) ** 2, R12_JUMP + 0.02 * dd))
            C = cost[:, None] + tr + em[None]
            b, c, nt, nd = C.argmin(0), C.min(0), np.full(len(d), t), d
            if not fixed:
                q = int(cost.argmin())
                c, b = np.append(c, cost[q] + R12_SKIP), np.append(b, q)
                nt, nd = np.append(nt, lt[q]), np.append(nd, ld[q])
        cost, lt, ld = c, nt, nd
        back.append(b)
    j = int(cost.argmin())
    out, blank = [], []
    for i in range(len(rows) - 1, -1, -1):
        s, st, fixed = rows[i]
        if not fixed:
            if j < len(st):
                out.append((s, st[j][0], st[j][1]))
            else:
                g = max(st, key=lambda x: x[2])
                blank.append((s, g[0], g[1]))
        j = back[i][j]
    return out[::-1], blank[::-1]


def propose_items(folder, video, model, anchors, quiet=False, steer=True):
    """2.13.0: the proposal pipeline (also used by anchor_extras.py for the phrase windows of the lyrics).
    Returns (items, info)."""
    vfile, secs, dev = separate(folder, video, model)
    voc, s2 = song_vocals(folder, model)
    secs += s2
    if not quiet:
        print("Finding the vocal lines…", flush=True)
    fv = activity(load_mono(vfile))
    fs = activity(load_mono(voc))
    phr = chart_phrases(folder)
    src = "chart vocal phrases"
    if len(phr) < 4:
        phr, src = stem_phrases(fs), "the vocals stem's entries (the chart has no vocal phrases)"
    if not quiet:
        print(f"{len(phr)} vocal lines from {src}", flush=True)
    song_len, vid_len = len(fs) / FPS, len(fv) / FPS
    blank = []
    if steer:                                      # 3.9.0: the 12-second rule, with or without anchors
        chosen, blank = rule12_path(fs, fv, phr, anchors)
        pairs = None
    else:                                          # steer=False (tests only): the plain path of 2.12-2.20
        cands = [candidates(fs, fv, s, e, -max(song_len, 40.0), max(vid_len, 40.0)) for s, e in phr]
        keep = [(p, c) for p, c in zip(phr, cands) if c]
        path = viterbi([p for p, _ in keep], [c for _, c in keep]) if keep else []
        pairs = list(zip([p for p, _ in keep], path))
    props = []
    if pairs is None:                              # 3.9.0: already refined and checked in rule12_path
        props = [{"t": round(s, 3), "d": d2, "score": round(z2, 2)} for s, d2, z2 in chosen]
    for (s, _e), (d, _z) in pairs or []:
        if d is None:
            continue
        d2, z2 = refine(fs, fv, s, d)
        if z2 < 0.35 or s + d2 < 0 or s + d2 > vid_len:
            continue
        props.append({"t": round(s, 3), "d": d2, "score": round(z2, 2)})
    flag(props, anchors)
    items = [{"t": p["t"], "delay_ms": round(p["d"] * 1000, 1), "score": p["score"], "flags": p["flags"],
              "confident": p["score"] >= CONFIDENT and not p["flags"], "aflags": p["aflags"]} for p in props]
    # 3.9.0: lines left blank (nothing fit well): their best guess, only shown with "show low-confidence",
    # never confident, never used by the drums or the lyrics
    nblank = len(phr) - len(props)
    guesses = [{"t": round(s, 3), "delay_ms": round(d2 * 1000, 1), "score": round(z2, 2), "flags": [], "aflags": [],
                "confident": False, "blank": True} for s, d2, z2 in blank]
    return items, {"model": model, "device": dev, "separate_s": round(secs, 1), "lines": len(phr), "lines_from": src,
                   "phrases": phr, "blank": guesses, "blank_lines": nblank}


# ---------------------------------------------------------------- 2.16.0: anchors proposed from the drums
# Drum patterns repeat every bar, and the videos that need anchors are mostly live takes or drift in speed, so a
# drum window found anywhere in the video is usually the wrong bar (tested: right 0 times in 130). What the drums do
# well is the fine placement once the delay is known to within about 150 ms: between two points that agree (your
# anchors and the confident vocal proposals), the delay is predicted, and the drums move it onto the actual hits.
# Tested leave-one-out on 7 anchored songs: the sure ones were within 60 ms 25 times in 28; the prediction alone
# was within 60 ms about half the time.
DRUM_WIN_S = 5.0        # song seconds compared at a time
DRUM_RANGE_S = 0.15     # search either side of the predicted delay
DRUM_EVERY_S = 6.0      # one proposal per this many seconds in a gap
DRUM_SURE_R, DRUM_SURE_MARGIN = 0.45, 0.08
DRUM_SURE_MOVE_MS = 80   # moved further than this from the prediction: shown as low confidence (tested: 10 of 11 within 60 ms when not)


def onset_env(x, sm=3):
    """drum hits: 10 ms log-energy rises (half-wave), scaled, lightly smoothed"""
    n = len(x) // HOP
    f = x[:n * HOP].reshape(n, HOP).astype(np.float64)
    e = np.log10(np.mean(f * f, axis=1) + 1e-8)
    o = np.maximum(0.0, np.diff(e, prepend=e[0]))
    o = o / max(np.percentile(o, 99.5), 1e-6)
    k = np.exp(-0.5 * (np.arange(-2 * sm, 2 * sm + 1) / (sm / 2)) ** 2)
    return np.clip(np.convolve(o, k / k.sum(), mode="same"), 0, 1.5)


def load_mix(paths):
    xs = [load_mono(p) for p in paths]
    n = max(len(x) for x in xs)
    out = np.zeros(n, dtype=np.float32)
    for x in xs:
        out[:len(x)] += x
    return out


def drum_local(fs, fv, t, dpred, slope, win=DRUM_WIN_S, rng=DRUM_RANGE_S):
    """the song's drums around t found in the video's within dpred +- rng (the song window stretched by the local
    speed). Returns (delay, score, margin over the next-best place at least 60 ms away) or None."""
    i0, i1 = int((t - win / 2) * FPS), int((t + win / 2) * FPS)
    if i0 < 0 or i1 > len(fs):
        return None
    seg = fs[i0:i1]
    if seg.std() < 0.03 or np.sum(seg > 0.3) < 6:
        return None
    m = max(1, int(round(len(seg) * (1 + slope))))
    seg2 = np.interp(np.linspace(0, len(seg) - 1, m), np.arange(len(seg)), seg)
    vc = (t + dpred) * FPS
    lo, hi = int(vc - m / 2 - rng * FPS), int(vc + m / 2 + rng * FPS) + 1
    if lo < 0 or hi > len(fv):
        return None
    r = ncc(seg2, fv[lo:hi])
    if not len(r):
        return None
    j = int(np.argmax(r))
    mask = np.abs(np.arange(len(r)) - j) > 6
    r2 = float(r[mask].max()) if mask.any() else -1.0
    return (lo + j + m / 2) / FPS - t, float(r[j]), float(r[j]) - r2


def drum_base(folder, video, anchors):
    """the points the drums work from: your anchors, and the confident vocal proposals (on this video) that are
    not near one of them. [(t, delay s, "anchor" | "vocals")], sorted."""
    pts = [(a["t"], a["delay_ms"] / 1000.0, "anchor") for a in anchors]
    try:
        vj = json.loads((folder / "sync_preview" / "vocal_proposals.json").read_text(encoding="utf-8"))
        if vj.get("source") == sig(video):
            for i in vj.get("items", []):
                if i.get("confident") and not i.get("aflags") and not any(abs(i["t"] - a["t"]) < 3 for a in anchors):
                    pts.append((i["t"], i["delay_ms"] / 1000.0, "vocals"))
    except (OSError, ValueError):
        pass
    return sorted(pts)


def propose_drum_items(folder, video, anchors, quiet=False):
    """Proposals in the gaps (over 8 s) between two base points that one steady stretch can join: every ~6 s the
    delay is predicted from the two, and the drums place it on the actual hits; only the sure ones are kept."""
    vd, secs, dev = video_drums(folder, video)
    sd, separated, s2 = song_drums(folder)
    secs += s2
    base = drum_base(folder, video, anchors)
    if not quiet:
        print("Song drums: " + ("separated from the song (the chart has no real drums stem)" if separated
                                else ", ".join(p.name for p in sd)), flush=True)
        print(f"Working from {sum(1 for b in base if b[2] == 'anchor')} anchor(s) and "
              f"{sum(1 for b in base if b[2] == 'vocals')} confident vocal proposal(s)", flush=True)
    info = {"model": "htdemucs", "device": dev, "separate_s": round(secs, 1),
            "song_drums": "separated" if separated else "stem", "base": len(base)}
    if len(base) < 2:
        info.update(lines=0, lines_from="no base", note="needs at least two anchors (or confident vocal proposals)")
        if not quiet:
            print("The drums need at least two anchors (or confident vocal proposals) to work between: set a few "
                  "first.", flush=True)
        return [], info
    fs, fv = onset_env(load_mix(sd)), onset_env(load_mono(vd))
    props, tried, gaps = [], 0, 0
    for (t0, d0, _k0), (t1, d1, _k1) in zip(base, base[1:]):
        gap = t1 - t0
        if gap < 8.0 or not agree(t0, d0, t1, d1):
            continue
        gaps += 1
        slope = (d1 - d0) / gap
        n = max(1, int(round((gap - 4.0) / DRUM_EVERY_S)))
        for k in range(n):
            t = t0 + 2.0 + (gap - 4.0) * (k + 0.5) / n
            dp = d0 + slope * (t - t0)
            res = drum_local(fs, fv, t, dp, slope)
            tried += 1
            if res is None:
                continue
            d, r, margin = res
            if r < DRUM_SURE_R or margin < DRUM_SURE_MARGIN:
                continue
            # the anchor sits on the strongest hit near t (a clear spot to check by ear)
            a, b = int((t - 0.6) * FPS), int((t + 0.6) * FPS)
            tp = (a + int(np.argmax(fs[a:b]))) / FPS if b > a else t
            props.append({"t": round(tp, 3), "d": round(d, 4), "score": round(r, 2),
                          "margin": round(margin, 2), "moved_ms": round((d - dp) * 1000, 1)})
    flag(props, anchors)
    items = [{"t": p["t"], "delay_ms": round(p["d"] * 1000, 1), "score": p["score"], "flags": p["flags"],
              "confident": not p["flags"] and not p["aflags"] and abs(p["moved_ms"]) <= DRUM_SURE_MOVE_MS, "aflags": p["aflags"], "src": "drums",
              "moved_ms": p["moved_ms"]} for p in props]
    info.update(lines=tried, lines_from=f"{gaps} gap(s)")
    if not quiet:
        print(f"{gaps} gap(s) between them, {tried} spot(s) tried, {len(items)} sure", flush=True)
    return items, info


def main():
    folder, video, afile, model, outp = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], Path(sys.argv[5])
    anchors = json.loads(afile.read_text(encoding="utf-8")).get("anchors", []) if afile.is_file() else []
    if model == "drums":                                   # 2.16.0
        items, info = propose_drum_items(folder, video, anchors)
    else:
        items, info = propose_items(folder, video, model, anchors)
    nconf = sum(1 for i in items if i["confident"])
    print(f"{len(items)} proposed anchor(s), {nconf} confident; nothing is applied until you keep them.", flush=True)
    for i in items:
        m, s = divmod(i["t"], 60)
        print(f"  {int(m)}:{s:05.2f}  {i['delay_ms']:9.1f} ms  score {i['score']:.2f}"
              + ("" if i["confident"] else "  (low confidence)" if not i["flags"] else "  ⚑ " + "; ".join(i["flags"]))
              + ("  ⚑ " + "; ".join(i["aflags"]) if i["aflags"] else ""),
              flush=True)
    info = {k: v for k, v in info.items() if k != "phrases"}
    outp.write_text(json.dumps({"items": items, **info, "source": sig(video), "method": METHOD}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("MIOPEN_LOG_LEVEL", "1")          # AMD: no workspace warnings in the job log
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")
    sys.exit(main())
