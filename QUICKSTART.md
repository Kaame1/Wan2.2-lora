# Быстрый старт

Короткая шпаргалка: поднять под, поставить нужное и сделать результат. Подробно — в
[`README.md`](README.md), [`docs/manual.md`](docs/manual.md) и [`docs/stages.html`](docs/stages.html).

## 1. Под (RunPod)

Pods → Deploy:
- GPU **A40** (48 ГБ); для «только лицо» хватит 24 ГБ;
- шаблон **RunPod PyTorch**, CUDA 12.8+;
- диск `/workspace`: **50 ГБ** (лицо/фото), **100 ГБ** (видео/T2V), **200 ГБ** (всё + LoRA);
- Expose TCP **22**, HTTP **8000** (панель), по желанию **8188** (ComfyUI).

```bash
ssh pod
tmux new -s work
git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
```

## 2. Установка (только нужный этап)

```bash
bash /workspace/Wan2.2-lora/bin/setup.sh --face-only     # только лицо, ~3 ГБ
bash /workspace/Wan2.2-lora/bin/setup.sh --undress-only  # раздеть фото, ~30 ГБ
bash /workspace/Wan2.2-lora/bin/setup.sh --animate-only  # раздеть в видео, ~50 ГБ
bash /workspace/Wan2.2-lora/bin/setup.sh --stage t2v     # текст → видео, ~67 ГБ
bash /workspace/Wan2.2-lora/bin/setup.sh                 # всё + обучение LoRA, ~138 ГБ
bash /workspace/Wan2.2-lora/bin/setup.sh --only verify   # проверка
```

Повторный запуск безопасен: готовое пропускается.

## 3. Самый быстрый способ — веб-панель

```bash
tmux new -s web
WEB_TOKEN='придумай-токен' bash /workspace/Wan2.2-lora/bin/webapp.sh
```

RunPod → Edit Pod → **Expose HTTP 8000** → открыть `https://<POD_ID>-8000.proxy.runpod.net/`.

Дальше всё в браузере: «Этапы» → «Установить», «Новое задание» → выбрать сценарий →
загрузить файлы (загрузка и подготовка начнутся сами) → «Запустить» → скачать.

Кнопка «Terminate» работает, если задать `RUNPOD_API_KEY` (RunPod → Settings → API Keys).

## 4. Сценарии без панели

### Только лицо (FaceFusion)

```bash
# дома
mkdir -p ~/wan/ws/jobs/video/p1 && cp clip.mp4 ~/wan/ws/jobs/video/p1/
cp face1.jpg face2.jpg face3.jpg ~/wan/ws/jobs/video/p1/   # переименуй в source1.jpg …
rsync -avP --mkpath ~/wan/ws/jobs/video/p1/ pod:/workspace/jobs/video/p1/

# под
bash /workspace/Wan2.2-lora/bin/face_swap.sh p1 \
  --source source1.jpg source2.jpg source3.jpg --hq --max-seconds 5
# выбрать лицо: --reference-frame 0 --face-position 1
```

### Раздеть фото (SDXL inpaint)

```bash
# под (фото уже в jobs/video/p2/photo.jpg)
bash /workspace/Wan2.2-lora/bin/undress.sh p2 --auto-mask --auto-prompt --count 4
# -> jobs/video/p2/undressed.png
```

### Раздеть в видео (Wan Animate)

```bash
# дома: подготовка
WORKSPACE=~/wan/ws bash bin/make_video.sh p3 --prep --max-seconds 5
# открыть pick.html, кликнуть по человеку, скопировать команду

# под
bash /workspace/Wan2.2-lora/bin/make_video.sh p3 --point X,Y --ref ref.png
# -> jobs/video/p3/out.mp4
```

### Текст → видео (Wan 2.2 T2V)

```bash
bash /workspace/Wan2.2-lora/bin/make_t2v.sh p4 \
  --prompt "nude woman, natural light, photorealistic" --hq --lora nsfw_v1
# -> jobs/video/p4/out.mp4 (5 с, без звука)
```

## 5. Скачать и удалить под

```bash
rsync -avP pod:/workspace/jobs/video/p1/ ./p1-result/
```

Сначала скачай результаты, потом **Terminate** — после него на поде ничего не остаётся.

## 6. Сколько стоит (A40)

| Что | Время | Цена |
|---|---|---|
| setup | 5–15 мин | ~$0.1 |
| лицо, 25 с | 5–10 мин | ~$0.1 |
| раздеть фото, 4 варианта | 3–5 мин | ~$0.1–0.2 |
| раздеть видео, 25 с | 1.5–2.5 ч | ~$1.5–2.5 |
| текст → видео, 5 с | 2–4 мин | ~$0.05–0.1 |

## 7. Частые ошибки

- **`CUDAExecutionProvider` нет** — `bash bin/setup.sh --only facefusion`, затем `--only verify`.
- **FaceFusion молча выходит с кодом 1** — сработал NSFW-фильтр; в обёртке он выключен, включается `--nsfw-check`.
- **«Заменили не того»** — `check_mask.png` (Animate) или клик по другому лицу (FaceFusion).
- **«Не похоже»** — фото крупнее (≥1024 px), другой seed, `--identity 0.5` с LoRA.
- **Долго** — это нормально: Animate 25 с ≈ 2 ч, T2V 5 с ≈ 3 мин.
- **Оборвался SSH** — работа в `tmux`: `tmux attach -t work`.

## 8. Что где лежит

```
~/wan/
├── photos/        фото для LoRA/лица
├── clips/         исходные ролики
├── ws/jobs/video/ задания и результаты
├── loras/         готовые LoRA
└── results/       скачанное
```

Больше команд и флагов — в [`docs/stages.html`](docs/stages.html) (открыть в браузере).
