"""Makes separation_files.json: the exact files (address, size, SHA-256) that gui2_separation.py downloads for vocal and
drum separation, for each kind of graphics card. Run it with Python 3.13 on 64-bit Windows to take newer versions, then
test before committing:   py -3.13 packaging/separation_lock.py
Nothing is installed; pip only works out which files belong together."""
import functools
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPI, TORCH, AMD = "https://pypi.org/simple/", "https://download.pytorch.org/whl/", "https://stable.repo.amd.com/rocm/whl-next/"
PYTHON = "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
WHISPER = ("https://openaipublic.azureedge.net/main/whisper/models/"
           "d7440d1dc186f76616474e0ff0b3b6b879abc9d1a4926b7adfa41db2d497ab4f/medium.en.pt")
ROCM, AMD_TORCH, AMD_AUDIO = "10.2.0", "2.15.0", "2.11.1"
AMD_CARDS = ("gfx1030", "gfx1100", "gfx1101", "gfx1102", "gfx1150", "gfx1151", "gfx1152", "gfx1200", "gfx1201")
KINDS = {"cpu": (TORCH + "cpu", ["torch==2.16.0+cpu", "torchaudio==2.11.1+cpu"]),
         "nvidia": (TORCH + "cu132", ["torch==2.16.0+cu132", "torchaudio==2.11.1+cu132"]),
         "nvidia-old": (TORCH + "cu126", ["torch==2.14.1+cu126", "torchaudio==2.11.0+cu126"])}
for _g in AMD_CARDS:
    KINDS["amd-" + _g] = (AMD, [f"torch[device-{_g}]=={AMD_TORCH}+rocm{ROCM}", f"torchaudio=={AMD_AUDIO}+rocm{ROCM}"])
HOSTS = ("pypi.nvidia.com", "files.pythonhosted.org", "download.pytorch.org", "download-r2.pytorch.org", "stable.repo.amd.com")


def size(url):
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60) as r:
        return int(r.headers["Content-Length"])


@functools.lru_cache(None)
def sha(url):
    """For the few files whose index gives no SHA-256."""
    print("reading", url, flush=True)
    h = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as r:
        while x := r.read(1 << 20):
            h.update(x)
    return h.hexdigest()


class Remote(io.RawIOBase):
    """A file on a server, read in pieces: enough for a zip's table of contents."""

    def __init__(self, url, n):
        self.url, self.n, self.at = url, n, 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, to, how=0):
        self.at = to + (0, self.at, self.n)[how]
        return self.at

    def readinto(self, b):
        n = min(len(b), self.n - self.at)
        if n <= 0:
            return 0
        q = urllib.request.Request(self.url, headers={"Range": f"bytes={self.at}-{self.at + n - 1}"})
        with urllib.request.urlopen(q, timeout=60) as r:
            x = r.read()
        b[:len(x)] = x
        self.at += len(x)
        return len(x)


def unpacked(f, url, n):
    """(bytes on the disk, longest path)"""
    if not f.endswith((".whl", ".zip")):
        return n * 3, 0
    z = zipfile.ZipFile(io.BufferedReader(Remote(url, n), 1 << 18))
    return sum(i.file_size for i in z.infolist()), max(len(i.filename) for i in z.infolist())


def solve(kind):
    index, torch = KINDS[kind]
    with tempfile.TemporaryDirectory() as t:
        rep = Path(t) / "r.json"
        # msvc-runtime: the C++ files PyTorch needs, which a new Windows doesn't have
        subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--quiet",
                        "--disable-pip-version-check", "--report", str(rep), "--index-url", PYPI, "--extra-index-url", index,
                        *torch, "-r", str(ROOT / "requirements-separation.txt"), "pip", "setuptools", "wheel", "msvc-runtime"], check=True)
        d = json.loads(rep.read_text(encoding="utf-8"))
    out = {}
    for x in d["install"]:
        i, name = x["download_info"], x["metadata"]["name"].lower().replace("_", "-")
        host = urllib.parse.urlparse(i["url"]).hostname
        own = name in ("torch", "torchaudio") or name.startswith(("rocm", "amd-torch"))
        if host not in HOSTS or (own and host == "files.pythonhosted.org"):
            sys.exit(f"{kind}: {name} comes from {host}")
        f = urllib.parse.unquote(i["url"].rsplit("/", 1)[1])
        out[f] = [i["url"], i["archive_info"].get("hashes", {}).get("sha256") or sha(i["url"])]
    return kind, out


def main():
    if sys.version_info[:2] != (3, 13) or sys.platform != "win32":
        sys.exit("Use Python 3.13 on Windows")
    with ThreadPoolExecutor(12) as ex:
        kinds = dict(ex.map(solve, KINDS))
        files = {}
        for k in kinds.values():
            for f, v in k.items():
                if files.setdefault(f, v)[1] != v[1]:
                    sys.exit(f"{f} has two different contents")
        py = PYTHON.rsplit("/", 1)[1]
        files[py] = [PYTHON, sha(PYTHON)]
        files["medium.en.pt"] = [WHISPER, WHISPER.split("/")[-2]]
        names = sorted(files)
        for f, n in zip(names, ex.map(lambda f: size(files[f][0]), names)):
            files[f] = [files[f][0], n, files[f][1]]
        full = dict(zip(names, ex.map(lambda f: unpacked(f, *files[f][:2]) if f != "medium.en.pt" else (0, 0), names)))
    out = {"python": py, "lyrics_model": "medium.en.pt", "kinds": {k: sorted(v) for k, v in kinds.items()},
           "unpacked": {k: sum(full[f][0] for f in [py, *v]) for k, v in kinds.items()},
           "files": {f: files[f] for f in names}}
    (ROOT / "separation_files.json").write_text(json.dumps(out, indent=0) + "\n", encoding="utf-8", newline="\n")
    for k, v in kinds.items():
        print(f"{k}: {len(v)} files, {sum(files[f][1] for f in v) / 1e9:.2f} GB, {out['unpacked'][k] / 1e9:.2f} GB unpacked, "
              f"longest path {max(full[f][1] for f in v)}")


if __name__ == "__main__":
    main()
