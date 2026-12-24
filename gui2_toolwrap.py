"""RhythmSync GUI 2.4.2 - runs yarg_sync.py's preview command unchanged, with
two guards added from outside (yarg_sync.py itself is not edited):

1. Stereo AAC. ffmpeg's built-in AAC encoder (default 'twoloop' coder) can
   loop forever on MONO audio at 192 kbit/s. A preview's audio is mono when
   the first stem is mono (amix takes its layout), e.g. Rancid - Last One to
   Die (drums_1.ogg is mono): ffmpeg then wrote nothing more and used one core
   for hours. Every ffmpeg call that encodes AAC gets '-ac 2' (stereo), which
   encodes normally. The picture and the timing are untouched.
2. A unique temporary file. The tool always writes sync_preview/preview.tmp.mp4;
   if a stuck ffmpeg still holds that file, every later preview failed with
   WinError 32. Here each run writes its own preview.tmp.<pid>.mp4 instead.

Usage: python gui2_toolwrap.py <yarg_sync.py> <its arguments...>
"""
import os
import pathlib
import re
import runpy
import subprocess
import sys

TMP_NAME = "preview.tmp.mp4"
MINE = f"preview.tmp.{os.getpid()}.mp4"


def _redirect(p):
    p = pathlib.Path(p)
    return p.with_name(MINE) if p.name == TMP_NAME else p


def _fix_cmd(cmd):
    if not isinstance(cmd, (list, tuple)) or not cmd:
        return cmd
    if pathlib.Path(str(cmd[0])).stem.lower() != "ffmpeg":
        return cmd
    cmd = [str(_redirect(c)) if str(c).endswith(TMP_NAME) else c for c in cmd]
    # 2.8.1: the real video stream, never an embedded cover image (attached picture): "0:v" in a
    # -map or a filter graph input becomes "0:V" (video streams that are not attached pictures)
    out, prev = [], None
    for c in cmd:
        if isinstance(c, str):
            if prev == "-map":
                c = re.sub(r"^(\d+):v(?=$|:)", r"\1:V", c)
            elif prev in ("-filter_complex", "-lavfi"):
                c = re.sub(r"\[(\d+):v(?=[\]:])", r"[\1:V", c)
        out.append(c)
        prev = c
    cmd = out
    if "-c:a" in cmd and "aac" in cmd and "-ac" not in cmd:
        i = cmd.index("-c:a")
        cmd = cmd[:i] + ["-ac", "2"] + cmd[i:]
    return cmd


_run = subprocess.run


def _patched_run(cmd, *a, **k):
    return _run(_fix_cmd(cmd), *a, **k)


subprocess.run = _patched_run

# the tool checks, renames and removes its tmp file by the fixed name: point those at ours
_P = pathlib.Path
for _name in ("is_file", "exists", "unlink", "stat"):
    _orig = getattr(_P, _name)

    def _make(orig):
        def f(self, *a, **k):
            return orig(_redirect(self), *a, **k)
        return f
    setattr(_P, _name, _make(_orig))
_orig_replace = _P.replace
_P.replace = lambda self, target: _orig_replace(_redirect(self), target)

if __name__ == "__main__":
    tool = sys.argv[1]
    sys.argv = [tool] + sys.argv[2:]
    sys.path.insert(0, os.path.dirname(os.path.abspath(tool)))
    runpy.run_path(tool, run_name="__main__")
