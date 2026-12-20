#!/usr/bin/env python3
"""Build a clothing mask from a photo with Segformer B2 clothes.

White = repaint (clothes), black = keep (skin, face, hair, background).
Run with the ComfyUI venv:  /workspace/venvs/comfyui/bin/python bin/clothes_mask.py ...
"""
import argparse
import os
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, SegformerForSemanticSegmentation

# Segformer B2 clothes labels: 1 hat, 4 upper-clothes, 5 skirt, 6 pants, 7 dress,
# 8 belt, 9/10 shoes, 16 bag, 17 scarf. Face(11), hair(2), arms/legs(12-15) stay.
DEFAULT_CLASSES = {1, 4, 5, 6, 7, 8, 9, 10, 16, 17}
SKIN_CLASSES = {11, 12, 13, 14, 15}  # face, legs, arms - used to sample the skin tone


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--model", default=os.environ.get("SEGFORMER_DIR", "/workspace/models/hf/segformer_clothes"))
    ap.add_argument("--dilate", type=int, default=8, help="expand the mask by N pixels")
    ap.add_argument("--classes", default="", help="comma list to override the default clothing classes")
    ap.add_argument("--skin-out", type=Path, default=None, help="also save a skin mask (face/arms/legs)")
    a = ap.parse_args()

    classes = {int(x) for x in a.classes.split(",") if x.strip()} if a.classes else DEFAULT_CLASSES
    device = "cuda" if torch.cuda.is_available() else "cpu"
    proc = AutoImageProcessor.from_pretrained(a.model)
    model = SegformerForSemanticSegmentation.from_pretrained(a.model).to(device).eval()

    img = Image.open(a.image).convert("RGB")
    inputs = proc(images=img, return_tensors="pt").to(device)
    with torch.no_grad():
        logits = model(**inputs).logits
    up = torch.nn.functional.interpolate(logits, size=(img.height, img.width), mode="bilinear",
                                         align_corners=False)
    pred = up.argmax(1)[0].cpu().numpy()
    mask = (np.isin(pred, list(classes)).astype(np.uint8) * 255)

    if a.dilate > 0:
        import cv2
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (a.dilate * 2 + 1, a.dilate * 2 + 1))
        mask = cv2.dilate(mask, kernel)

    a.out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(mask, mode="L").save(a.out)
    print(f"clothes mask: {a.out} ({int(mask.sum() // 255)} px, classes {sorted(classes)})")

    if a.skin_out:
        skin = (np.isin(pred, list(SKIN_CLASSES)).astype(np.uint8) * 255)
        Image.fromarray(skin, mode="L").save(a.skin_out)
        print(f"skin mask: {a.skin_out} ({int(skin.sum() // 255)} px)")


if __name__ == "__main__":
    main()
