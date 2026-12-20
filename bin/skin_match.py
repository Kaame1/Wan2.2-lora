#!/usr/bin/env python3
"""Match the generated body skin tone to the visible skin of the original photo.

Samples LAB colour statistics from the skin mask (face, arms, legs) of the original
and transfers them to the generated pixels inside the clothes mask (Reinhard style).
Run with the ComfyUI venv:  /workspace/venvs/comfyui/bin/python bin/skin_match.py ...
"""
import argparse
from pathlib import Path

import cv2
import numpy as np


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--original", required=True, type=Path)
    ap.add_argument("--generated", required=True, type=Path)
    ap.add_argument("--clothes-mask", required=True, type=Path)
    ap.add_argument("--skin-mask", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--strength", type=float, default=0.85, help="0 = off, 1 = full transfer")
    a = ap.parse_args()

    gen = cv2.imread(str(a.generated))
    orig = cv2.imread(str(a.original))
    clothes = cv2.imread(str(a.clothes_mask), cv2.IMREAD_GRAYSCALE)
    skin = cv2.imread(str(a.skin_mask), cv2.IMREAD_GRAYSCALE)
    if gen is None or orig is None or clothes is None or skin is None:
        raise SystemExit("cannot read one of the input images")

    h, w = gen.shape[:2]
    orig = cv2.resize(orig, (w, h), interpolation=cv2.INTER_LANCZOS4)
    clothes = cv2.resize(clothes, (w, h), interpolation=cv2.INTER_NEAREST)
    skin = cv2.resize(skin, (w, h), interpolation=cv2.INTER_NEAREST)

    body = clothes > 127
    skin_px = skin > 127
    if body.sum() < w * h * 0.005:
        print("WARNING: clothes mask is almost empty, skin match skipped")
        cv2.imwrite(str(a.out), gen)
        return
    if skin_px.sum() < w * h * 0.002:
        print("WARNING: too little visible skin (face/arms/legs), skin match skipped")
        cv2.imwrite(str(a.out), gen)
        return

    orig_lab = cv2.cvtColor(orig, cv2.COLOR_BGR2LAB).astype(np.float32)
    gen_lab = cv2.cvtColor(gen, cv2.COLOR_BGR2LAB).astype(np.float32)

    src = orig_lab[skin_px]
    tgt = gen_lab[body]
    src_mean, src_std = src.mean(0), src.std(0) + 1e-3
    tgt_mean, tgt_std = tgt.mean(0), tgt.std(0) + 1e-3
    ratio = np.clip(src_std / tgt_std, 0.5, 2.0)

    matched = (gen_lab - tgt_mean) * ratio + src_mean
    matched = np.clip(matched, 0, 255).astype(np.uint8)
    matched = cv2.cvtColor(matched, cv2.COLOR_LAB2BGR)

    feather = cv2.GaussianBlur((body.astype(np.float32) * 255), (0, 0), 3) / 255.0
    alpha = (feather * max(0.0, min(1.0, a.strength)))[..., None]
    out = (matched.astype(np.float32) * alpha + gen.astype(np.float32) * (1 - alpha)).astype(np.uint8)

    a.out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(a.out), out)
    print(f"skin match: {a.out} (skin {int(skin_px.sum())} px, body {int(body.sum())} px, "
          f"strength {a.strength})")


if __name__ == "__main__":
    main()
