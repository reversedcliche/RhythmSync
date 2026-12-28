"""GUI 2.14.0: the anchor editor's after-repair preview. Works out what Repair with anchors would build from the
anchors (which piece of the original video goes where, and where it cuts, pads, dissolves or changes speed) with
the tool's own functions, without encoding anything.

  python anchor_plan.py serve        (the GUI's live worker; one JSON command per line on stdin)
      {"folder": ..., "video": <original>, "anchors": [{t, delay_ms}]}  ->  sync_preview/anchor_plan.json
  python anchor_plan.py plan <folder> <original video>     (one plan from sync_anchors.json, for testing)

The slow parts are done once per song and kept: the dense measurement (sync_preview/anchor_plan_dense.npz, keyed
to the song's audio and the original), the camera cuts of the whole original (anchor_plan_shots.json) and the note
onsets (in memory). After that a plan takes about a second.
"""
import contextlib
import io
import json
import os
import sys
import threading
import time
import traceback
from argparse import Namespace
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import yarg_sync as y  # noqa: E402

IDLE_S = 900


def sig(p):
    s = Path(p).stat()
    return [s.st_size, int(s.st_mtime)]


def save_dense(path, key, dense):
    """The measurement as plain numbers and text. Song folders get shared, so nothing in one may be loaded in a
    way that can run code: no pickle, here or in load_dense."""
    envs = dense.get("_envs")
    arrays = {f"env{i}": np.asarray(e) for i, e in enumerate(envs)} if envs is not None else {}
    info = {"key": key, "dense": {k: v for k, v in dense.items() if k != "_envs"}, "envs": len(arrays)}
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        np.savez(fh, info=np.array(json.dumps(info, default=lambda v: v.item())), **arrays)
    os.replace(tmp, path)


DENSE_MAX = 20_000_000                  # samples per envelope: far more than any song (100 per second)


def load_dense(path, key):
    """What save_dense kept for this song and video, or None. Plain arrays only, and their sizes are checked."""
    try:
        with np.load(path, allow_pickle=False) as z:
            info = json.loads(str(z["info"]))
            if info["key"] != key:
                return None
            n = int(info["envs"])
            if n not in (0, 2) or set(z.files) != {"info"} | {f"env{i}" for i in range(n)}:
                return None
            envs = tuple(np.array(z[f"env{i}"]) for i in range(n))
            if any(e.ndim != 1 or e.dtype.kind != "f" or e.size > DENSE_MAX for e in envs):
                return None
            d = dict(info["dense"])
            for k in ("points", "trusted", "kept"):
                if k in d:
                    if not all(isinstance(x, list) and 2 <= len(x) <= 4 for x in d[k]):
                        return None
                    d[k] = [tuple(float(v) for v in x) for x in d[k]]
            d["second_opinion_levels"] = [float(x) for x in d.get("second_opinion_levels") or []]
            for k in ("song_len", "video_len", "offset_ms", "confidence", "threshold"):
                if k in d:
                    d[k] = float(d[k])
            d["_envs"] = envs or None
            return d
    except Exception:           # missing, damaged or not ours: it is measured again
        return None


def write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, path)


class Song:
    def __init__(self, folder, video):
        self.folder, self.video = Path(folder), Path(video)
        self.sp = self.folder / "sync_preview"
        self.sp.mkdir(exist_ok=True)
        self.out = self.sp / "anchor_plan.json"
        self.vsig = sig(self.video)
        self.dense = None
        self.shots = None
        self.onsets = {}
        self.rev = 0
        try:
            old = json.loads(self.out.read_text(encoding="utf-8"))
            if old.get("source") == self.vsig:
                self.rev = int(old.get("rev", 0))
        except (OSError, ValueError):
            pass

    def status(self, **kw):
        try:
            d = json.loads(self.out.read_text(encoding="utf-8"))
            if d.get("source") != self.vsig:
                d = {}
        except (OSError, ValueError):
            d = {}
        d.update(kw, source=self.vsig)
        write_json(self.out, d)

    def prepare(self):
        if self.dense is None:
            _f, song, _v = y.resolve_folder_song_video(Namespace(folder=str(self.folder), song=None, video=None))
            refs = [str(p) for p in (y.find_stems(self.folder) or [song])]
            key = {"video": self.vsig, "refs": [[r, sig(r)] for r in refs]}
            pk = self.sp / "anchor_plan_dense.npz"
            self.dense = load_dense(pk, key)
            if self.dense is None:
                self.status(busy=True, note="measuring the video against the song (once per song, about a minute)")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.dense = y._dense_measure_refs(self.folder, song, self.video)
                save_dense(pk, key, self.dense)
        if self.shots is None:
            sj = self.sp / "anchor_plan_shots.json"
            try:
                d = json.loads(sj.read_text(encoding="utf-8"))
                if d.get("source") == self.vsig and d.get("v") == 2:    # 1.27.11: with their scores
                    self.shots = d["shots"]
            except (OSError, ValueError, KeyError):
                pass
            if self.shots is None:
                self.status(busy=True, note="finding the camera cuts in the video (once per song)")
                self.shots = [list(x) for x in y._shot_scores(self.video, 0.0, float(self.dense["video_len"]) + 1.0,
                                                               min(y.ANCHOR_SHOT_SCENE, y.ANCHOR_EDIT_SCENE))]
                write_json(sj, {"source": self.vsig, "shots": self.shots, "v": 2})

    def plan(self, anchors):
        """anchors: sorted [(t, delay s)]. Returns the preview plan (pieces in song time)."""
        self.prepare()
        shots = self.shots
        real_shots, real_onsets = y._shot_changes, y._seg_onsets

        def shot_changes(_video, v0, v1, scene=None):
            sc = y.ANCHOR_SHOT_SCENE if scene is None else scene
            return [t for t, s in shots if max(0.0, v0) <= t <= v1 and s > sc]

        def seg_onsets(stems, video_path):
            k = (tuple(str(s) for s in stems), str(video_path))
            if k not in self.onsets:
                self.onsets[k] = real_onsets(stems, video_path)
            return self.onsets[k]
        y._shot_changes, y._seg_onsets = shot_changes, seg_onsets
        log = io.StringIO()
        try:
            with contextlib.redirect_stdout(log):
                if len(anchors) == 0:
                    return {"pieces": [], "notes": ["No anchors yet."], "constant": None}
                if max(o for _t, o in anchors) - min(o for _t, o in anchors) <= y.ANCHOR_TOL_S:
                    ms = sum(o for _t, o in anchors) / len(anchors)
                    return {"pieces": [], "constant": ms,
                            "notes": [f"All {len(anchors)} anchors agree: Repair with anchors only sets song.ini "
                                      f"to {ms * 1000:.0f} ms (no cuts)."]}
                dense2, notes = y._anchor_dense(self.dense, anchors)
                plan = dense2.pop("_anchor_plan")
                pieces = y.plan_pieces(plan, dense2)
                pieces = y._add_dissolves(self.video, pieces, dense2["video_len"])
                if hasattr(y, "_mark_slowmo"):
                    pieces = y._mark_slowmo(pieces, dense2.get("slowmo"))
        finally:
            y._shot_changes, y._seg_onsets = real_shots, real_onsets
        extra = [ln.strip() for ln in log.getvalue().splitlines() if "dissolve" in ln]
        clean = []
        for p in pieces:
            q = {k: (round(float(v), 4) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                 for k, v in p.items() if k in ("kind", "t0", "t1", "v0", "v1", "slope", "va", "sa", "vb", "sb", "blend")}
            clean.append(q)
        return {"pieces": clean, "notes": notes + extra, "constant": None,
                "song_len": float(dense2["song_len"]), "video_len": float(dense2["video_len"])}

    def run(self, anchors):
        self.status(busy=True, note="working out the repair")
        t0 = time.time()
        res = self.plan(anchors)
        self.rev += 1
        write_json(self.out, dict(res, source=self.vsig, rev=self.rev, busy=False, note="",
                                  anchors=[[round(t, 3), round(o, 4)] for t, o in anchors],
                                  seconds=round(time.time() - t0, 2), status="ok",
                                  tool=getattr(y, "__version__", None)))
        return res


def to_anchors(rows):
    return sorted((float(a["t"]), float(a["delay_ms"]) / 1000.0) for a in rows)


def serve():
    state = {"last": time.time(), "busy": False}

    def idle():
        while True:
            time.sleep(10)
            if not state["busy"] and time.time() - state["last"] > IDLE_S:
                os._exit(0)
    threading.Thread(target=idle, daemon=True).start()
    cur = None
    pending = None
    lines = iter(sys.stdin.readline, "")
    for line in lines:
        try:
            cmd = json.loads(line)
        except ValueError:
            continue
        if cmd.get("cmd") == "quit":
            break
        state["busy"] = True
        try:
            folder, video = Path(cmd["folder"]), Path(cmd["video"])
            if cur is None or cur.folder != folder or cur.vsig != sig(video):
                cur = Song(folder, video)
            cur.run(to_anchors(cmd.get("anchors") or []))
        except Exception as ex:
            traceback.print_exc()
            try:
                cur.rev += 1
                cur.status(busy=False, note="", status=f"failed: {ex}"[:200], rev=cur.rev)
            except Exception:
                pass
        state["busy"] = False
        state["last"] = time.time()
        print("DONE", flush=True)
    return pending or 0


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        sys.exit(serve())
    folder, video = Path(sys.argv[2]), Path(sys.argv[3])
    rows = json.loads((folder / "sync_anchors.json").read_text(encoding="utf-8"))["anchors"]
    t = time.time()
    s = Song(folder, video)
    r = s.run(to_anchors(rows))
    print(f"{len(r['pieces'])} pieces in {time.time() - t:.1f} s (first run includes measuring)")
    for n in r["notes"]:
        print("  " + n)
    for p in r["pieces"]:
        print("  ", p)
