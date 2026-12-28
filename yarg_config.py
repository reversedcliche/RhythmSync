"""RhythmSync settings: the folders and optional programs each person chooses on the setup page.

Saved as config.json in %LOCALAPPDATA%\\RhythmSync (~/.config/rhythmsync elsewhere), or in the file named by the
YARG_SYNC_CONFIG environment variable. Standard library only: the separation scripts import it from their own Python.
"""
import json
import os
import re
import sys
import threading
from pathlib import Path


def data_dir():
    """Where settings, and downloaded models live."""
    env = os.environ.get("YARG_SYNC_CONFIG", "").strip()
    if env:
        return Path(env).resolve().parent
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "RhythmSync"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "rhythmsync"


HOME_NAME = "%USERPROFILE%" if os.name == "nt" else "~"      # how the pages show the user's own folder


def _home_re():
    homes = {str(Path.home()), os.environ.get("USERPROFILE") or str(Path.home())}
    homes = sorted((h.rstrip("\\/") for h in homes if len(h.rstrip("\\/")) > 3), key=len, reverse=True)
    if not homes:
        return None
    sep = r"[\\/]+"
    return re.compile("(?:" + "|".join(sep.join(re.escape(x) for x in re.split(sep, h)) for h in homes) +
                      r")(?![\w.-])", re.I if os.name == "nt" else 0)


HOME_RE = _home_re()


def hide_home(x):
    """x (text, or lists and dicts of it) with the user's own folder shown as %USERPROFILE%: its real path holds the
    Windows account's name, which is often the person's own name and ends up in screenshots and videos."""
    if isinstance(x, str):
        return HOME_RE.sub(lambda m: HOME_NAME, x) if HOME_RE else x
    if isinstance(x, dict):
        return {hide_home(k): hide_home(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [hide_home(v) for v in x]
    return x


def show_home(x):
    """The other way round, for what a page sends back."""
    if isinstance(x, str):
        s = x.lstrip(' "')
        if s[:len(HOME_NAME)].upper() == HOME_NAME and s[len(HOME_NAME):len(HOME_NAME) + 1] in ("", "\\", "/", '"'):
            return x[:len(x) - len(s)] + str(Path.home()) + s[len(HOME_NAME):]
        return x
    if isinstance(x, dict):
        return {k: show_home(v) for k, v in x.items()}
    if isinstance(x, list):
        return [show_home(v) for v in x]
    return x


def path():
    env = os.environ.get("YARG_SYNC_CONFIG", "").strip()
    return Path(env) if env else data_dir() / "config.json"


# every setting is text; "" = not set (the feature that needs it stays off)
KEYS = ("game", "video_type", "working", "art_cache", "audacity_exe", "separation_python", "separation_device", "models_dir",
        "update_check", "separation_setup")


def load():
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in d.items() if k in KEYS and v} if isinstance(d, dict) else {}


_SAVING = threading.Lock()


def save(values):
    """Changes the given settings and keeps the others ("" clears one)."""
    with _SAVING:
        return _save(values)


def _save(values):
    d = load()
    for k, v in values.items():
        if k not in KEYS:
            raise ValueError(f"unknown setting {k}")
        d[k] = str(v or "").strip()
    d = {k: v for k, v in d.items() if v}
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return d


def get(key, default=""):
    v = load().get(key)
    if v:
        return v
    if key == "models_dir":
        return str(data_dir() / "models")
    return default


def yarg_only():
    """True when the songs are only for YARG: delays get decimals. Otherwise the files also suit Clone Hero
    (delays are whole milliseconds to be safe)."""
    return get("game") == "yarg"


VIDEO_TYPES = {"h264": "H.264", "h265": "H.265", "av1": "AV1"}


def video_type():
    """The type new and repaired videos get. Not chosen yet: AV1 for YARG only, else H.264 (Clone Hero's wiki
    lists H.264 for .mp4, not H.265 or AV1)."""
    v = get("video_type")
    return v if v in VIDEO_TYPES else ("av1" if yarg_only() else "h264")


def separation():
    """(python, "gpu" | "cpu") of the optional vocal/drum separation set-up, or None when it is not installed."""
    py = get("separation_python")
    if not py or not Path(py).is_file():
        return None
    return Path(py), ("cpu" if get("separation_device") == "cpu" else "gpu")


def separation_env(device=None):
    """Environment for the separation Python: which graphics card PyTorch may use ("cpu" none, "gpu" any, "gpu1" the
    second one)."""
    d = device or get("separation_device")
    n = "-1" if d == "cpu" else d[3:] if d[:3] == "gpu" else ""
    return {"CUDA_VISIBLE_DEVICES": n, "HIP_VISIBLE_DEVICES": n} if n else {}


if __name__ == "__main__":
    # used by the installer:  python yarg_config.py separation_setup on
    a = sys.argv[1:]
    if len(a) % 2 or not a:
        sys.exit("usage: python yarg_config.py <setting> <value> [<setting> <value> ...]")
    save(dict(zip(a[::2], a[1::2])))
    print(f"Saved in {path()}")
