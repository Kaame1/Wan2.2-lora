#!/usr/bin/env python3
"""Describe a photo with Florence-2 and print a prompt for the inpaint model.

Clothing words are stripped so the caption does not fight the "nude" prompt.
Run with the ComfyUI venv:  /workspace/venvs/comfyui/bin/python bin/describe.py ...
"""
import argparse
import os
import re
from pathlib import Path

import torch
from PIL import Image
from transformers import AutoModelForCausalLM, AutoProcessor

CLOTHES_RE = re.compile(
    r"\b(wearing|dressed in|outfit|clothes|clothing|dress|shirt|t-shirt|blouse|top|jacket|coat|"
    r"skirt|pants|jeans|trousers|shorts|suit|gown|sleeves?|bag|clutch|belt|scarf|hat|shoes?|"
    r"heels?|boots?|earrings?|necklace|jewelry)\b",
    re.I,
)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", required=True, type=Path)
    ap.add_argument("--model", default=os.environ.get("FLORENCE_DIR", "/workspace/models/hf/florence2_base"))
    ap.add_argument("--task", default="<MORE_DETAILED_CAPTION>")
    ap.add_argument("--max-new-tokens", type=int, default=256)
    a = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    model = AutoModelForCausalLM.from_pretrained(
        a.model, trust_remote_code=True, torch_dtype=dtype
    ).to(device).eval()
    proc = AutoProcessor.from_pretrained(a.model, trust_remote_code=True)

    img = Image.open(a.image).convert("RGB")
    inputs = proc(text=a.task, images=img, return_tensors="pt").to(device, dtype)
    with torch.no_grad():
        ids = model.generate(
            input_ids=inputs["input_ids"],
            pixel_values=inputs["pixel_values"],
            max_new_tokens=a.max_new_tokens,
            num_beams=3,
            do_sample=False,
        )
    text = proc.batch_decode(ids, skip_special_tokens=False)[0]
    parsed = proc.post_process_generation(text, task=a.task, image_size=(img.width, img.height))
    caption = str(parsed.get(a.task, "")).strip()
    caption = CLOTHES_RE.sub(" ", caption)
    caption = re.sub(r"\s{2,}", " ", caption).strip(" ,.;")
    print(caption)


if __name__ == "__main__":
    main()
