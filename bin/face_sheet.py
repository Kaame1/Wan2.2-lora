#!/usr/bin/env python3
"""Extract frames from a clip, detect faces (YuNet), build a contact sheet + faces.json.

The web panel shows face_sheet.jpg in its point picker; a click is mapped back to a
(frame, face) pair by bin/webapp_pipelines.py. Run with the FaceFusion venv:
  /workspace/venvs/facefusion/bin/python bin/face_sheet.py ...
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np


def image_dims(path: Path):
    img = cv2.imread(str(path))
    return (img.shape[1], img.shape[0]) if img is not None else None


def trim(video: Path, start: int, max_seconds: int, out: Path) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(start), "-i", str(video)]
    if max_seconds > 0:
        cmd += ["-t", str(max_seconds)]
    cmd += ["-c:v", "libx264", "-crf", "12", "-preset", "fast", "-c:a", "aac", "-b:a", "192k", str(out)]
    subprocess.run(cmd, check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--video", required=True, type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--model", required=True, type=Path, help="YuNet ONNX face detector")
    ap.add_argument("--sources", nargs="*", default=[], type=Path, help="source face photos (for warnings)")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--max-seconds", type=int, default=0)
    ap.add_argument("--count", type=int, default=9, help="frames to sample")
    ap.add_argument("--columns", type=int, default=3)
    ap.add_argument("--cell-width", type=int, default=360)
    a = ap.parse_args()

    a.out_dir.mkdir(parents=True, exist_ok=True)
    for src in a.sources:
        dims = image_dims(src)
        if not dims:
            print(f"WARNING: cannot read source photo {src}", flush=True)
            continue
        w, h = dims
        long_side = max(w, h)
        if long_side < 512:
            print(f"WARNING: source photo {src.name} is {w}x{h} (<512) - the face will be blurry", flush=True)
        elif long_side < 768:
            print(f"warning: source photo {src.name} is {w}x{h} (<768) - a larger photo is better", flush=True)

    # Always re-encode to face_in.mp4: normalizes rotation/fps and makes frame indices
    # match exactly what FaceFusion will process.
    target = a.out_dir / "face_in.mp4"
    print(f"preparing {a.video.name} (start {a.start}, max {a.max_seconds or 'all'}s)", flush=True)
    trim(a.video, a.start, a.max_seconds, target)

    cap = cv2.VideoCapture(str(target))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    if not width or not height:
        sys.exit(f"cannot read video: {target}")
    if width < 480 or height < 480:
        print(f"WARNING: video is {width}x{height} (<480) - faces will be small", flush=True)

    count = max(1, min(a.count, total or a.count))
    if total <= 0:
        indices = list(range(count))
    elif count == 1:
        indices = [0]
    else:
        indices = [round(i * (total - 1) / (count - 1)) for i in range(count)]

    detector = cv2.FaceDetectorYN.create(str(a.model), "", (width, height), 0.6, 0.3, 5000)
    detector.setInputSize((width, height))

    frames = []
    for index in indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, frame = cap.read()
        if not ok:
            continue
        _, faces = detector.detect(frame)
        found = []
        if faces is not None:
            for row in faces:
                x, y, w, h = (int(v) for v in row[:4])
                found.append({"box": [x, y, w, h], "score": float(row[-1])})
        found.sort(key=lambda f: f["box"][2] * f["box"][3], reverse=True)
        frames.append({"index": index, "faces": found, "image": frame})
    cap.release()
    if not frames:
        sys.exit("no frames read from the video")

    cols = max(1, a.columns)
    rows = (len(frames) + cols - 1) // cols
    cell_w = max(160, a.cell_width)
    cell_h = int(round(cell_w * height / width))
    sheet = np.full((rows * cell_h, cols * cell_w, 3), 32, np.uint8)
    data = {"target": str(target.resolve()), "width": width, "height": height, "frames": []}

    for i, fr in enumerate(frames):
        r, c = divmod(i, cols)
        x0, y0 = c * cell_w, r * cell_h
        sheet[y0:y0 + cell_h, x0:x0 + cell_w] = cv2.resize(fr["image"], (cell_w, cell_h))
        sx, sy = cell_w / width, cell_h / height
        entry = {"index": fr["index"], "faces": []}
        for pos, face in enumerate(fr["faces"]):
            bx, by, bw, bh = face["box"]
            box = [int(x0 + bx * sx), int(y0 + by * sy), int(bw * sx), int(bh * sy)]
            cv2.rectangle(sheet, (box[0], box[1]), (box[0] + box[2], box[1] + box[3]), (0, 255, 0), 2)
            cv2.putText(sheet, str(pos), (box[0] + 3, box[1] + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (0, 255, 0), 2)
            entry["faces"].append({"pos": pos, "box": face["box"], "sheet_box": box, "score": face["score"]})
        cv2.putText(sheet, f"frame {fr['index']}", (x0 + 6, y0 + cell_h - 8), cv2.FONT_HERSHEY_SIMPLEX,
                    0.5, (255, 255, 255), 1)
        data["frames"].append(entry)

    (a.out_dir / "faces.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    cv2.imwrite(str(a.out_dir / "face_sheet.jpg"), sheet)
    total_faces = sum(len(f["faces"]) for f in data["frames"])
    print(f"face sheet: {a.out_dir / 'face_sheet.jpg'} ({len(frames)} frames, {total_faces} faces)", flush=True)
    if total_faces == 0:
        print("WARNING: no faces detected - try another clip or check the video", flush=True)


if __name__ == "__main__":
    main()
