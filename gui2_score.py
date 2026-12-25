"""RhythmSync star scores .

The tool's check still stores its verdict words (Excellent / Good / Fair / Poor / Unverified) with the
count of sections that line up ("43/46") and the typical miss. This module is the ONE place that turns
them into what the GUI shows: 1 to 5 stars, 5 gold stars, "?" (Unverified), or the Anchored stamp.
The server adds the result to every song, summary and plan row as "score"; the page only draws it.

Stars:
  5 gold  Excellent, at least GOLD_SHARE of the sections lined up, typical miss at most GOLD_MISS_MS,
          and at least GOLD_MIN_COUNTED sections checked (so a short check can't get gold by luck)
  5       the rest of Excellent
  4       Good
  3       Fair
  2       Poor, at least half of the sections lined up
  1       Poor, under half (or Poor with no count saved)
  ?       Unverified (too few clear sections to judge)
Anchored: the song's current video and delay come from Repair with anchors; no stars or count at all.

Readiness keeps its old meaning: 4 stars and up (Good and Excellent) and Anchored are ready.
No hard-coded paths; nothing here reads or writes files except anchored_versions / mark_anchored.
"""
import json
import time
from pathlib import Path

__version__ = "1.0.0"

GOLD_SHARE = 0.97
GOLD_MISS_MS = 1.0
GOLD_MIN_COUNTED = 25
POOR_HALF = 0.5
ANCHORED_FILE = ".yarg_anchored.json"      # in the song folder, so it stays with the song

STARS = {"Excellent": 5, "Good": 4, "Fair": 3}


def windows_of(w):
    """'43/46', [43, 46] or (43, 46) -> (43, 46); anything else -> None."""
    try:
        if isinstance(w, str):
            a, b = w.split("/")
        else:
            a, b = w
        a, b = int(str(a).strip()), int(str(b).strip())
        return (a, b) if b > 0 else None
    except (TypeError, ValueError):
        return None


def score(verdict, windows=None, miss_ms=None, anchored=False):
    """The score shown for a check, or None when there is nothing to score (no check, no video)."""
    if anchored:
        return {"kind": "anchored", "stars": 0, "gold": False, "label": "Anchored", "rank": 55, "ready": True,
                "tip": "Lined up by you with anchors in the anchor editor: no score is shown"}
    if verdict == "Unverified":
        return {"kind": "unverified", "stars": 0, "gold": False, "label": "Unverified", "rank": 10, "ready": False,
                "tip": "Unverified: too few clear sections to judge, so it isn't a bad score"}
    w = windows_of(windows)
    share = (w[0] / w[1]) if w else None
    if verdict in STARS:
        n = STARS[verdict]
    elif verdict == "Poor":
        n = 2 if (share is not None and share >= POOR_HALF) else 1
    else:
        return None
    gold = bool(n == 5 and w and w[1] >= GOLD_MIN_COUNTED and share >= GOLD_SHARE
                and miss_ms is not None and float(miss_ms) <= GOLD_MISS_MS)
    label = "5 gold stars" if gold else ("1 star" if n == 1 else f"{n} stars")
    return {"kind": "stars", "stars": n, "gold": gold, "label": label, "rank": 70 if gold else n * 10 + 10,
            "ready": n >= 4, "tip": label + (f": {w[0]} of {w[1]} sections line up" if w else "")}


def of_check(chk, anchored=False):
    chk = chk or {}
    return score(chk.get("verdict"), chk.get("windows"), chk.get("miss_ms"), anchored)


def text(sc, windows=None):
    """Plain text for summaries and job lines: '4 stars 41/46', 'Anchored', 'Unverified', 'Not checked'."""
    if not sc:
        return "Not checked"
    if sc["kind"] != "stars":
        return sc["label"]
    w = windows_of(windows)
    return sc["label"] + (f" {w[0]}/{w[1]}" if w else "")


def word_text(verdict, windows=None, miss_ms=None, anchored=False):
    """Text for a stored verdict word (e.g. a job's before/after)."""
    if verdict in (None, "", "no delay"):
        return "Not checked" if not anchored else "Anchored"
    return text(score(verdict, windows, miss_ms, anchored), windows)


# ---- the Anchored stamp: which (video, delay) pairs came from Repair with anchors
def anchored_versions(folder):
    try:
        d = json.loads((Path(folder) / ANCHORED_FILE).read_text(encoding="utf-8"))
        return [v for v in d.get("versions", []) if isinstance(v, dict)]
    except (OSError, ValueError, AttributeError):
        return []


def _same(v, video, delay_ms):
    try:
        return (list(v.get("video") or []) == list(video or []) and video is not None
                and delay_ms is not None and abs(float(v.get("delay_ms")) - float(delay_ms)) < 0.5)
    except (TypeError, ValueError):
        return False


def is_anchored(folder, video, delay_ms):
    """True when the folder's current video (its [size, mtime]) and song.ini delay are one that
    Repair with anchors made (or 'Use it anyway' put in)."""
    return any(_same(v, video, delay_ms) for v in anchored_versions(folder))


def mark_anchored(folder, video, delay_ms, how="anchor repair"):
    if video is None or delay_ms is None:
        return False
    vs = [v for v in anchored_versions(folder) if not _same(v, video, delay_ms)]
    vs.append({"video": list(video), "delay_ms": float(delay_ms), "at": int(time.time()), "how": how})
    p = Path(folder) / ANCHORED_FILE
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"versions": vs[-20:]}, indent=1), encoding="utf-8")
    tmp.replace(p)
    return True
