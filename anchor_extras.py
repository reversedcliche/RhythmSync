"""GUI 2.13.0: extras for the anchor editor, run by the GUI's "anchorextra" helper with the separation venv's Python
(made by gui2_separation.py), never by the tool.

  python anchor_extras.py vocals <song folder> <original video>
      The video track's "Vocals only" audio: the vocals separated from the ORIGINAL video (htdemucs, cached as
      sync_preview/vocals_video_htdemucs.flac, shared with Propose anchors from vocals), written as
      sync_preview/anchor_videovocals.flac. When the song has no vocals stem, the song's own vocals are separated
      too (song.ogg / the stems) and written as sync_preview/anchor_vocals.flac for the song track.

  python anchor_extras.py lyrics <song folder> <original video>
      Lyrics for the editor, display only (never an anchor source): the chart's words with their song times
      (notes.mid PART VOCALS), then the same words found in the video's vocals with Whisper (medium.en via
      stable-ts), aligned phrase by phrase inside the window each vocal-line proposal points to (aligning the
      whole song at once loses its place). Written to sync_preview/anchor_lyrics.json, keyed to the original.
"""
import difflib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vocal_propose as vp  # noqa: E402
import yarg_config as cfg  # noqa: E402

WHISPER_DIR = Path(cfg.get("models_dir")) / "whisper"
WHISPER_MODEL = "medium.en"
PAD = 0.75           # seconds of video around each phrase window
MIN_P = 0.5          # word confidence shown as solid


def enc44(src, out):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "44100", "-c:a", "flac",
                        "-compression_level", "5", str(out)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-400:])


def do_vocals(folder, video):
    sp = folder / "sync_preview"
    vfile, secs, dev = vp.separate(folder, video, "htdemucs")
    enc44(vfile, sp / "anchor_videovocals.flac")
    files = ["videovocals"]
    # 2.16.0: the video's drums, from the same pass
    vd = sp / "drums_video_htdemucs.flac"
    if vd.is_file():
        enc44(vd, sp / "anchor_videodrums.flac")
        files.append("videodrums")
    has_stem = vp.vocals_stem(folder) is not None   # 2.14.1: a silent vocals.ogg counts as none
    if not has_stem:
        voc, s2 = vp.song_vocals(folder, "htdemucs")
        enc44(voc, sp / "anchor_vocals.flac")
        files.append("vocals")
        secs += s2
    # 2.16.0: the song's drums when the chart has no real drums stem (the prep makes them from a real one)
    if not vp.drums_stems(folder):
        sd, _sep, s3 = vp.song_drums(folder)
        enc44(sd[0], sp / "anchor_drums.flac")
        files.append("drums")
        secs += s3
    (sp / "anchor_extra_vocals.json").write_text(json.dumps({"source": vp.sig(video), "files": files,
                                                             "song_separated": not has_stem}), encoding="utf-8")
    print(f"Vocals ready ({', '.join(files)}).", flush=True)
    print("RESULT:" + json.dumps({"files": files, "seconds": round(secs, 1), "device": dev}), flush=True)
    return 0


# ---------------------------------------------------------------- chart lyrics
def chart_syllables(mid_path):
    import mido
    mid = mido.MidiFile(str(mid_path))
    tpb = mid.ticks_per_beat
    tempos, t = [], 0
    for msg in mid.tracks[0]:
        t += msg.time
        if msg.type == "set_tempo":
            tempos.append((t, msg.tempo))
    if not tempos or tempos[0][0] != 0:
        tempos.insert(0, (0, 500000))

    def sec(tick):
        s, pt, pus = 0.0, 0, tempos[0][1]
        for (tt, us) in tempos:
            if tt >= tick:
                break
            s += (tt - pt) * pus / 1e6 / tpb
            pt, pus = tt, us
        return s + (tick - pt) * pus / 1e6 / tpb
    for tr in mid.tracks:
        if tr.name.strip().upper() != "PART VOCALS":
            continue
        out, t = [], 0
        for msg in tr:
            t += msg.time
            if msg.type in ("lyrics", "text") and not msg.text.startswith("["):
                out.append((round(sec(t), 3), msg.text))
        return out
    return []


def chart_words(folder):
    """Syllables joined into words: '-'/'=' join to the next syllable, '+' continues a held note, '#', '^', '$', '/'
    are markers."""
    mid = folder / "notes.mid"
    if not mid.is_file():
        return []
    out, cur, t0 = [], "", None
    for (t, s) in chart_syllables(mid):
        s = s.replace("#", "").replace("^", "").replace("$", "").replace("/", "").strip()
        if s in ("+", ""):
            continue
        join = s.endswith("-") or s.endswith("=")
        s = s.rstrip("-=")
        if t0 is None:
            t0 = t
        cur += s
        if not join:
            out.append([t0, cur])
            cur, t0 = "", None
    if cur:
        out.append([t0, cur])
    return out


def load16k(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    return np.frombuffer(r.stdout, dtype=np.float32)


# ---------------------------------------------------------------- lyrics, 2.13.1
# Each chart line is searched in a short window of the video's vocals around where it is expected (the user's anchors,
# else the vocal-line proposals); Whisper places the words by ear inside that window. Tests on Helpless and Back of a
# Car: a ±0.75 s window placed about half the words within 0.3 s, a ±8 s window only a third (Whisper latches onto the
# wrong repeat of a line), so the window stays short. The independent guide is "by ear" instead: Whisper writes down
# what it hears in the whole video with no script, and lines whose words match the chart are placed there, whatever
# the anchors say. The editor flags lines that disagree with the anchors.
EAR_SPREAD = 1.0          # by ear: a line's matched words must agree within this many seconds
IDLE_S = 600              # the worker quits (releasing the graphics memory) after this long without work
_MODEL = None


def model():
    global _MODEL
    if _MODEL is None:
        import stable_whisper
        import torch
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        _MODEL = stable_whisper.load_model(WHISPER_MODEL, device=dev, download_root=str(WHISPER_DIR))
    return _MODEL


def norm_word(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def read_anchors(folder, video):
    """The user's anchors as sorted [(song time, delay s)] when they were set on this original, else []."""
    try:
        d = json.loads((folder / "sync_anchors.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if list(d.get("source") or []) != list(vp.sig(video)):
        return []
    return sorted((float(a["t"]), float(a["delay_ms"]) / 1000) for a in d.get("anchors", []))


def write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    # 2.22.0: Windows refuses the swap while the GUI is reading the file (it reads it every second or so while the
    # editor is open, and the lines are now saved one by one): try again for a moment
    for k in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if k == 39:
                raise
            time.sleep(0.05)


class Lyrics:
    """One song's lyrics: the chart's lines, the video's vocals (16 kHz) and where each line was found."""

    def __init__(self, folder, video):
        self.folder, self.video = folder, video
        self.out = folder / "sync_preview" / "anchor_lyrics.json"
        self.words = chart_words(folder)
        self.lines = []
        if self.words:
            for (s, e) in vp.chart_phrases(folder):
                idx = [i for i, w in enumerate(self.words) if s - 0.05 <= w[0] < e + 0.05]
                if idx:
                    self.lines.append([round(s, 3), round(e, 3), idx[0], idx[-1]])
        self.res = {"v": 2, "source": vp.sig(video), "song": self.words, "lines": self.lines,
                    "vlines": [None] * len(self.lines), "mode": "est", "ear": None, "anchors": None,
                    "video_status": "pending", "busy": None, "rev": 0, "note": ""}
        try:
            old = json.loads(self.out.read_text(encoding="utf-8"))
            if old.get("v") == 2 and old.get("source") == self.res["source"] and old.get("lines") == self.lines:
                self.res.update({k: old[k] for k in ("vlines", "mode", "ear", "anchors", "rev", "props") if k in old})
        except (OSError, ValueError):
            pass
        self.audio = None
        self.items = None
        self.guesses = {}          # 3.9.0: line start -> best-guess delay (s) of the vocal lines left blank
        self.items_sig = False     # 2.15.1: the vocal_proposals.json the lines were placed from (False: not read)

    def props_sig(self):
        p = self.folder / "sync_preview" / "vocal_proposals.json"
        return vp.sig(p) if p.is_file() else None

    def save(self, **kw):
        self.res.update(kw)
        write_json(self.out, self.res)

    def progress(self, **kw):
        """2.22.0: a save for the editor's animations only: never stops the run"""
        try:
            self.save(**kw)
        except OSError:
            pass

    def prepare(self, anc):
        if self.audio is None:
            self.save(note="separating the video's vocals")
            vfile, _s, _d = vp.separate(self.folder, self.video, "htdemucs")
            self.audio = load16k(vfile)
        ps = self.props_sig()
        if ps != self.items_sig:       # 2.15.1: proposals made (again) since: read them again
            self.items, self.items_sig = None, ps
        if self.items is None:
            try:
                pj = json.loads((self.folder / "sync_preview" / "vocal_proposals.json").read_text(encoding="utf-8"))
                if pj.get("source") == vp.sig(self.video):
                    self.items = pj.get("items") or []
                    self.guesses = {round(g["t"], 1): g["delay_ms"] / 1000 for g in pj.get("blank") or []}
            except (OSError, ValueError):
                pass
        if self.items is None and not anc:
            self.save(note="finding the vocal lines in the video")
            self.items, _info = vp.propose_items(self.folder, self.video, "htdemucs", [], quiet=True)
            self.guesses = {round(g["t"], 1): g["delay_ms"] / 1000 for g in _info.get("blank") or []}
        self.items = self.items or []

    def estimate(self, anc, s):
        """Where the line at song time s is expected in the video (its delay, s): the anchors around it, or a
        vocal-line proposal right at it that agrees with them; with no anchors nearby, the proposals."""
        props = sorted(self.items, key=lambda x: x["t"])
        near = min(props, key=lambda x: abs(x["t"] - s)) if props else None
        if near is not None and abs(near["t"] - s) > 0.5:
            near = None
        if anc and anc[0][0] - 15 <= s <= anc[-1][0] + 15:
            ad = float(np.interp(s, [a[0] for a in anc], [a[1] for a in anc]))
            if min(abs(a[0] - s) for a in anc) <= 1.0 or near is None or abs(near["delay_ms"] / 1000 - ad) > 1.0:
                return ad
            return near["delay_ms"] / 1000
        if near is not None:
            return near["delay_ms"] / 1000
        if props:
            return float(np.interp(s, [x["t"] for x in props], [x["delay_ms"] / 1000 for x in props]))
        if anc:
            return float(np.interp(s, [a[0] for a in anc], [a[1] for a in anc]))
        return None

    def place(self, li, d):
        """3.9.0: align the line where it is expected; a vocal line left blank by the proposals (nothing fit well)
        whose expected window finds nothing (often outside the video) is tried once more at its best guess."""
        v = self.align_line(li, d) if d is not None else None
        g = self.guesses.get(round(self.lines[li][0], 1))
        if v is None and g is not None and (d is None or abs(g - d) > 0.05):
            v = self.align_line(li, g)
            if v:
                d = g
        return v, d

    def align_line(self, li, d):
        s, e, i0, i1 = self.lines[li]
        pw = self.words[i0:i1 + 1]
        a, b = max(0.0, s + d - PAD), e + d + PAD
        seg = self.audio[int(a * 16000):int(b * 16000)]
        if len(seg) < 1600:
            return None
        try:
            r = model().align(seg, " ".join(w[1] for w in pw), language="en", vad=False, verbose=None)
        except Exception:
            return None
        aw = [x for sg in r.segments for x in sg.words]
        ws = []
        for k in range(len(pw)):
            x = aw[k] if k < len(aw) else None
            if x is None or x.start is None:
                ws.append(None)
                continue
            st = a + float(x.start)
            ws.append([round(st, 3), round(a + float(x.end) if x.end is not None else st, 3),
                       round(float(x.probability or 0.0), 2)])
        ps = [w[2] for w in ws if w]
        if not ps:
            return None
        return {"d": round(d, 4), "w": ws, "p": round(float(np.mean(ps)), 2)}

    def by_ear(self):
        """Whisper writes down the whole video's vocals with no script; chart lines whose words turn up there
        (at least two, agreeing within EAR_SPREAD) get that place. Returns {line: delay s}."""
        self.save(note="listening to the whole video")
        r = model().transcribe(self.audio, language="en", vad=False, word_timestamps=True, verbose=None,
                               condition_on_previous_text=False)
        tw = [(float(x.start), norm_word(x.word)) for sg in r.segments for x in sg.words if x.start is not None]
        A = [norm_word(w[1]) for w in self.words]
        sm = difflib.SequenceMatcher(None, A, [t[1] for t in tw], autojunk=False)
        match = {}
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                match[blk.a + k] = tw[blk.b + k][0]
        ear = {}
        for li, (s, e, i0, i1) in enumerate(self.lines):
            offs = [match[i] - self.words[i][0] for i in range(i0, i1 + 1) if i in match and A[i]]
            if len(offs) >= 2 and max(offs) - min(offs) <= EAR_SPREAD:
                ear[str(li)] = round(float(np.median(offs)), 4)
        return ear

    def run(self, anc, rng=None, mode=None):
        if not self.lines:
            self.save(video_status="the chart has no lyrics", busy=None, rev=self.res["rev"] + 1, note="")
            return
        mode = mode or self.res.get("mode") or "est"
        # 2.15.1: a full run, not just the lines near an anchor, when the proposals changed since the last run
        full = rng is None or mode != self.res.get("mode") or (not self.res.get("props") and self.props_sig() is not None)
        self.save(video_status="pending", busy=[0, 1e9] if full else rng)
        self.prepare(anc)
        if mode == "ear" and self.res.get("ear") is None:
            self.res["ear"] = self.by_ear()
        ear = (self.res.get("ear") or {}) if mode == "ear" else {}
        todo = [li for li, (s, e, _a, _b) in enumerate(self.lines)
                if full or (e >= rng[0] - 0.5 and s <= rng[1] + 0.5)]
        if not full:
            todo = [li for li in todo if str(li) not in ear]        # lines found by ear do not depend on anchors
        self.save(note=f"placing {len(todo)} line(s)")
        vl = self.res["vlines"]
        for li in todo:
            if str(li) in ear:
                d, how = ear[str(li)], "ear"
            else:
                d, how = self.estimate(anc, self.lines[li][0]), "est"
            if d is not None:      # 2.22.0: the line being listened to now (the editor lights it)
                self.progress(cur=[li, round(self.lines[li][0], 3), round(self.lines[li][1], 3), round(d, 4)])
            v, d = self.place(li, d)
            if v:
                v["how"] = how
                v["est"] = round(d, 4)          # 2.22.0: where it was looked for (the editor glides from there)
            vl[li] = v
            self.progress(vlines=vl)            # 2.22.0: each line as soon as it is placed
        self.save(vlines=vl, mode=mode, anchors=[[round(t, 3), round(x, 4)] for t, x in anc], video_status="ok",
                  busy=None, cur=None, rev=self.res["rev"] + 1, note="", props=self.items_sig)


def do_lyrics(folder, video, mode="est"):
    """One full run (for testing): writes sync_preview/anchor_lyrics.json."""
    t0 = time.time()
    L = Lyrics(folder, video)
    L.run(read_anchors(folder, video), None, mode)
    placed = [w for v in L.res["vlines"] if v for w in v["w"] if w]
    sure = sum(1 for w in placed if w[2] >= MIN_P)
    print(f"Video lyrics: {len(placed)} of {len(L.words)} words placed ({sure} confidently), "
          f"{len(L.res.get('ear') or {})} line(s) by ear, in {time.time() - t0:.0f} s.", flush=True)
    print("RESULT:" + json.dumps({"song": len(L.words), "video": len(placed), "sure": sure}), flush=True)
    return 0


def serve():
    """The editor's live worker: one JSON command per line on stdin
    {"folder", "video", "anchors": [{t, delay_ms}] | null, "range": [t0, t1] | null, "mode": "est" | "ear" | null}.
    Keeps Whisper loaded between commands; quits on {"cmd": "quit"}, when stdin closes (the GUI went away) or after
    IDLE_S without work, which frees the graphics memory."""
    import threading
    import traceback
    state = {"last": time.time(), "busy": False}

    def idle():
        while True:
            time.sleep(10)
            if not state["busy"] and time.time() - state["last"] > IDLE_S:
                os._exit(0)
    threading.Thread(target=idle, daemon=True).start()
    cur = None
    for line in sys.stdin:
        try:
            cmd = json.loads(line)
        except ValueError:
            continue
        if cmd.get("cmd") == "quit":
            break
        if cmd.get("cmd") == "warm":           # 2.20.0: load Whisper while Demucs separates (the editor just opened)
            state["busy"] = True
            try:
                model()
            except Exception:
                traceback.print_exc()
            state["busy"] = False
            state["last"] = time.time()
            print("WARM", flush=True)
            continue
        state["busy"] = True
        try:
            folder, video = Path(cmd["folder"]), Path(cmd["video"])
            if cur is None or cur.folder != folder or cur.res["source"] != vp.sig(video):
                cur = Lyrics(folder, video)
            a = cmd.get("anchors")
            anc = (sorted((float(x["t"]), float(x["delay_ms"]) / 1000) for x in a) if a is not None
                   else read_anchors(folder, video))
            cur.run(anc, cmd.get("range"), cmd.get("mode"))
        except Exception as ex:
            traceback.print_exc()
            try:
                cur.save(video_status=f"failed: {ex}"[:200], busy=None, cur=None, rev=cur.res["rev"] + 1, note="")
            except Exception:
                pass
        state["busy"] = False
        state["last"] = time.time()
        print("DONE", flush=True)
    return 0


def cli(argv):
    """2.20.0: the command line, also called by gpu_worker.py: vocals | lyrics | ear <folder> <video>."""
    mode, folder, video = argv[0], Path(argv[1]), Path(argv[2])
    (folder / "sync_preview").mkdir(exist_ok=True)
    if mode == "vocals":
        return do_vocals(folder, video)
    return do_lyrics(folder, video, "ear" if mode == "ear" else "est")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("MIOPEN_LOG_LEVEL", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    if sys.argv[1] == "serve":
        sys.exit(serve())
    sys.exit(cli(sys.argv[1:4]))


