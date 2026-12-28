#!/usr/bin/env python3
"""
stage_doc_model.py: put the model of the document search where the service finds it.

    backend/scripts/stage_doc_model.py MODELS_DIR            download, check, convert
    backend/scripts/stage_doc_model.py MODELS_DIR --from DIR take the published files from DIR
    backend/scripts/stage_doc_model.py MODELS_DIR --check    only say whether it is there

MODELS_DIR is data/models under MUNIN_ROOT. The files come from a pinned revision, and each is
compared with a sha256 in backend/retrieval/doc_index.py, before and after the conversion. The
model is published in 16 bit and stored in 32 bit, with the same numbers. Safe to repeat: a
complete model is left alone. Needs about 0.7 GB of disk while it runs and 0.45 GB after.

Python 3.9 or newer and its standard library, no account and no token.
"""
from __future__ import annotations

import argparse
import json
import shutil
import struct
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "retrieval"))
import doc_index  # noqa: E402

PIECE = 1 << 24


def to_32bit(source: Path, target: Path) -> None:
    """Rewrite a safetensors file of bfloat16 numbers as float32. A bfloat16 is the upper
    half of the float32 with the same value, so nothing is rounded."""
    with open(source, "rb") as f, open(target, "wb") as out:
        header = json.loads(f.read(struct.unpack("<Q", f.read(8))[0]))
        for name, t in header.items():
            if name != "__metadata__":
                if t["dtype"] != "BF16":
                    raise SystemExit(f"{name} is {t['dtype']}, expected BF16")
                t.update(dtype="F32", data_offsets=[2 * n for n in t["data_offsets"]])
        head = json.dumps(header, separators=(",", ":")).encode()
        head += b" " * (-len(head) % 8)     # the format wants the numbers aligned
        out.write(struct.pack("<Q", len(head)) + head)
        while piece := f.read(PIECE):
            wide = bytearray(2 * len(piece))
            wide[2::4], wide[3::4] = piece[0::2], piece[1::2]
            out.write(wide)


def stage(encoder: str, models: Path, source: Path | None) -> None:
    model, folder = doc_index.MODELS[encoder], models / encoder
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{encoder}-", dir=models) as draft:
        for name in model.published:
            path = Path(draft) / name
            path.parent.mkdir(exist_ok=True)
            if source:
                shutil.copyfile(source / name, path)
            else:
                url = f"https://huggingface.co/{model.repo}/resolve/{model.revision}/{name}"
                print(f"  fetching {name}", flush=True)
                with urllib.request.urlopen(url, timeout=60) as r, open(path, "wb") as f:
                    shutil.copyfileobj(r, f, PIECE)
        if wrong := doc_index.problems(draft, model.published):
            raise SystemExit("not the pinned files: " + "; ".join(wrong))
        config = Path(draft) / "config.json"
        config.write_text(config.read_text("utf-8").replace('"bfloat16"', '"float32"'), "utf-8")
        weights = Path(draft) / "model.safetensors"
        to_32bit(weights, weights.with_suffix(".32"))
        weights.with_suffix(".32").replace(weights)
        if wrong := doc_index.problems(draft, model.files):
            raise SystemExit("the conversion went wrong: " + "; ".join(wrong))
        for name in model.files:
            # File by file into the folder that is there: a running container has it mounted,
            # and would keep the old one if the folder itself was exchanged.
            (folder / name).parent.mkdir(exist_ok=True)
            (Path(draft) / name).chmod(0o644)
            (Path(draft) / name).replace(folder / name)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("models", type=Path, metavar="MODELS_DIR")
    ap.add_argument("--from", dest="source", type=Path, metavar="DIR")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    for encoder, model in doc_index.MODELS.items():
        wrong = doc_index.problems(a.models / encoder, model.files)
        if wrong and not a.check:
            print(f"{encoder}: {model.repo} at {model.revision[:8]}")
            try:
                stage(encoder, a.models, a.source)
            except OSError as e:
                raise SystemExit(f"{encoder}: {e}") from None
            wrong = []
        if wrong:
            print(f"{encoder}: not usable in {a.models / encoder}: {'; '.join(wrong)}")
            return 1
        print(f"{encoder}: complete in {a.models / encoder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
