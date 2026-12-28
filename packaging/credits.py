"""The credits. One list, used for CREDITS.md, the Credits page in the app and the licence texts in the installer.

  python packaging/credits.py                     writes CREDITS.md and static/credits.html
  python packaging/credits.py bundle <dist>       for build.ps1: checks that everything in the installer is credited and
                                                  puts all licence texts together in <dist>/app/static/licences.txt
"""
import html
import json
import re
import sys
from email.parser import Parser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (name, what it does here, licence, link)
BUNDLED = [
    ("Python", "runs RhythmSync", "PSF License, with OpenSSL, SQLite, libffi and others", "https://www.python.org"),
    ("NumPy", "the measuring", "BSD-3-Clause and others, by part (includes OpenBLAS)", "https://numpy.org"),
    ("SciPy", "the measuring", "BSD-3-Clause and others, by part (includes OpenBLAS)", "https://scipy.org"),
    ("yt-dlp", "finds and downloads videos", "Unlicense", "https://github.com/yt-dlp/yt-dlp"),
    ("yt-dlp-ejs", "part of yt-dlp", "Unlicense, MIT and ISC", "https://github.com/yt-dlp/ejs"),
    ("mutagen", "part of yt-dlp", "GPL-2.0-or-later", "https://github.com/quodlibet/mutagen"),
    ("Brotli", "part of yt-dlp", "MIT", "https://github.com/google/brotli"),
    ("certifi", "part of yt-dlp", "MPL-2.0", "https://github.com/certifi/python-certifi"),
    ("charset-normalizer", "part of yt-dlp", "MIT", "https://github.com/jawah/charset_normalizer"),
    ("idna", "part of yt-dlp", "BSD-3-Clause", "https://github.com/kjd/idna"),
    ("PyCryptodomex", "part of yt-dlp", "BSD-2-Clause and public domain", "https://www.pycryptodome.org"),
    ("Requests", "part of yt-dlp", "Apache-2.0", "https://github.com/psf/requests"),
    ("urllib3", "part of yt-dlp", "MIT", "https://github.com/urllib3/urllib3"),
    ("websockets", "part of yt-dlp", "BSD-3-Clause", "https://github.com/python-websockets/websockets"),
    ("pip", "updates yt-dlp", "MIT (the parts inside it have their own)", "https://pip.pypa.io"),
    ("Inno Setup", "the installer, by Jordan Russell and Martijn Laan", "Inno Setup License", "https://jrsoftware.org/isinfo.php"),
]
EXTRA = [
    ("FFmpeg", "reads, repairs and makes the videos. Not included: installed from the gyan.dev builds, through winget",
     "GPL-3.0 (this build)", "https://ffmpeg.org"),
    ("Chromaprint", "part of that FFmpeg build: tells if a video has the same recording as the song", "LGPL-2.1 (its own code is MIT)",
     "https://acoustid.org/chromaprint"),
    ("Deno", "helps yt-dlp with YouTube. Not included: installed through winget", "MIT", "https://deno.com"),
]
SEPARATION = [
    ("Demucs", "separates vocals and drums, by Alexandre Défossez and others", "MIT (the code)", "https://github.com/adefossez/demucs"),
    ("HTDemucs", "the model Demucs uses", "not clear, see below", "https://huggingface.co/adefossez/HTDemucs"),
    ("Mel-Band RoFormer Karaoke", "the model for \"best quality\", by aufr33 and viperx", "none stated, see below",
     "https://github.com/TRvlvr/model_repo"),
    ("audio-separator", "runs that model", "MIT", "https://github.com/nomadkaraoke/python-audio-separator"),
    ("Whisper", "finds the lyrics in the video, code and model by OpenAI", "MIT", "https://github.com/openai/whisper"),
    ("stable-ts", "Whisper's word times", "MIT", "https://github.com/jianfch/stable-ts"),
    ("PyTorch", "runs the models", "BSD-3-Clause and others, by part", "https://pytorch.org"),
    ("AMD ROCm", "for AMD cards", "MIT and others, by part", "https://github.com/ROCm/ROCm"),
    ("NVIDIA CUDA", "for NVIDIA cards", "NVIDIA CUDA EULA", "https://docs.nvidia.com/cuda/eula/index.html"),
    ("Mido", "reads the chart's notes", "MIT", "https://mido.readthedocs.io"),
    ("python-soundfile", "reads and writes audio", "BSD-3-Clause (includes libsndfile, LGPL-2.1)", "https://github.com/bastibe/python-soundfile"),
]
# every other package that separation downloads (separation_files.json)
PACKAGES = json.loads("""{
 "absl-py": "Apache-2.0",
 "amd-torch-device": "MIT",
 "anyio": "MIT",
 "audioop-lts": "PSF-2.0",
 "audioread": "MIT",
 "beartype": "MIT",
 "certifi": "MPL-2.0",
 "cffi": "MIT-0",
 "charset-normalizer": "MIT",
 "click": "BSD-3-Clause",
 "cloudpickle": "BSD-3-Clause",
 "colorama": "BSD-3-Clause",
 "cuda-pathfinder": "Apache-2.0",
 "cuda-toolkit": "NVIDIA CUDA EULA",
 "cython": "Apache-2.0",
 "decorator": "BSD-2-Clause",
 "diffq-fixed": "CC-BY-NC-4.0",
 "einops": "MIT",
 "filelock": "MIT",
 "flatbuffers": "Apache-2.0",
 "fsspec": "BSD-3-Clause",
 "h11": "MIT",
 "hf-xet": "Apache-2.0",
 "httpcore2": "BSD-3-Clause",
 "httpx2": "BSD-3-Clause",
 "huggingface-hub": "Apache-2.0",
 "idna": "BSD-3-Clause",
 "jinja2": "BSD-3-Clause",
 "joblib": "BSD-3-Clause",
 "julius": "MIT",
 "lameenc": "LGPL-3.0-or-later (includes LAME)",
 "lazy-loader": "BSD-3-Clause",
 "librosa": "ISC",
 "llvmlite": "BSD-2-Clause AND Apache-2.0 WITH LLVM-exception",
 "markupsafe": "BSD-3-Clause",
 "ml-collections": "Apache-2.0",
 "ml-dtypes": "Apache-2.0",
 "more-itertools": "MIT",
 "mpmath": "BSD-3-Clause",
 "msgpack": "Apache-2.0",
 "msvc-runtime": "Microsoft Visual C++ Runtime terms",
 "narwhals": "MIT",
 "networkx": "BSD-3-Clause",
 "numba": "BSD-2-Clause",
 "numpy": "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0",
 "nvidia-cublas": "NVIDIA CUDA EULA",
 "nvidia-cuda-cupti": "NVIDIA CUDA EULA",
 "nvidia-cuda-nvrtc": "NVIDIA CUDA EULA",
 "nvidia-cuda-runtime": "NVIDIA CUDA EULA",
 "nvidia-cudnn-cu13": "NVIDIA CUDA EULA",
 "nvidia-cufft": "NVIDIA CUDA EULA",
 "nvidia-curand": "NVIDIA CUDA EULA",
 "nvidia-cusolver": "NVIDIA CUDA EULA",
 "nvidia-cusparse": "NVIDIA CUDA EULA",
 "nvidia-cusparselt-cu13": "NVIDIA CUDA EULA",
 "nvidia-nvjitlink": "NVIDIA CUDA EULA",
 "nvidia-nvtx": "NVIDIA CUDA EULA",
 "onnx-weekly": "Apache-2.0",
 "onnx2torch-py313": "Apache-2.0",
 "onnxruntime": "MIT",
 "packaging": "Apache-2.0 OR BSD-2-Clause",
 "pillow": "MIT-CMU",
 "pip": "MIT",
 "platformdirs": "MIT",
 "pooch": "BSD-3-Clause",
 "protobuf": "BSD-3-Clause",
 "pycparser": "BSD-3-Clause",
 "pydub": "MIT",
 "pyyaml": "MIT",
 "regex": "Apache-2.0 AND CNRI-Python",
 "requests": "Apache-2.0",
 "resampy": "ISC",
 "rocm": "MIT and others, by part",
 "rocm-bootstrap": "MIT",
 "rocm-sdk-core": "MIT and others, by part",
 "rocm-sdk-device": "MIT and others, by part",
 "rocm-sdk-libraries": "MIT and others, by part",
 "rotary-embedding-torch": "MIT",
 "safetensors": "Apache-2.0",
 "samplerate": "MIT",
 "scikit-learn": "BSD-3-Clause",
 "scipy": "BSD-3-Clause",
 "setuptools": "MIT",
 "six": "MIT",
 "soxr": "LGPL-2.1-or-later",
 "sphn": "Apache-2.0",
 "standard-aifc": "PSF-2.0",
 "standard-chunk": "PSF-2.0",
 "standard-sunau": "PSF-2.0",
 "sympy": "BSD-3-Clause",
 "threadpoolctl": "BSD-3-Clause",
 "tiktoken": "MIT",
 "torchaudio": "BSD-2-Clause",
 "torchvision": "BSD-3-Clause",
 "tqdm": "MPL-2.0 AND MIT",
 "truststore": "MIT",
 "typing-extensions": "PSF-2.0",
 "urllib3": "MIT",
 "wheel": "MIT"
}""")
LIMITS = [
    "The author of Demucs writes that the licence of its models is not clear, because part of the music they learned from was only for research.",
    "No licence is stated where the Mel-Band RoFormer Karaoke model is published.",
    "One small package that Demucs asks for, diffq-fixed, is for non-commercial use only (CC-BY-NC-4.0).",
]
LIMITS_END = "RhythmSync does not include any of these: they come from their own sources when you set up separation. If you want to use separation commercially, check these licences first."
THANKS = ("RhythmSync is made for Clone Hero (clonehero.net) and YARG (yarg.in, LGPL-3.0). It contains no code from either. "
          "How YARG looks for a video beside a CON was learned from its public source code. Videos come from YouTube, and album "
          "covers from Apple's iTunes search. All names belong to their owners.")
INTRO = "RhythmSync is free software under the MIT licence. It is built on the work of others. Thank you!"

norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()


def markdown():
    row = lambda r: f"| [{r[0]}]({r[3]}) | {r[1]} | {r[2]} |"
    head = ["| | What it does here | Licence |", "|---|---|---|"]
    out = ["# Credits", "", INTRO, "", "This file is made by `packaging/credits.py`.", "",
           "## In the installer", "", *head, *map(row, BUNDLED), "",
           "The full licence texts are in the installer: open **Settings > Credits and licences**. mutagen and certifi "
           "are included as source code.", "",
           "## Installed separately", "", *head, *map(row, EXTRA), "",
           "## Downloaded for vocal and drum separation, only if you set it up", "", *head, *map(row, SEPARATION), "",
           "**Good to know about these licences:**", "", *[f"- {x}" for x in LIMITS], "", LIMITS_END, "",
           "<details><summary>All other packages that separation downloads</summary>", "",
           *[f"- {n}: {v}" for n, v in sorted(PACKAGES.items())], "", "</details>", "", "## Games and services", "", THANKS, ""]
    return "\n".join(out)


def page():
    e = html.escape
    table = lambda rows: "<table><tbody>" + "".join(
        f'<tr><td><a href="{e(r[3])}" target="_blank" rel="noopener">{e(r[0])}</a></td><td>{e(r[1])}</td><td class="muted">{e(r[2])}</td></tr>'
        for r in rows) + "</tbody></table>"
    card = lambda title, body: f'<div class="card"><h2>{title}</h2>{body}</div>\n'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/rhythmsync.ico">
<title>RhythmSync credits</title>
<link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/gui3.css">
<style>main{{max-width:860px;margin:28px auto;padding:0 20px 60px}}.card{{margin-top:16px}}td{{vertical-align:top}}td:first-child{{width:24%}}td:last-child{{width:32%}}summary{{cursor:pointer}}</style>
</head><body>
<!-- made by packaging/credits.py -->
<div id="top"><div class="brand"><i></i>RhythmSync</div><div class="spacer"></div><a href="/setup">Back to Settings</a></div>
<main>
<h1>Credits and licences</h1>
<p class="muted">{e(INTRO)}</p>
{card("In RhythmSync", table(BUNDLED) + '<p id="lt" hidden><a href="/static/licences.txt" target="_blank">Read all the licence texts</a></p>')}{card("Installed separately", table(EXTRA))}{card("Downloaded for vocal and drum separation, only if you set it up", table(SEPARATION) + "<h3>Good to know about these licences</h3><ul>" + "".join(f"<li>{e(x)}</li>" for x in LIMITS) + f"</ul><p>{e(LIMITS_END)}</p><details><summary>All other packages that separation downloads</summary><p class='muted'>" + "<br>".join(f"{e(n)}: {e(v)}" for n, v in sorted(PACKAGES.items())) + "</p></details>")}{card("Games and services", f"<p>{e(THANKS)}</p>")}</main>
<script src="/static/here.js"></script>
<script>fetch('/static/licences.txt',{{method:'GET'}}).then(r=>{{document.getElementById('lt').hidden=!r.ok}}).catch(()=>{{}})</script>
</body></html>
"""


def check_downloads():
    files = json.loads((ROOT / "separation_files.json").read_text(encoding="utf-8"))["files"]
    known = {norm(n) for n in PACKAGES} | {"demucs", "audio-separator", "openai-whisper", "stable-ts", "torch", "mido", "soundfile"}
    miss = set()
    for f in files:
        m = re.match(r"(.+?)-\d", f)
        n = norm(m[1]) if m else ""
        n = re.sub(r"^(rocm-sdk-device|amd-torch-device)-.*", r"\1", n)
        if m and n != "python" and n not in known:
            miss.add(n)
    if miss:
        sys.exit(f"not in the credits (packaging/credits.py): {', '.join(sorted(miss))}")


def bundle(dist):
    """All licence texts of what is really in dist/python, in one file."""
    site = dist / "python" / "Lib" / "site-packages"
    known = {norm(r[0]) for r in BUNDLED}
    parts = [("RhythmSync", (ROOT / "LICENSE").read_text(encoding="utf-8")),
             ("Python, and what it includes", (dist / "python" / "LICENSE.txt").read_text(encoding="utf-8", errors="replace")),
             ("The software inside Python (OpenSSL, libffi, expat and others), from Python's documentation",
              (ROOT / "packaging" / "python-parts-licences.txt").read_text(encoding="utf-8"))]
    for d in sorted(site.glob("*.dist-info"), key=lambda p: p.name.lower()):
        m = Parser().parsestr((d / "METADATA").read_text(encoding="utf-8"))
        if norm(m["Name"]) not in known:
            sys.exit(f"{m['Name']} is in the installer but not in the credits (packaging/credits.py)")
        texts = [f for f in sorted(d.rglob("*")) if f.is_file() and re.search(r"(?i)licen[cs]e|copying|notice|authors", f.name)]
        if not any(re.search(r"(?i)licen[cs]e|copying", f.name) for f in texts):
            sys.exit(f"no licence text found for {m['Name']}")
        for f in texts:
            parts.append((f"{m['Name']} {m['Version']}: {f.relative_to(d).as_posix()}", f.read_text(encoding="utf-8", errors="replace")))
    parts.append(("Inno Setup", INNO))
    if not (dist / "app" / "static" / "credits.html").is_file() or not (dist / "app" / "CREDITS.md").is_file():
        sys.exit("CREDITS.md or static/credits.html is not in the installer: run packaging/credits.py and add them to git")
    out = dist / "app" / "static" / "licences.txt"
    line = "=" * 100
    out.write_text("".join(f"{line}\n{t}\n{line}\n\n{b.strip()}\n\n\n" for t, b in parts), encoding="utf-8")
    print(f"licence texts: {len(parts)}")


INNO = """The installer was made with Inno Setup, https://jrsoftware.org
Copyright (C) 1997-2026 Jordan Russell. All rights reserved.
Portions Copyright (C) 2000-2026 Martijn Laan. All rights reserved."""

if __name__ == "__main__":
    check_downloads()
    if sys.argv[1:2] == ["bundle"]:
        bundle(Path(sys.argv[2]))
    else:
        (ROOT / "CREDITS.md").write_text(markdown(), encoding="utf-8", newline="\n")
        (ROOT / "static" / "credits.html").write_text(page(), encoding="utf-8", newline="\n")
