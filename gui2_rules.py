"""RhythmSync GUI 2 - rules: why a song is stuck, wrong-video words
and search-result ranking.

Pure functions over data the GUI already has (the stored check, the
tool's measure cache, video_source.txt). No song files are changed here.
"""

import json
import re
from pathlib import Path

# Title words that usually mean the wrong video (agreed 2026-11-28).
# Whole-word matches, case-insensitive; a word that is part of the
# song's own name or artist does not count.
WRONG_WORDS = ["live", "lyric", "lyrics", "remix", "cover", "audio", "visualizer", "visualiser",
               "fan made", "fanmade", "reaction", "unofficial", "playthrough", "chart",
               "drum cam", "guitar cam", "fc", "100%", "rock band", "guitar hero", "expert"]


def _norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w%]+", " ", (s or "").lower())).strip()


def wrong_words(title, song_name="", artist=""):
    """The wrong-video words found in a video title (empty list = none)."""
    t = " " + _norm(title) + " "
    own = " " + _norm(song_name) + " " + _norm(artist) + " "
    found = []
    for w in WRONG_WORDS:
        ww = " " + _norm(w) + " "
        if ww in t and ww not in own:
            found.append(w)
    return found


def mmss(s):
    s = max(0, int(round(s or 0)))
    return f"{s // 60}:{s % 60:02d}"


def _cache_result(folder):
    try:
        return json.loads((Path(folder) / ".yarg_sync.json").read_text(encoding="utf-8")).get("result") or {}
    except (OSError, ValueError):
        return {}


def _source_title(folder):
    p = Path(folder) / "video_source.txt"
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("title:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def song_length(folder, check=None):
    d = (check or {}).get("dense") or {}
    if d.get("song_len_s"):
        return float(d["song_len_s"])
    r = _cache_result(folder)
    return float(r.get("song_len") or 0) or None


def fp_line(fp):
    """One line for the facts, e.g. 'different recording (15 % of parts match)'."""
    if not fp:
        return None
    if fp.get("verdict", "").startswith("n/a"):
        return fp["verdict"]
    return f"{fp['verdict']} ({int(round((fp.get('match_share') or 0) * 100))} % of parts match)"


def stuck_reason(folder, name_title, artist, check, sync_outcome, sync_note, steps, fp=None):
    """Free rule-based reason for a song Sync could not get to Good.
    fp: the audio fingerprint result (same / partly the same / different recording).
    Returns dict(reason, detail, tag, suggestion, listen[list of seconds], unclear bool)."""
    r = _stuck_reason(folder, name_title, artist, check, sync_outcome, sync_note, steps, fp)
    if fp and fp.get("verdict") == "same recording" and r.get("action") in ("listen", "ask") \
            and sync_outcome != "blocked" and r["reason"] != "Only part of the song is off":
        # the video plays the very same recording, so the timing really is off: repair/fix can work
        r.update({"reason": "Same recording, timing off",
                  "detail": "The video plays this exact recording, but some parts are early or late.",
                  "suggestion": "Watch the preview. If it looks off, press Repair, or line it up by hand in the anchor editor.",
                  "action": "listen", "unclear": False})
    return r


def _stuck_reason(folder, name_title, artist, check, sync_outcome, sync_note, steps, fp):
    cache = _cache_result(folder)
    title = _source_title(folder)
    words = wrong_words(title, name_title, artist)
    n_agree, n_points = cache.get("n_agree"), cache.get("n_points")
    slen, vlen = cache.get("song_len"), cache.get("video_len")
    diff = (vlen - slen) if (slen and vlen) else None
    v = (check or {}).get("verify_full") or {}
    rows = v.get("windows_detail") or []

    # 1. likely wrong video (never when the fingerprint says it is the same recording)
    few_agree = n_agree is not None and n_agree < 3
    big_len = diff is not None and abs(diff) > 15
    same_rec = bool(fp) and fp.get("verdict") == "same recording"
    if ((few_agree and big_len) or words) and not same_rec:
        bits = []
        if few_agree:
            bits.append(f"only {n_agree} of {n_points} measurements agree")
        if big_len:
            bits.append(f"video is {abs(diff):.0f} s {'longer' if diff > 0 else 'shorter'} than the song")
        if words:
            bits.append("title says " + ", ".join(f'"{w}"' for w in words))
        if fp and fp.get("verdict") in ("different recording", "partly the same"):
            bits.append("the video's audio is " + fp_line(fp))
        return {"reason": "Likely wrong video", "detail": "; ".join(bits),
                "tag": "refused" if sync_outcome == "blocked" else "rule",
                "suggestion": "Pick another video.", "action": "pick-video", "listen": [], "unclear": False}

    # 5. refused (no wrong-video signs)
    if sync_outcome == "blocked":
        return {"reason": "Sync could not set a delay", "detail": sync_note or "", "tag": "refused",
                "suggestion": "Pick another video, or line it up by hand in the anchor editor.", "action": "", "listen": [], "unclear": False}

    counted = len(rows)
    landed = [r for r in rows if r[3]]
    missed = [r for r in rows if not r[3]]

    # 1b. another performance or mix in the video (fingerprint): the onset check compares
    #     against a different take, so a low score does not mean the sync is bad
    if fp and fp.get("verdict") in ("different recording", "partly the same"):
        return {"reason": "Another performance or mix in the video",
                "detail": f"The video's sound isn't the same recording as the song ({fp_line(fp)}), so it can't be checked by measuring.",
                "tag": "rule", "suggestion": "Watch the preview and decide yourself. If it is off, try Repair by chords.", "action": "listen",
                "listen": _spread(rows, slen), "unclear": False}

    # 2. different performance: chords was tried and helped but not enough,
    #    or the curve has no straight line and no clean jumps
    chords_kept = any("chords" in str(s.get("step", "")).lower() and "kept" in str(s.get("result", ""))
                      for s in steps or [])
    if chords_kept:
        return {"reason": "Different performance", "detail": "It may be a live take or a new recording. Repair by chords "
                "helped, but not enough to be sure.", "tag": "rule",
                "suggestion": "Watch the preview and decide yourself.", "action": "listen",
                "listen": _spread(rows, slen), "unclear": False}

    # 3. only part of the song is off: most windows land, misses bunched
    if counted >= 8 and len(landed) / counted >= 0.6 and missed:
        run = _longest_run(rows)
        if run and len(run) >= 0.7 * len(missed):
            t0, t1 = run[0][0] - 7.5, run[-1][0] + 7.5
            avg = sum(abs(r[1]) for r in run) / len(run)
            return {"reason": "Only part of the song is off",
                    "detail": f"{mmss(t0)}–{mmss(t1)} is about {avg / 1000:.2f} s off. The rest lines up.",
                    "tag": "rule", "suggestion": f"Watch the preview at {mmss((t0 + t1) / 2)}. It is probably fine.",
                    "action": "listen", "listen": [(t0 + t1) / 2], "unclear": False}

    # 4. the check is being fussy: few windows could be judged, most land
    if counted and counted < 12 and len(landed) / counted >= 0.6:
        return {"reason": "Not enough to measure",
                "detail": f"Only {counted} parts of the song could be checked. {len(landed)} of them line up.",
                "tag": "rule", "suggestion": "Watch the preview at a few spots and decide yourself.", "action": "listen",
                "listen": _spread(rows, slen), "unclear": False}

    return {"reason": "Cause unclear", "detail": "The check didn't find one clear cause.",
            "tag": "rule", "suggestion": "Watch the preview. If it looks off, line it up by hand in the anchor editor.", "action": "ask",
            "listen": _spread(rows, slen), "unclear": True}


def _longest_run(rows):
    best, cur = [], []
    for r in rows:
        if not r[3]:
            cur.append(r)
            if len(cur) > len(best):
                best = list(cur)
        else:
            cur = []
    return best


def _spread(rows, slen):
    """Worst miss, start and end."""
    out = []
    if rows:
        worst = max(rows, key=lambda r: abs(r[1]))
        out.append(worst[0])
    if slen:
        out += [min(25.0, slen / 4), max(0.0, slen - 25)]
    return out


def ask_cap(n):
    """Auto-ask budget for a batch: 10 % of the songs, at least 3, at most 25."""
    return max(3, min(25, round(0.10 * n)))


# ------------------------------------------------------------------ search ranking

def rank_candidates(ranked, song_name, artist, song_len, rejected_urls, current_url):
    """Annotate the tool's ranked search results and re-order them: official
    music videos come first, wrong-word and rejected-before results go to
    the bottom; otherwise the tool's order."""
    out = []
    for i, c in enumerate(ranked or []):
        url = c.get("clean_url") or c.get("webpage_url") or ""
        dur = c.get("duration")
        words = wrong_words(c.get("title"), song_name, artist)
        item = dict(c)
        item["idx"] = i                                    # index the tool's --download expects
        item["wrong_words"] = words
        item["rejected"] = url in (rejected_urls or [])
        item["current"] = bool(current_url) and url == current_url
        item["len_diff_song"] = (dur - song_len) if (dur and song_len) else None
        item["other_song"] = c.get("tier_name") == "other-song"      # the tool says: a different song
        # an official music video always goes to the top, even when its length differs
        # from the YARG song (the length warning stays); lyric/live/fan uploads never count
        title = (c.get("title") or "").lower()
        item["official"] = not item["other_song"] and not words and (
            c.get("tier_name") == "official" or bool(re.search(r"\bofficial\s+(music\s+)?video\b", title)))
        bad = bool(words) or item["rejected"] or item["current"] or item["other_song"]
        if item["official"] and not item["rejected"] and not item["current"]:
            rank = 0
        elif bad:
            rank = 3
        else:
            rank = 2
        item["_key"] = (rank, i)
        out.append(item)
    out.sort(key=lambda x: x["_key"])
    for x in out:
        x.pop("_key", None)
    return out
# ---- 3.2.0: don't suggest again what was already tried on this video ---------------------------------------------
TRIED_NAMES = {"repair": "Repair", "fix": "Fix speed", "chords": "Repair by chords"}


def _mentions(text):
    t = text or ""
    out = set()
    if re.search(r"chords", t, re.I):
        out.add("chords")
    if re.search(r"\bRepair\b(?! by chords)", t):
        out.add("repair")
    if re.search(r"\bFix\b", t):
        out.add("fix")
    return out


def tried_line(tried):
    names = [TRIED_NAMES[a] for a in ("repair", "fix", "chords") if a in tried]
    if not names:
        return ""
    if len(names) == 1:
        return f"{names[0]} was already tried on this video and didn't settle it"
    both = "both " if len(names) == 2 else "all "
    return f"{', '.join(names[:-1])} and {names[-1]} were {both}tried on this video and didn't settle it"


def adjust_for_tried(r, tried):
    """A stuck reason whose suggestion names Repair / Fix speed / Repair by chords already tried on this video: say so
    and offer what's left (the anchor editor, another video, listening). Returns a new dict; r is not changed."""
    if not r or not tried:
        return r
    m = _mentions(r.get("suggestion"))
    done = m & set(tried)
    if not done:
        return r
    left = [TRIED_NAMES[a] for a in ("repair", "fix", "chords") if a in m and a not in tried]
    r = dict(r)
    sug = tried_line(set(tried))
    if left:
        sug += "; " + " or ".join(left) + " may still help"
    sug += "; line it up by hand in the anchor editor, pick another video, or judge by ear"
    r["suggestion"] = sug[0].upper() + sug[1:]
    r["tried"] = sorted(done)
    return r
