"""Copied as sitecustomize.py into the Python copies that belong to RhythmSync. Windows adds the folders of another
installed Python of the same version to their search path; this takes them out, so nothing of it gets mixed in."""
import os
import sys

_own = os.path.normcase(sys.prefix)
_asked = {os.path.normcase(p) for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p}
sys.path[:] = [p for p in sys.path if not p or os.path.normcase(p).startswith(_own) or os.path.normcase(p) in _asked]
