"""RhythmSync GUI: sets up vocal and drum separation (Demucs) and lyrics (Whisper) for the anchor editor, in the
background. Finds the graphics card, downloads a Python of its own with the PyTorch that fits the card, installs it
beside the settings, tries it with a short separation, and only then puts it in the settings. A download goes on where it
stopped. The files, with size and SHA-256, are in separation_files.json (packaging/separation_lock.py). Standard library
only."""
import errno
import hashlib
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
import zipfile
from pathlib import Path

import yarg_config as cfg

HERE = Path(__file__).resolve().parent
NO_WINDOW, LOW = (0x08000000, 0x00004000) if os.name == "nt" else (0, 0)
WAIT = 600                               # offline: tries again after this many seconds
SPARE = 1 << 30
# tests only: a stand-in for the download sites on this PC, and a made-up card or free space
_t = os.environ.get("RHYTHMSYNC_SEPARATION_TEST", "")
TEST = json.loads(_t) if _t.startswith("{") else {}

# AMD cards by PCI device id. AMD's PyTorch for Windows covers these; other AMD cards use the processor.
AMD = {"gfx1030": "73a1 73a2 73a3 73a5 73ab 73ae 73af 73bf",
       "gfx1100": "7448 7449 744a 744b 744c 745e", "gfx1101": "7460 7461 7470 747e",
       "gfx1102": "73f0 7480 7481 7483 7487 7489 748b 7499 749f",
       "gfx1200": "7590", "gfx1201": "7550 7551", "gfx1150": "150e", "gfx1151": "1586", "gfx1152": "1114"}
AMD = {i: g for g, ids in AMD.items() for i in ids.split()}


def kind_of(vendor, device, build):
    """(rank, kind) of a graphics card; the lowest rank is used. None = PyTorch can't use it."""
    d = int(device, 16)
    if vendor == "10de":
        if d >= 0x1E00:                                  # Turing (RTX 20, GTX 16) and newer
            return 0, "nvidia"
        if 0x1340 <= d:                                  # Maxwell, Pascal, Volta (GTX 750 to 10)
            return 2, "nvidia-old"
    if vendor == "1002" and build >= 22000 and device in AMD:      # AMD supports Windows 11 only
        g = AMD[device]
        return (3 if g.startswith("gfx115") else 1), "amd-" + g
    return None


def cards():
    """The graphics cards in this PC: [{"name", "vendor", "device"}]. Asks Windows, without showing a window."""
    if "cards" in TEST:
        return TEST["cards"]
    if os.name != "nt":
        return []
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / r"System32\WindowsPowerShell\v1.0\powershell.exe"
    q = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_VideoController | "
         "ForEach-Object { \"$($_.PNPDeviceID)|$($_.Name)\" }")
    try:
        out = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", q], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines():
        m = re.match(r"PCI\\VEN_([0-9A-F]{4})&DEV_([0-9A-F]{4})[^|]*\|(.*)", line.strip(), re.I)
        if m:
            found.append({"vendor": m[1].lower(), "device": m[2].lower(), "name": m[3].strip()})
    return found


def choose():
    """{"kind", "card"}: what to install. kind "cpu" when no card can be used; card is its name, or the name of the
    main card that can't."""
    build = TEST.get("build") or (sys.getwindowsversion().build if os.name == "nt" else 0)
    cs = cards()
    fit = sorted(((k, c["name"]) for c in cs if (k := kind_of(c["vendor"], c["device"], build))), key=lambda x: x[0][0])
    if fit:
        return {"kind": fit[0][0][1], "card": fit[0][1]}
    return {"kind": "cpu", "card": cs[0]["name"] if cs else ""}


class Stopped(Exception):
    pass


class Offline(Exception):
    pass


class Separation:
    def __init__(self, release=None):
        """release() ends the programs that use the separation Python (before files are removed)."""
        self.release = release or (lambda: None)
        self.dir = cfg.data_dir()
        self.files = self.dir / "separation-files"
        self.file = self.dir / "separation.json"
        self.log = self.dir / "separation.log"
        self.lock = threading.RLock()
        self.stage, self.error = "", ""               # stage: "" | downloading | waiting | installing | testing | removing
        self.done = self.total = 0
        self.part = 0                                 # percent of the installing stage
        self.cancel, self.wake = threading.Event(), threading.Event()
        self.proc, self.pick, self.closing = None, None, False
        self.guard = None
        try:
            self.saved = json.loads(self.file.read_text(encoding="utf-8"))
            if not isinstance(self.saved, dict):
                raise ValueError
        except (OSError, ValueError):
            self.saved = {}
        try:
            self.table = json.loads((HERE / "separation_files.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.table = None

    @property
    def possible(self):
        return os.name == "nt" and sys.maxsize > 1 << 32 and self.table is not None

    def start(self):
        """At program start: finds the card, and goes on with the set-up when it was chosen and is not finished."""
        if self.possible:
            threading.Thread(target=self._first, daemon=True).start()
        return self

    def _first(self):
        self._look()
        if cfg.get("separation_setup") == "on" and cfg.separation() is None:
            try:
                self.begin()
                return
            except ValueError:
                pass
        with self.lock:
            if not self.stage and self._own():
                self._sweep()
                self._free()

    def _look(self):
        if self.pick is None:
            self.pick = choose()
        return self.pick

    def _save(self, **k):
        self.saved.update(k)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.saved, indent=1), encoding="utf-8")
            os.replace(tmp, self.file)
        except OSError as e:
            print(f"separation.json could not be saved: {e}")

    # ---- one RhythmSync at a time (another copy may use the same settings)
    def _own(self):
        if self.guard:
            return True
        import msvcrt
        self.dir.mkdir(parents=True, exist_ok=True)
        f = open(self.dir / "separation.lock", "a+")
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            return False
        self.guard = f
        return True

    def _free(self):
        if self.guard:
            self.guard.close()
            self.guard = None

    def _ours(self, py):
        """The folder of a separation Python that RhythmSync made, else None."""
        try:
            top = Path(py).resolve().relative_to(self.dir.resolve()).parts[0]
        except (ValueError, IndexError, OSError):
            return None
        return self.dir / top if re.fullmatch(r"separation(-\d+)?", top) else None

    def _sweep(self):
        """Removes the separation folders that are not used any more."""
        now = cfg.get("separation_python")
        keep = self._ours(now) if now else None
        old = [self.dir / n for n in self.saved.get("old", []) if re.fullmatch(r"separation(-\d+)?(\.old)?", str(n))]
        for d in {*old, *self.dir.glob("separation-*")}:
            if d == keep or not d.is_dir() or not (d in old or re.fullmatch(r"separation-\d+(\.old)?", d.name)):
                continue
            try:                                      # renamed first: a folder that is in use stays whole
                if d.suffix != ".old":
                    d = d.rename(d.with_name(d.name + ".old"))
            except OSError:
                continue
            shutil.rmtree(d, ignore_errors=True)
        self._save(old=[d.name for d in old if d.exists() and d != keep])

    # ---- what the pages show
    def status(self):
        sep, pick = cfg.separation(), self.pick
        r = {"possible": self.possible, "stage": self.stage, "error": self.error, "ready": sep is not None,
             "device": sep[1] if sep else "", "ours": bool(sep and self._ours(sep[0])),
             "card": pick["card"] if pick else None, "kind": pick["kind"] if pick else None,
             "name": self.saved.get("name", "") if sep and self.saved.get("python") == str(sep[0]) else "",
             "why": self.saved.get("why", "") if sep and self.saved.get("python") == str(sep[0]) else "",
             "done": self.done, "total": self.total, "part": self.part, "size": 0, "disk": 0, "begun": self.files.is_dir()}
        if self.possible and pick:
            k = pick["kind"]
            r["size"] = sum(self.table["files"][f][1] for f in self._names(k))
            r["disk"] = self.table["unpacked"][k] + self.table["files"][self.table["lyrics_model"]][1]
        # the processor is used although a card could be: offered, never done by itself
        r["better"] = bool(sep and sep[1] == "cpu" and pick and pick["kind"] != "cpu" and self.possible and not r["why"])
        r["pct"] = round(100 * self.done / self.total) if self.stage == "downloading" and self.total else \
            self.part if self.stage == "installing" else None
        return r

    def _names(self, kind):
        t = self.table
        return [t["python"], *sorted(t["kinds"][kind], key=lambda f: t["files"][f][1]), t["lyrics_model"]]

    # ---- the buttons
    def begin(self):
        if not self.possible:
            raise ValueError("This needs 64-bit Windows")
        with self.lock:
            if self.stage == "waiting":
                self.wake.set()
                return
            self._take("downloading")
            cfg.save({"separation_setup": "on"})
        threading.Thread(target=self._run, args=(self._set_up,), daemon=True).start()

    def retest(self):
        sep = cfg.separation()
        if sep is None or not self._ours(sep[0]) or self.saved.get("python") != str(sep[0]):
            raise ValueError("Set up separation first")
        with self.lock:
            self._take("testing")
        threading.Thread(target=self._run, args=(lambda: self._try(sep[0].parent, self.saved.get("kind", "cpu")),),
                         daemon=True).start()

    def stop(self):
        """The Stop button: it does not go on by itself at the next start, but keeps what is downloaded."""
        cfg.save({"separation_setup": "off"})
        self._end()

    def remove(self):
        if self.stage:
            raise ValueError("Press Stop first")
        with self.lock:
            self._take("removing")

        def go():
            now = cfg.get("separation_python")
            d = self._ours(now) if now else None
            cfg.save({"separation_setup": "off", **({"separation_python": "", "separation_device": ""} if d else {})})
            self.release()
            self._save(old=[*self.saved.get("old", []), *([d.name] if d else [])], python="", why="", name="")
            self._sweep()
            shutil.rmtree(self.files, ignore_errors=True)
            shutil.rmtree(Path(cfg.get("models_dir")) / "whisper", ignore_errors=True)
        threading.Thread(target=self._run, args=(go,), daemon=True).start()

    def close(self):
        """The program ends: an unfinished set-up goes on at the next start."""
        self.closing = True
        self._end()

    def _take(self, stage):
        if self.stage:
            raise ValueError("Separation is being set up already")
        if not self._own():
            raise ValueError("Another RhythmSync is setting up separation")
        self.stage, self.error, self.done, self.total, self.part = stage, "", 0, 0, 0
        self.cancel.clear()
        self.wake.clear()

    def _end(self):
        self.cancel.set()
        self.wake.set()
        p = self.proc
        if p and p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, stdin=subprocess.DEVNULL,
                           creationflags=NO_WINDOW)

    # ---- the work
    def _run(self, work):
        err = ""
        try:
            while True:
                try:
                    work()
                    break
                except Offline:
                    self.stage = "waiting"
                    self.wake.clear()
                    self.wake.wait(TEST.get("wait", WAIT))
                    self._go_on()
                    self.stage = "downloading"
        except Stopped:
            pass
        except ValueError as e:
            err = str(e)
        except OSError as e:
            err = ("There isn't enough free disk space" if e.errno == errno.ENOSPC or getattr(e, "winerror", 0) == 112
                   else f"It could not be set up ({e.strerror or e})")
        except Exception as e:   # noqa: BLE001
            err = f"It could not be set up ({type(e).__name__}: {e})"
        if err:
            print(f"Separation: {err}", flush=True)
        with self.lock:
            self.proc = None
            self.error, self.stage = err, ""
            if not self.closing:
                self._free()

    def _go_on(self):
        if self.cancel.is_set():
            raise Stopped

    def _set_up(self):
        kind = self._look()["kind"]
        names = self._names(kind)
        self.files.mkdir(parents=True, exist_ok=True)
        for f in self.files.iterdir():                # left from another card or an older list
            if f.name.removesuffix(".part") not in names:
                f.unlink(missing_ok=True)
        self._sweep()
        model = Path(cfg.get("models_dir")) / "whisper" / self.table["lyrics_model"]
        want = {f: self.table["files"][f][1] for f in names}
        if model.is_file() and model.stat().st_size == want[model.name]:
            names.remove(model.name)                  # it is there already
        self.total = sum(want[f] for f in names)
        have = sum(p.stat().st_size for f in names for p in (self.files / f, self.files / (f + ".part")) if p.is_file())
        need = self.total - have + self.table["unpacked"][kind] + SPARE
        free = TEST.get("free", shutil.disk_usage(self.dir).free)
        if free < need:
            raise ValueError(f"There isn't enough free disk space on drive {self.dir.drive.rstrip(':')}. "
                             f"It needs about {need / 1e9:.0f} GB, and {free / 1e9:.1f} GB is free. "
                             "Make room, then try again")
        for f in names:
            self._download(f)
        # a new folder every time, so a separation that works stays until the new one does
        self.stage = "installing"
        n = 1
        while any((self.dir / f"separation-{n}{x}").exists() for x in ("", ".old")):
            n += 1
        env = self.dir / f"separation-{n}"
        env.mkdir()
        try:
            self._install(env, kind)
            if model.name in names:
                model.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(self.files / model.name, model)
            self._try(env, kind)
        except BaseException:
            if cfg.get("separation_python") != str(env / "python.exe"):
                shutil.rmtree(env, ignore_errors=True)
            raise
        shutil.rmtree(self.files, ignore_errors=True)

    def _download(self, name):
        url, size, sha = self.table["files"][name]
        if "url" in TEST:
            url = f"{TEST['url']}/{name}"
        out, part = self.files / name, self.files / (name + ".part")
        if out.is_file() and out.stat().st_size == size:
            self.done += size
            return
        base, bad, tries = self.done, 0, 0
        while True:
            h, at = hashlib.sha256(), 0
            if part.is_file():
                with open(part, "rb") as f:
                    while x := f.read(1 << 20):
                        self._go_on()
                        h.update(x)
                        at += len(x)
            if at > size:
                part.unlink()
                continue
            self.done = base + at
            try:
                if at < size:
                    q = urllib.request.Request(url, headers={"User-Agent": "RhythmSync", **({"Range": f"bytes={at}-"} if at else {})})
                    with urllib.request.urlopen(q, timeout=30) as r:
                        if at and r.status != 206:                  # the server starts again from the beginning
                            h, at = hashlib.sha256(), 0
                        with open(part, "ab" if at else "wb") as f:
                            while at < size:
                                self._go_on()
                                x = r.read(1 << 18)
                                if not x:
                                    raise TimeoutError
                                f.write(x)
                                h.update(x)
                                at += len(x)
                                self.done = base + at
                                tries = 0
            except urllib.error.HTTPError as e:
                e.close()
                if e.code in (403, 404, 410):
                    raise ValueError(f"{name} is no longer offered for download. Look for a newer RhythmSync, then try again") from None
                if e.code == 416:
                    part.unlink(missing_ok=True)
                tries = self._again(tries)
                continue
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if isinstance(getattr(e, "reason", None), OSError) and getattr(e.reason, "errno", 0) == errno.ENOSPC:
                    raise e.reason from None
                tries = self._again(tries)
                continue
            except OSError as e:                                    # a cut connection has many names; a disk problem has two
                if e.errno in (errno.ENOSPC, errno.EACCES) or getattr(e, "winerror", 0) in (5, 32, 112):
                    raise
                tries = self._again(tries)
                continue
            if at != size or h.hexdigest() != sha:
                part.unlink(missing_ok=True)
                bad += 1
                if bad >= 3:
                    raise ValueError(f"{name} arrived damaged three times, so nothing was changed. Try again later")
                continue
            os.replace(part, out)
            self.done = base + size
            return

    def _again(self, tries):
        """After a cut connection: a short wait, then once more; Offline after five in a row."""
        self._go_on()
        if tries >= 5:
            raise Offline
        if self.cancel.wait(TEST.get("pause", 2 + 4 * tries)):
            raise Stopped
        return tries + 1

    def _call(self, args, cwd, timeout, extra=None):
        """Runs a step without a window, its output in separation.log. Returns (exit code, output)."""
        self._go_on()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PIP_", "PYTHON"))}
        env.update(PYTHONNOUSERSITE="1", PYTHONIOENCODING="utf-8", PIP_CONFIG_FILE="nul", PIP_DISABLE_PIP_VERSION_CHECK="1",
                   PIP_NO_INPUT="1", MIOPEN_LOG_LEVEL="1", HF_HUB_DISABLE_PROGRESS_BARS="1", **(extra or {}))
        if os.environ.get("YARG_SYNC_CONFIG"):
            env["YARG_SYNC_CONFIG"] = os.environ["YARG_SYNC_CONFIG"]
        with open(self.log, "a", encoding="utf-8") as f:
            f.write(f"\n{time.strftime('%Y-%m-%d %H:%M:%S')}  {' '.join(map(str, args))[:300]}\n")
            f.flush()
            at = f.tell()
            self.proc = subprocess.Popen([str(a) for a in args], stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                         cwd=str(cwd), env=env, creationflags=NO_WINDOW | LOW)
        end = time.time() + timeout
        while self.proc.poll() is None:
            if self.cancel.wait(0.5) or time.time() > end:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True,
                               stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
                self.proc.wait(20)
                break
            if self.stage == "installing":
                self.part = min(99, 100 * len(list(self._site.glob("*.dist-info"))) // max(1, self._count))
        self._go_on()
        with open(self.log, "rb") as f:
            f.seek(at)
            return self.proc.returncode, f.read().decode("utf-8", "replace")

    def _install(self, env, kind):
        t = self.table
        with zipfile.ZipFile(self.files / t["python"]) as z:
            z.extractall(env)
        for p in env.glob("python*._pth"):            # without it this Python finds its packages as usual
            p.unlink()
        py = env / "python.exe"
        self._site, self._count = env / "Lib" / "site-packages", len(t["kinds"][kind])
        self._site.mkdir(parents=True)
        shutil.copyfile(HERE / "python_paths.py", self._site / "sitecustomize.py")
        names = t["kinds"][kind]
        first = [f for f in names if re.match(r"(setuptools|wheel|msvc_runtime|packaging)-", f)]
        pip = next(f for f in names if f.startswith("pip-"))
        opts = ["install", "--no-index", "--no-deps", "--no-cache-dir", "--no-warn-script-location"]
        # pip runs from its own file and is not installed itself
        for args in ([py, f"{pip}/pip", *opts, *first],
                     [py, f"{pip}/pip", *opts, "--no-build-isolation", *(f for f in names if f not in first and f != pip)]):
            rc, out = self._call(args, self.files, 3600)
            if rc:
                if "No space left" in out or "WinError 112" in out:
                    raise ValueError("There isn't enough free disk space")
                last = next((x.strip() for x in reversed(out.splitlines()) if "rror" in x), "no reason given")
                raise ValueError(f"It could not be installed: {last[:200]}. Details are in {self.log}")

    def _try(self, env, kind):
        """A short real separation on the card, else on the processor; what works goes into the settings."""
        self.stage = "testing"
        py, test = env / "python.exe", HERE / "separation_test.py"

        def run(what, extra=None, timeout=1200):
            rc, out = self._call([py, "-u", test, what], env, timeout, extra)
            line = next((x for x in reversed(out.splitlines()) if x.startswith("RESULT ")), "")
            try:
                return json.loads(line[7:])
            except ValueError:
                return {"ok": False, "error": f"The test stopped early (code {rc})"}

        for k in range(4):
            m = run("models")
            if m["ok"]:
                break
            if k == 3:
                raise ValueError(f"The separation model could not be downloaded or opened: {m['error']}")
            self.cancel.wait(10)
        device, why, name = "", "", ""
        if kind != "cpu":
            seen = run("list").get("cards") or [""]
            card = self._look()["card"]               # the one inside the processor may come first
            for n in sorted(range(len(seen)), key=lambda i: seen[i] != card)[:3]:
                r = run("gpu", {"CUDA_VISIBLE_DEVICES": str(n), "HIP_VISIBLE_DEVICES": str(n)})
                if r["ok"]:
                    device, name, why = f"gpu{n}" if n else "gpu", r["name"], ""
                    break
                why = why or r["error"]
        if not device:
            r = run("cpu", cfg.separation_env("cpu"))
            if not r["ok"]:
                raise ValueError(f"The test did not work: {r['error']}. Details are in {self.log}")
            device = "cpu"
        self._go_on()
        old = cfg.get("separation_python")
        before = self._ours(old) if old else None
        self.release()
        if before and before != env:
            self._save(old=[*self.saved.get("old", []), before.name])
        self._save(python=str(py), kind=kind, name=name, why=why)
        cfg.save({"separation_python": str(py), "separation_device": device})
        self._sweep()
