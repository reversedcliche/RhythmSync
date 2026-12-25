"""Run by gui2_separation.py in the new separation Python.

  python separation_test.py models        downloads the Demucs model (kept in the usual Hugging Face folder)
  python separation_test.py list          the graphics cards that PyTorch sees
  python separation_test.py gpu|cpu       a short real separation and a Whisper step; on "gpu" the result must match the
                                          processor's. The last line is RESULT and JSON {"ok", "name", "error", "seconds"}."""
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yarg_config as cfg   # noqa: E402


def result(**k):
    print("RESULT " + json.dumps(k), flush=True)
    sys.exit(0 if k.get("ok") else 1)


def main():
    what = sys.argv[1]
    if what == "list":
        import torch
        result(ok=True, cards=[torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())])
    from demucs.pretrained import get_model
    model = get_model("htdemucs")
    if what == "models":
        result(ok=True)
    import demucs.separate   # noqa: F401  (the parts the anchor editor uses are all there)
    import mido   # noqa: F401
    import scipy.signal   # noqa: F401
    import soundfile   # noqa: F401
    import stable_whisper
    import torch
    from audio_separator.separator import Separator   # noqa: F401
    from demucs.apply import apply_model
    name = "the processor"
    if what == "gpu":
        if not torch.cuda.is_available():
            result(ok=False, error="PyTorch can't use the graphics card. Its driver may be too old")
        name = torch.cuda.get_device_name(0)
    dev = "cuda" if what == "gpu" else "cpu"
    n = 44100 * 4
    t = torch.arange(n) / 44100
    torch.manual_seed(1)
    x = sum(0.1 * torch.sin(2 * math.pi * f * t) for f in (110, 220, 440)) + 0.05 * torch.randn(n) * (t % 0.5 < 0.05)
    x = x.expand(1, 2, n).clone()

    def separate(d):
        with torch.no_grad():
            return apply_model(model.to(d), x.to(d), device=d, shifts=0, split=True)[0].float().cpu()

    a = separate("cpu")
    t0 = time.time()
    if what == "gpu":
        b = separate("cuda")
        if not torch.isfinite(b).all() or float((a - b).abs().max()) > 0.02 + 0.1 * float(a.abs().max()):
            result(ok=False, name=name, error="The graphics card gave a wrong result")
    w = stable_whisper.load_model("medium.en", device=dev, download_root=str(Path(cfg.get("models_dir")) / "whisper"))
    with torch.no_grad():
        mel = torch.zeros(1, 80, 3000, device=dev)
        ok = torch.isfinite(w.embed_audio(mel)).all()
    if not ok:
        result(ok=False, name=name, error="The graphics card gave a wrong result")
    result(ok=True, name=name, seconds=round(time.time() - t0, 1))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:   # noqa: BLE001
        import traceback
        traceback.print_exc()
        result(ok=False, error=f"{type(e).__name__}: {str(e).strip().splitlines()[0][:200] if str(e).strip() else ''}")
