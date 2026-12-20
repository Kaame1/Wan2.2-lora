#!/usr/bin/env python3
"""Describe a photo with Qwen2.5-VL and print a prompt for the inpaint model.

Clothing words are stripped so the caption does not fight the "nude" prompt.
Run with the ComfyUI venv:  /workspace/venvs/comfyui/bin/python bin/describe.py ...
"""
import argparse
import os
import re
from pathlib import Path

import torch
from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration
from qwen_vl_utils import process_vision_info

CLOTHES_RE = re.compile(
    r"\b(wearing|dressed in|outfit|clothes|clothing|dress|shirt|t-shirt|blouse|top|jacket|coat|"
    r"skirt|pants|jeans|trousers|shorts|suit|gown|sleeves?|bag|clutch|belt|scarf|hat|shoes?|"
    r"heels?|boots?|earrings?|necklace|jewelry)\b",
    re.I,
)

INSTRUCTION = (
    "Describe this photo in detail for a photo editor: the person's body type and proportions, "
    "pose and arm position, camera angle, lighting and background. Do not mention clothes."
)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", required=True, type=Path)
    ap.add_argument("--model", default=os.environ.get("QWEN_DIR", "/workspace/models/hf/qwen25vl3b"))
    ap.add_argument("--instruction", default=INSTRUCTION)
    ap.add_argument("--max-new-tokens", type=int, default=256)
    a = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        a.model, torch_dtype=torch.bfloat16
    ).to(device).eval()
    processor = AutoProcessor.from_pretrained(a.model)
    messages = [{
        "role": "user",
        "content": [
            {"type": "image", "image": str(a.image)},
            {"type": "text", "text": a.instruction},
        ],
    }]
    text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    image_inputs, video_inputs = process_vision_info(messages)
    inputs = processor(text=[text], images=image_inputs, videos=video_inputs,
                       return_tensors="pt").to(device)
    with torch.no_grad():
        ids = model.generate(**inputs, max_new_tokens=a.max_new_tokens, do_sample=False)
    caption = processor.batch_decode(ids[:, inputs.input_ids.shape[1]:], skip_special_tokens=True)[0]
    caption = CLOTHES_RE.sub(" ", caption)
    caption = re.sub(r"\s{2,}", " ", caption).strip(" ,.;")
    print(caption)


if __name__ == "__main__":
    main()
