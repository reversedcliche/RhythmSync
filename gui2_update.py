"""RhythmSync GUI: updates. Looks at the project's GitHub releases (at most once a day, or with Check now), and when the
user presses Update: downloads the installer, checks it against the size and SHA-256 that GitHub gives, waits until no
job runs, and starts it. The installer closes RhythmSync, replaces the program and opens it again. Songs and settings
are kept elsewhere. Standard library only."""
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import yarg_config as cfg

REPO = "reversedcliche/RhythmSync"
PAGE = f"https://github.com/{REPO}/releases"
ASSET = "RhythmSync-Setup.exe"
DAY, WEEK = 86400, 7 * 86400
BREAKAWAY = 0x01000000                   # rhythmsync_app.py ends everything the server started, except this
# tests only: a stand-in for GitHub on this PC
_t = os.environ.get("RHYTHMSYNC_UPDATE_TEST", "")
TEST = _t if re.fullmatch(r"http://127\.0\.0\.1:\d+", _t) else ""
API = f"{TEST or 'https://api.github.com'}/repos/{REPO}/releases?per_page=30"
FILES = f"{TEST or 'https://github.com'}/{REPO}/releases/download/"


STEPS = ("alpha", "beta", "rc")          # the versions that come before a final one, in order


def number(v):
    """"1.0.0-beta.2" (or with a v in front) as numbers that sort: beta.2 < beta.10 < 1.0.0 < 1.0.1. None for
    anything else."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})(?:-(alpha|beta|rc)(?:\.(\d+))?)?", str(v or "").strip())
    if not m:
        return None
    n = [int(x) for x in m.group(1).split(".")]
    step = (STEPS.index(m.group(2)), int(m.group(3) or 0)) if m.group(2) else (len(STEPS), 0)
    return tuple(n + [0] * (4 - len(n))) + step


def is_beta(v):
    return number(v)[4] < len(STEPS)


def pick(releases, version):
    """The newest release for someone who has this version, or None. Betas are only for those who have a beta."""
    beta = is_beta(version)
    ok = [d for d in releases if not d.get("draft") and number(d.get("tag_name"))
          and (beta or not (d.get("prerelease") or is_beta(d["tag_name"])))]
    return max(ok, key=lambda d: number(d["tag_name"]), default=None)


def read_release(d):
    """What this program needs from GitHub's answer, checked. ValueError when the release can't be used."""
    v = str(d.get("tag_name") or "").lstrip("v")
    if number(v) is None:
        raise ValueError("the newest release has no version number")
    a = next((x for x in d.get("assets") or [] if x.get("name") == ASSET and x.get("state") == "uploaded"), None)
    if not a:
        raise ValueError("the newest release has no installer")
    sha = re.fullmatch(r"sha256:([0-9a-f]{64})", str(a.get("digest") or ""))
    size, url = a.get("size"), str(a.get("browser_download_url") or "")
    if not sha or not isinstance(size, int) or not 0 < size < 1 << 30 or not url.startswith(FILES):
        raise ValueError("the newest release's installer can't be checked")
    return {"version": v, "notes": str(d.get("body") or "").replace("\r\n", "\n").strip()[:4000], "url": url,
            "size": size, "sha256": sha.group(1)}


class Updater:
    def __init__(self, version, port, hold):
        """hold(True) keeps new jobs from starting, and returns False while something still runs; hold(False) ends it."""
        self.version, self.port, self.hold = version, port, hold
        self.dir = cfg.data_dir() / "update"
        self.file = cfg.data_dir() / "update.json"
        self.root = Path(__file__).resolve().parent.parent          # the installed folder, when it is one
        self.lock = threading.Lock()
        self.state, self.error, self.done = "idle", "", 0           # idle checking downloading waiting installing
        self.cancel = False
        try:
            self.saved = json.loads(self.file.read_text(encoding="utf-8"))
            if not isinstance(self.saved, dict):
                raise ValueError
        except (OSError, ValueError):
            self.saved = {}

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    @property
    def installed(self):
        return os.name == "nt" and (self.root / "unins000.exe").is_file() and \
            Path(sys.executable).resolve().parent == self.root / "python"

    def _save(self):
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.saved, indent=1), encoding="utf-8")
            os.replace(tmp, self.file)
        except OSError as e:
            print(f"update.json could not be saved: {e}")

    def newer(self):
        r = self.saved.get("release")
        n = number(r.get("version")) if isinstance(r, dict) else None
        return r if n and n > number(self.version) else None

    def status(self):
        r = self.newer()
        later = bool(r) and self.saved.get("later") == r["version"] and time.time() < self.saved.get("later_until", 0)
        return {"version": self.version, "installed": self.installed, "page": PAGE, "state": self.state,
                "error": self.error, "checked": self.saved.get("checked"), "later": later,
                "auto": cfg.get("update_check") != "off",
                "new": {"version": r["version"], "notes": r["notes"], "size": r["size"]} if r else None,
                "pct": round(100 * self.done / r["size"]) if r and self.state == "downloading" else None}

    # ---- looking
    def _loop(self):
        shutil.rmtree(self.dir, ignore_errors=True)                 # the installer of the last update
        time.sleep(3)
        while True:
            last = self.saved.get("tried", 0)
            if cfg.get("update_check") != "off" and not 0 <= time.time() - last < DAY and cfg.get("working"):
                self.check(quiet=True)
            time.sleep(600)

    def check(self, quiet=False):
        with self.lock:
            if self.state != "idle":
                return
            self.state, self.error = "checking", ""
        err, again = "", 0
        try:
            q = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json", "User-Agent": "RhythmSync"})
            with urllib.request.urlopen(q, timeout=20) as r:
                d = pick(json.loads(r.read(8 << 20)), self.version)
            if d is None:
                err = "There is no release to compare with yet"
            self.saved["release"] = read_release(d) if d else None
            self.saved["checked"] = int(time.time())
        except urllib.error.HTTPError as e:
            err = "There is no release to compare with yet" if e.code == 404 else \
                f"GitHub did not answer as expected ({e.code}). Try again later"
        except (OSError, http.client.HTTPException):                # also an answer that is cut off
            again = DAY - 3600                                      # offline: by itself again in an hour
            err = "GitHub could not be reached. Check the internet connection and try again"
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, TypeError):
            err = "GitHub's answer could not be read. Try again later"
        except Exception as e:
            err = f"It could not be checked: {e}"
        self.saved["tried"] = int(time.time()) - again
        self._save()
        self.error, self.state = "" if quiet else err, "idle"

    def later(self):
        r = self.newer()
        if r:
            self.saved.update(later=r["version"], later_until=int(time.time()) + WEEK)
            self._save()

    # ---- updating
    def update(self):
        r = self.newer()
        if not r:
            raise ValueError("RhythmSync is up to date")
        if not self.installed:
            raise ValueError("This copy was not installed with the installer: download the new version from GitHub")
        with self.lock:
            if self.state != "idle":
                raise ValueError("an update is already under way")
            self.state, self.error, self.done, self.cancel = "downloading", "", 0, False
        threading.Thread(target=self._update, args=(r,), daemon=True).start()

    def stop(self):
        self.cancel = True

    def _update(self, r):
        try:
            exe = self._download(r)
            self.state = "waiting"
            while not self.hold(True):
                if self.cancel:
                    raise InterruptedError
                time.sleep(1)
            self.state = "installing"
            time.sleep(2.5)                                         # the open pages see it and say so
            self._launch(exe)
            time.sleep(180)                                         # the installer ends this process long before
            raise ValueError("The installer did not finish. Close RhythmSync and download it from GitHub")
        except InterruptedError:
            self.error = ""
        except ValueError as e:
            self.error = str(e)
        except Exception as e:
            self.error = f"The update could not be downloaded or started ({getattr(e, 'strerror', None) or e}). Try again later"
        self.hold(False)
        self.state = "idle"

    def _download(self, r):
        self.dir.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.dir).free < r["size"] * 6:
            raise ValueError("There isn't enough free disk space for the update")
        part, exe = self.dir / (ASSET + ".part"), self.dir / ASSET
        h = hashlib.sha256()
        q = urllib.request.Request(r["url"], headers={"User-Agent": "RhythmSync"})
        try:
            with urllib.request.urlopen(q, timeout=30) as f, open(part, "wb") as out:
                while self.done <= r["size"]:
                    if self.cancel:
                        raise InterruptedError
                    x = f.read(1 << 18)
                    if not x:
                        break
                    out.write(x)
                    h.update(x)
                    self.done += len(x)
            if self.done != r["size"] or h.hexdigest() != r["sha256"]:
                raise ValueError("The download was damaged or cut off, so nothing was changed. Try again")
            os.replace(part, exe)
        finally:
            part.unlink(missing_ok=True)
        return exe

    def _launch(self, exe):
        cmd = [str(exe), "/VERYSILENT" if TEST else "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1",
               f"/PORT={self.port}", f"/DIR={self.root}", f"/LOG={cfg.data_dir() / 'update.log'}"]
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=BREAKAWAY, cwd=str(cfg.data_dir()))
