# Wan2.2-lora

LoRA своего лица для **Wan 2.2 14B** и вставка себя в короткие ролики через **Wan 2.2 Animate**. Всё работает на RunPod: модели и окружение лежат на Network Volume, GPU арендуется только на время работы.

| Скрипт | Что делает | Статус |
|---|---|---|
| `bin/setup.sh` | Ставит всё на volume один раз; на новом поде проверяет и пропускает готовое | ✅ готов |
| `bin/comfyui.sh` | Запускает ComfyUI на порту 8188 с моделями с volume | ✅ готов |
| `bin/train_lora.sh` | Фото → LoRA (подписи, кэш, обучение, превью по эпохам) | ⏳ следующий |
| `bin/make_video.sh` | Ролик 5 с + LoRA → ты вместо выбранного человека, со звуком оригинала | ⏳ потом |

Схема всего процесса: [`docs/pipeline.html`](docs/pipeline.html) (скачать и открыть в браузере).

## Первый запуск

**1. Под.** Storage → твой volume → **Configure Pod with volume**:
- GPU: самая дешёвая доступная в дата-центре volume. Для установки GPU не нужна, но с ней скрипт заодно проверит CUDA.
- Шаблон: **RunPod PyTorch**.
- Container Disk: **40 ГБ**. Там временный кэш пакетов, потом и модель для подписей к фото.
- Expose TCP Ports: **22** (SSH и rsync), HTTP Ports: **8188** (ComfyUI).
- Переменная `HF_TOKEN` — по желанию: модели публичные, токен только поднимает лимиты.

**2. Скрипты на volume** (в терминале пода):
```bash
git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
```

**3. Установка**, внутри `tmux`, чтобы обрыв SSH её не остановил:
```bash
tmux new -s setup
bash /workspace/Wan2.2-lora/bin/setup.sh
```
Первый раз занимает 20–60 минут, почти всё время уходит на скачивание ~101 ГБ моделей. Если что-то оборвалось, просто запусти ещё раз: скачанное не качается заново.

**4.** Готово → **Terminate** пода. Volume со всем содержимым остаётся.

## На каждом новом поде
```bash
git -C /workspace/Wan2.2-lora pull          # fresh scripts
bash /workspace/Wan2.2-lora/bin/setup.sh    # ~1 min: only apt packages for the new container
```

## Флаги `setup.sh`
| Флаг | Что делает |
|---|---|
| *(без флагов)* | Полная установка или быстрая проверка |
| `--no-models` | Только софт, без скачивания моделей |
| `--verify` | Глубокая проверка: CUDA в обоих venv, загрузка всех нод ComfyUI |
| `--only STEP` | Один шаг: `system`, `uv`, `python`, `musubi`, `comfyui`, `models`, `verify` |

Логи каждого запуска: `/workspace/logs/setup-*.log`.

## Что ставится

| Что | Куда | Размер |
|---|---|---|
| uv + Python 3.12 | `/workspace/.local/bin`, `/workspace/.python` | ~0.1 ГБ |
| musubi-tuner + torch 2.11 (CUDA 12.8) | `/workspace/musubi-tuner`, `/workspace/venvs/musubi` | ~7 ГБ |
| ComfyUI v0.46.0 + 4 пакета нод | `/workspace/ComfyUI`, `/workspace/venvs/comfyui` | ~9 ГБ |
| Модели (список: `config/models.tsv`) | `/workspace/models` | ~101 ГБ |

Модели:

| Модель | Размер | Для чего |
|---|---|---|
| Wan 2.2 T2V 14B fp16, high + low noise | 57.2 ГБ | обучение LoRA, T2V, референс-картинки |
| umT5-XXL bf16 `.pth` | 11.4 ГБ | текстовый энкодер для musubi |
| umT5-XXL fp8 | 6.7 ГБ | текстовый энкодер для ComfyUI |
| Wan 2.1 VAE | 0.3 ГБ | общий |
| LightX2V 4-step LoRA для T2V, high + low | 2.5 ГБ | быстрая генерация |
| Wan 2.2 Animate 14B int8 | 18.4 ГБ | замена человека в ролике |
| Animate relight LoRA, LightX2V I2V LoRA, CLIP vision H | 3.4 ГБ | для Animate |
| YOLOv10m, ViTPose-L, SAM 2.1 | 1.6 ГБ | поиск человека, поза, маска |

Итого на volume 150 ГБ занято около 118 ГБ, остаётся ~30 ГБ на работу.

## Структура volume
```
/workspace/
├── Wan2.2-lora/      # this repo: bin/, config/
├── models/           # all models; ComfyUI runs with --models-directory here
├── jobs/             # train/<name>/, video/<job>/
├── musubi-tuner/  ComfyUI/  venvs/  .python/  .local/
├── logs/  .state/
```

## Версии
Все версии зафиксированы в `config/versions.sh`: Python, uv, torch, коммит musubi-tuner, тег ComfyUI, коммиты пакетов нод. Чтобы обновить: поменять там, закоммитить, на поде сделать `git pull` и `setup.sh`.

torch собран под CUDA 12.8: такие сборки работают на любом драйвере RunPod серий 12.x и 13.x, поэтому venv не ломаются при переезде на другой хост.

## Заметки для следующих скриптов
- В musubi `--offload_inactive_dit` работает только **без** `--blocks_to_swap`. При выгрузке неактивной модели нужно примерно 42 ГБ RAM, это стоит проверить на поде с A40.
- musubi не принимает веса `fp8_scaled`, поэтому для обучения скачиваются fp16.
- Для замены человека нужен Wan 2.2 Animate (v1). Wan Animate 2 только переносит движение и генерирует фон по промпту; это кандидат на «вариант Б» вместо VACE (+16.7 ГБ).
