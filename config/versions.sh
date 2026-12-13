# Pinned versions for the whole pipeline. Sourced by bin/lib.sh.
# To upgrade something: change it here, commit, then re-run bin/setup.sh on a pod.

PYTHON_VERSION=3.12
UV_VERSION=0.13.9                 # 2026-11-17

# CUDA 12.8 wheels run on any driver from the 12.x and 13.x series,
# so the venvs keep working no matter which RunPod host the pod lands on.
TORCH_INDEX_URL=https://download.pytorch.org/whl/cu128
TORCH_VERSION=2.11.0
TORCHVISION_VERSION=0.26.0
TORCHAUDIO_VERSION=2.11.0

HF_HUB_VERSION=1.32.0             # same as musubi-tuner pins; provides the `hf` CLI + hf_xet

MUSUBI_REPO=https://github.com/kohya-ss/musubi-tuner.git
MUSUBI_REF=f8a1b03794a49239a3539015075f5123d6c07d66   # 2026-09-27, musubi-tuner 0.3.6

COMFY_REPO=https://github.com/Comfy-Org/ComfyUI.git
COMFY_REF=v0.46.0                 # 2026-11-18, native WanAnimateToVideo + int8_convrot weights

# FaceFusion: face-only swap (bin/face_swap.sh). Runs in its own venv, no torch needed.
FACE_FUSION_REPO=https://github.com/facefusion/facefusion.git
FACE_FUSION_REF=3.9.2             # 2026-10-26
ONNXRUNTIME_GPU_VERSION=1.24.4    # CUDA 12 build that FaceFusion 3.9.2 installs for cuda@12

# Captioning model for train_lora.sh (musubi's caption_images_by_qwen_vl.py).
# Downloaded on demand to the container disk, NOT to the volume (16.6 GB).
CAPTIONER_REPO=Comfy-Org/Qwen-Image_ComfyUI
CAPTIONER_PATH=split_files/text_encoders/qwen_2.5_vl_7b.safetensors
CAPTIONER_SIZE=16584415576

# ComfyUI custom node packs needed by the Wan 2.2 Animate "replace a person" workflow.
# Format: "dir_name|git_url|commit"
COMFY_NODES=(
  "ComfyUI-KJNodes|https://github.com/kijai/ComfyUI-KJNodes.git|4d6f027c23991aef33698a5c8c57452111df4cdb"
  "ComfyUI-segment-anything-2|https://github.com/kijai/ComfyUI-segment-anything-2.git|0c35fff5f382803e2310103357b5e985f5437f32"
  "ComfyUI-WanAnimatePreprocess|https://github.com/kijai/ComfyUI-WanAnimatePreprocess.git|0e0b6a2a555625acf4d4aefb780e27d06937132f"
  "ComfyUI-VideoHelperSuite|https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git|4d907bee61e92c2e65af3bd6383a4e4d356126d1"
  "ComfyUI-ControlNet-Aux|https://github.com/Fannovel16/comfyui_controlnet_aux.git|c2655d2970d810d8a3d71deed204cdf416b66132"
)

# Small HF repos for the photo-undress helpers (bin/clothes_mask.py, bin/describe.py).
AUX_SEGFORMER_REPO=mattmdjaga/segformer_b2_clothes
AUX_FLORENCE_REPO=microsoft/Florence-2-base
