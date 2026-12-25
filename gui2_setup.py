"""RhythmSync GUI: the setup page (/setup). It opens by itself at the first start and holds the Working folder and the
optional programs; the choices are kept by yarg_config.py."""
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import gui2_moves as mv
import yarg_config as cfg

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_FF = {}


def _ffmpeg():
    """(found, note): ffmpeg needs the AV1 encoder and Chromaprint, which small builds leave out."""
    exe = shutil.which("ffmpeg")
    if not exe or not shutil.which("ffprobe"):
        return False, "not found"
    if exe not in _FF:
        def run(what):
            try:
                return subprocess.run([exe, "-hide_banner", what], capture_output=True, text=True, timeout=20,
                                      stdin=subprocess.DEVNULL, creationflags=NO_WINDOW).stdout
            except (OSError, subprocess.SubprocessError):
                return ""
        miss = [n for n, ok in (("libsvtav1 (AV1)", "libsvtav1" in run("-encoders")),
                                ("Chromaprint", "chromaprint" in run("-muxers"))) if not ok]
        _FF[exe] = miss
    if _FF[exe]:
        return False, f"{exe} has no {' and no '.join(_FF[exe])}: use the full build from gyan.dev"
    return True, exe


def refresh_path():
    """Adds what Windows has in PATH now, so a program installed a moment ago is found without a restart."""
    if os.name != "nt":
        return
    import winreg
    have = os.environ.get("PATH", "").split(os.pathsep)
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                new = os.path.expandvars(str(winreg.QueryValueEx(k, "Path")[0])).split(os.pathsep)
        except OSError:
            continue
        have += [p for p in new if p and p not in have]
    os.environ["PATH"] = os.pathsep.join(have)


# the programs the setup page can install, each from its usual source: winget, or pip for yt-dlp
_WINGET = ["winget", "install", "-e", "--source", "winget", "--accept-source-agreements", "--accept-package-agreements",
           "--disable-interactivity", "--id"]
INSTALL = {"ffmpeg": _WINGET + ["Gyan.FFmpeg"], "deno": _WINGET + ["DenoLand.Deno"],
           "yt-dlp": [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-U", "yt-dlp[default]"]}
_JOBS = {}               # tool -> {"state": running | done | failed, "note"}
_JOBS_LOCK = threading.Lock()


def installing():
    return sum(j["state"] == "running" for j in list(_JOBS.values()))


def install(tool):
    """Installs one of INSTALL in the background; status() shows how it goes."""
    if tool not in INSTALL:
        raise ValueError("unknown program")
    cmd = INSTALL[tool]
    if cmd[0] == "winget" and not shutil.which("winget"):
        raise ValueError("winget is not on this PC. Install \"App Installer\" from the Microsoft Store first")
    with _JOBS_LOCK:
        if _JOBS.get(tool, {}).get("state") == "running":
            return
        _JOBS[tool] = {"state": "running", "note": ""}

    def run():
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=1800)
            ok, out = r.returncode == 0, [x.strip() for x in r.stdout.splitlines() if x.strip()]
        except (OSError, subprocess.SubprocessError) as e:
            ok, out = False, [str(e)]
        refresh_path()
        _FF.clear()
        _JOBS[tool] = {"state": "done" if ok else "failed", "note": "" if ok else (out or ["no reason given"])[-1][:200]}

    threading.Thread(target=run, daemon=True).start()


def status(app=None):
    c = cfg.load()
    vals = {k: c.get(k, "") for k in cfg.KEYS}
    if app is not None:
        vals["working"] = str(app.working)
    vals["video_type"] = cfg.video_type()
    vals["working"] = vals["working"] or str(Path.home() / "RhythmSync" / "Working")     # a suggestion, made on Save
    ok, note = _ffmpeg()
    yt, deno = shutil.which("yt-dlp"), shutil.which("deno") or shutil.which("node")
    sep = cfg.separation()
    tools = [{"name": "ffmpeg", "need": "required", "ok": ok, "note": note, "install": "" if ok else "ffmpeg", "from": "gyan.dev, through winget, under its own licence (GPL)"},
             {"name": "yt-dlp", "need": "needed to find and download videos", "ok": bool(yt),
              "note": yt or "not found", "install": "yt-dlp", "update": bool(yt),
              "from": "its Python package. Update it when YouTube downloads stop working"},
             {"name": "JavaScript runtime for yt-dlp", "need": "recommended: helps yt-dlp with YouTube", "ok": bool(deno),
              "note": deno or "not found, so some YouTube formats may be missing", "install": "" if deno else "deno",
              "from": "deno.com, through winget, under its own licence (MIT)"},
             {"name": "Vocal and drum separation", "need": "optional: extra help in the anchor editor. Most people don't need it", "ok": sep is not None,
              "note": f"{sep[0]} ({'processor' if sep[1] == 'cpu' else 'graphics card'})" if sep
              else f"Not installed. To add it, run {Path(__file__).with_name('setup_separation.bat')} (about 5 GB, best with a graphics card)"}]
    for t in tools:
        t["job"] = _JOBS.get({"JavaScript runtime for yt-dlp": "deno"}.get(t["name"], t["name"]), {"state": ""})
    return {"first": app is None, "values": vals, "tools": tools, "config": str(cfg.path())}


def check(b):
    """The page's values, checked and ready to save. Makes the Working folder; raises ValueError in plain words."""
    v = {k: str(b.get(k) or "").strip().strip('"') for k in cfg.KEYS if k in b}
    if v.get("game", "all") not in ("all", "yarg"):
        raise ValueError("choose your game")
    if v.get("video_type", "h264") not in cfg.VIDEO_TYPES:
        raise ValueError("choose a video type")
    if v.get("update_check", "on") not in ("on", "off"):
        raise ValueError("choose if RhythmSync looks for updates")
    if not v.get("working"):
        raise ValueError("Working folder: choose a folder")
    if not Path(v["working"]).is_absolute():
        raise ValueError("Working folder: give the full path, such as D:\\RhythmSync")
    if mv.is_song(Path(v["working"])):
        raise ValueError("Working folder: that is one song. Choose the folder that holds the song folders")
    for k, what in (("audacity_exe", "Audacity"), ("separation_python", "Separation Python")):
        if v.get(k) and not Path(v[k]).is_file():
            raise ValueError(f"{what}: {v[k]} does not exist")
    try:
        Path(v["working"]).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ValueError(f"Working folder: it can't be made ({e})")
    return v


def apply(app, values):
    """Puts saved values into the running GUI. Returns True when it has to be started again (another Working folder)."""
    app.apply_codec_setting()
    app.state.save()
    return Path(values["working"]).resolve() != app.working.resolve()
