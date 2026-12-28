# Credits

RhythmSync is free software under the MIT licence. It is built on the work of others. Thank you!

This file is made by `packaging/credits.py`.

## In the installer

| | What it does here | Licence |
|---|---|---|
| [Python](https://www.python.org) | runs RhythmSync | PSF License, with OpenSSL, SQLite, libffi and others |
| [NumPy](https://numpy.org) | the measuring | BSD-3-Clause and others, by part (includes OpenBLAS) |
| [SciPy](https://scipy.org) | the measuring | BSD-3-Clause and others, by part (includes OpenBLAS) |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | finds and downloads videos | Unlicense |
| [yt-dlp-ejs](https://github.com/yt-dlp/ejs) | part of yt-dlp | Unlicense, MIT and ISC |
| [mutagen](https://github.com/quodlibet/mutagen) | part of yt-dlp | GPL-2.0-or-later |
| [Brotli](https://github.com/google/brotli) | part of yt-dlp | MIT |
| [certifi](https://github.com/certifi/python-certifi) | part of yt-dlp | MPL-2.0 |
| [charset-normalizer](https://github.com/jawah/charset_normalizer) | part of yt-dlp | MIT |
| [idna](https://github.com/kjd/idna) | part of yt-dlp | BSD-3-Clause |
| [PyCryptodomex](https://www.pycryptodome.org) | part of yt-dlp | BSD-2-Clause and public domain |
| [Requests](https://github.com/psf/requests) | part of yt-dlp | Apache-2.0 |
| [urllib3](https://github.com/urllib3/urllib3) | part of yt-dlp | MIT |
| [websockets](https://github.com/python-websockets/websockets) | part of yt-dlp | BSD-3-Clause |
| [pip](https://pip.pypa.io) | updates yt-dlp | MIT (the parts inside it have their own) |
| [Inno Setup](https://jrsoftware.org/isinfo.php) | the installer, by Jordan Russell and Martijn Laan | Inno Setup License |

The full licence texts are in the installer: open **Settings > Credits and licences**. mutagen and certifi are included as source code.

## Installed separately

| | What it does here | Licence |
|---|---|---|
| [FFmpeg](https://ffmpeg.org) | reads, repairs and makes the videos. Not included: installed from the gyan.dev builds, through winget | GPL-3.0 (this build) |
| [Chromaprint](https://acoustid.org/chromaprint) | part of that FFmpeg build: tells if a video has the same recording as the song | LGPL-2.1 (its own code is MIT) |
| [Deno](https://deno.com) | helps yt-dlp with YouTube. Not included: installed through winget | MIT |

## Downloaded for vocal and drum separation, only if you set it up

| | What it does here | Licence |
|---|---|---|
| [Demucs](https://github.com/adefossez/demucs) | separates vocals and drums, by Alexandre Défossez and others | MIT (the code) |
| [HTDemucs](https://huggingface.co/adefossez/HTDemucs) | the model Demucs uses | not clear, see below |
| [Mel-Band RoFormer Karaoke](https://github.com/TRvlvr/model_repo) | the model for "best quality", by aufr33 and viperx | none stated, see below |
| [audio-separator](https://github.com/nomadkaraoke/python-audio-separator) | runs that model | MIT |
| [Whisper](https://github.com/openai/whisper) | finds the lyrics in the video, code and model by OpenAI | MIT |
| [stable-ts](https://github.com/jianfch/stable-ts) | Whisper's word times | MIT |
| [PyTorch](https://pytorch.org) | runs the models | BSD-3-Clause and others, by part |
| [AMD ROCm](https://github.com/ROCm/ROCm) | for AMD cards | MIT and others, by part |
| [NVIDIA CUDA](https://docs.nvidia.com/cuda/eula/index.html) | for NVIDIA cards | NVIDIA CUDA EULA |
| [Mido](https://mido.readthedocs.io) | reads the chart's notes | MIT |
| [python-soundfile](https://github.com/bastibe/python-soundfile) | reads and writes audio | BSD-3-Clause (includes libsndfile, LGPL-2.1) |

**Good to know about these licences:**

- The author of Demucs writes that the licence of its models is not clear, because part of the music they learned from was only for research.
- No licence is stated where the Mel-Band RoFormer Karaoke model is published.
- One small package that Demucs asks for, diffq-fixed, is for non-commercial use only (CC-BY-NC-4.0).

RhythmSync does not include any of these: they come from their own sources when you set up separation. If you want to use separation commercially, check these licences first.

<details><summary>All other packages that separation downloads</summary>

- absl-py: Apache-2.0
- amd-torch-device: MIT
- anyio: MIT
- audioop-lts: PSF-2.0
- audioread: MIT
- beartype: MIT
- certifi: MPL-2.0
- cffi: MIT-0
- charset-normalizer: MIT
- click: BSD-3-Clause
- cloudpickle: BSD-3-Clause
- colorama: BSD-3-Clause
- cuda-pathfinder: Apache-2.0
- cuda-toolkit: NVIDIA CUDA EULA
- cython: Apache-2.0
- decorator: BSD-2-Clause
- diffq-fixed: CC-BY-NC-4.0
- einops: MIT
- filelock: MIT
- flatbuffers: Apache-2.0
- fsspec: BSD-3-Clause
- h11: MIT
- hf-xet: Apache-2.0
- httpcore2: BSD-3-Clause
- httpx2: BSD-3-Clause
- huggingface-hub: Apache-2.0
- idna: BSD-3-Clause
- jinja2: BSD-3-Clause
- joblib: BSD-3-Clause
- julius: MIT
- lameenc: LGPL-3.0-or-later (includes LAME)
- lazy-loader: BSD-3-Clause
- librosa: ISC
- llvmlite: BSD-2-Clause AND Apache-2.0 WITH LLVM-exception
- markupsafe: BSD-3-Clause
- ml-collections: Apache-2.0
- ml-dtypes: Apache-2.0
- more-itertools: MIT
- mpmath: BSD-3-Clause
- msgpack: Apache-2.0
- msvc-runtime: Microsoft Visual C++ Runtime terms
- narwhals: MIT
- networkx: BSD-3-Clause
- numba: BSD-2-Clause
- numpy: BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0
- nvidia-cublas: NVIDIA CUDA EULA
- nvidia-cuda-cupti: NVIDIA CUDA EULA
- nvidia-cuda-nvrtc: NVIDIA CUDA EULA
- nvidia-cuda-runtime: NVIDIA CUDA EULA
- nvidia-cudnn-cu13: NVIDIA CUDA EULA
- nvidia-cufft: NVIDIA CUDA EULA
- nvidia-curand: NVIDIA CUDA EULA
- nvidia-cusolver: NVIDIA CUDA EULA
- nvidia-cusparse: NVIDIA CUDA EULA
- nvidia-cusparselt-cu13: NVIDIA CUDA EULA
- nvidia-nvjitlink: NVIDIA CUDA EULA
- nvidia-nvtx: NVIDIA CUDA EULA
- onnx-weekly: Apache-2.0
- onnx2torch-py313: Apache-2.0
- onnxruntime: MIT
- packaging: Apache-2.0 OR BSD-2-Clause
- pillow: MIT-CMU
- pip: MIT
- platformdirs: MIT
- pooch: BSD-3-Clause
- protobuf: BSD-3-Clause
- pycparser: BSD-3-Clause
- pydub: MIT
- pyyaml: MIT
- regex: Apache-2.0 AND CNRI-Python
- requests: Apache-2.0
- resampy: ISC
- rocm: MIT and others, by part
- rocm-bootstrap: MIT
- rocm-sdk-core: MIT and others, by part
- rocm-sdk-device: MIT and others, by part
- rocm-sdk-libraries: MIT and others, by part
- rotary-embedding-torch: MIT
- safetensors: Apache-2.0
- samplerate: MIT
- scikit-learn: BSD-3-Clause
- scipy: BSD-3-Clause
- setuptools: MIT
- six: MIT
- soxr: LGPL-2.1-or-later
- sphn: Apache-2.0
- standard-aifc: PSF-2.0
- standard-chunk: PSF-2.0
- standard-sunau: PSF-2.0
- sympy: BSD-3-Clause
- threadpoolctl: BSD-3-Clause
- tiktoken: MIT
- torchaudio: BSD-2-Clause
- torchvision: BSD-3-Clause
- tqdm: MPL-2.0 AND MIT
- truststore: MIT
- typing-extensions: PSF-2.0
- urllib3: MIT
- wheel: MIT

</details>

## Games and services

RhythmSync is made for Clone Hero (clonehero.net) and YARG (yarg.in, LGPL-3.0). It contains no code from either. How YARG looks for a video beside a CON was learned from its public source code. Videos come from YouTube, and album covers from Apple's iTunes search. All names belong to their owners.
