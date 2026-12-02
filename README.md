# Wan2.2-lora

LoRA своего лица для **Wan 2.2 14B** и вставка себя в короткие ролики через **Wan 2.2 Animate**. Всё работает на **одноразовом поде RunPod**: под создаётся на одну сессию, `setup.sh` ставит всё за ~10 минут, а всё ценное (фото, подготовленные ролики, LoRA, результаты) хранится у тебя на компьютере. Network Volume не нужен — можно брать A40 в любом регионе, где она свободна.

| Скрипт | Что делает | Статус |
|---|---|---|
| `bin/setup.sh` | Ставит всё на под (~10 мин); повторный запуск пропускает готовое | ✅ готов |
| `bin/comfyui.sh` | Запускает ComfyUI на порту 8188 с моделями из `/workspace/models` | ✅ готов |
| `bin/train_lora.sh` | Фото → LoRA (подписи, кэш, обучение, превью по эпохам) | ✅ готов |
| `bin/make_video.sh` | Ролик 5 с + LoRA → ты вместо выбранного человека, со звуком оригинала | ✅ готов |
| `bin/comfy.py` | Собирает графы ComfyUI в коде и запускает их без интерфейса (для `make_video.sh`) | ✅ готов |

Схема всего процесса: [`docs/pipeline.html`](docs/pipeline.html) (скачать и открыть в браузере).
**Полное руководство для новичка** — запуск пода, все папки деревом, где менять промпты, все параметры, проблемы: [`docs/manual.md`](docs/manual.md) (то же с оглавлением и кнопками копирования: `docs/manual.html`, открыть в браузере).
Короткая шпаргалка по шагам: [`docs/step-by-step.md`](docs/step-by-step.md).

## Сессия на поде (каждый раз одинаково)

**1. Под.** Pods → Deploy:
- GPU **A40 / RTX A6000 / L40S** (48 ГБ), любой регион; фильтр **CUDA Versions 12.8+**.
- Шаблон **Runpod PyTorch** (Ubuntu 22.04 или 24.04).
- Диск под `/workspace` — **200 ГБ** (установка 118 ГБ + модель для подписей 17 ГБ + работа).
- Expose TCP **22** (SSH, rsync), HTTP **8188** (ComfyUI). По желанию переменная `HF_TOKEN`.

**2. Установка** (на поде; команды вводить по одной, не вставлять пачкой):
```bash
git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
tmux new -s work
bash /workspace/Wan2.2-lora/bin/setup.sh
```
~10 минут: два venv с torch и ~102 ГБ моделей (~1 ГБ/с с Hugging Face). Оборвалось — запусти ещё раз, готовое пропускается. Второй `setup.sh` одновременно не запустится.

**3. Работа** — обучение и/или ролики (ниже). **4. Скачать результаты к себе → Terminate.** После Terminate на поде не остаётся ничего.

## Обучение LoRA

Под: **A40 / RTX A6000 / L40S** (48 ГБ), после `setup.sh`:

**1. Фото на под** (с твоего компьютера). 20–30 фото, разные ракурсы, свет, фон и одежда, на фото только ты. Подписи `.txt` с тем же именем по желанию: каких нет, скрипт напишет сам.
```bash
rsync -avP photos/ pod:/workspace/jobs/train/NAME/images/
```

**2. Подписи и проверка** (по желанию, но полезно):
```bash
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name NAME --trigger WORD --caption-only
rsync -avP pod:/workspace/jobs/train/NAME/images/*.txt ./photos/     # check and fix at home
rsync -avP ./photos/*.txt pod:/workspace/jobs/train/NAME/images/
```
Подписи пишет Qwen2.5-VL: описывает одежду, причёску, позу, фон и свет, но не черты лица. Скрипт ставит триггер-слово первым. Модель для подписей (16.6 ГБ) скачивается в `~/.cache`; после подписей её можно удалить: `rm -rf ~/.cache/captioner`.

**3. Обучение** (в `tmux`):
```bash
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name NAME --trigger WORD
```
- Одна LoRA учится сразу для обеих моделей Wan 2.2: high noise и low noise.
- Каждые 5 эпох сохраняется чекпоинт и 3 превью (портрет, город ночью, «ниндзя» — проверка, что причёску и одежду можно менять). Превью рисует low noise модель.
- Если под оборвался, та же команда продолжит с последней сохранённой эпохи.
- Триггер запоминается в `jobs/train/NAME/job.env`, потом `--trigger` можно не писать.

**4. Выбор эпохи.** Скачай превью и выбери эпоху, где лицо уже похоже, а одежда и фон ещё слушаются промпта:
```bash
rsync -avP pod:/workspace/jobs/train/NAME/output/sample/ ./previews/NAME/
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name NAME --pick 25
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name NAME --pick 40 --as NAME_e40   # optional: keep another epoch
rsync -avP pod:/workspace/models/loras/NAME/ ./loras/NAME/              # backup at home
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name NAME --clean       # free disk space
```
LoRA публикуется в `/workspace/models/loras/NAME/NAME.safetensors` вместе с `info.json` (триггер, эпоха, настройки). В ComfyUI её ставят на **обе** ветки, high и low, сила 0.8–1.0.

**Несколько LoRA подряд:** файл со строками `NAME TRIGGER`, затем `train_lora.sh --queue file.txt`. Если одна упадёт, очередь пойдёт дальше.

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--epochs` / `--save-every` | 40 / 5 | эпохи и как часто сохранять чекпоинт и превью |
| `--lr` | 2e-4 | скорость обучения |
| `--dim` / `--alpha` | 32 / 16 | размер LoRA |
| `--resolution` | 960 | размер фото при обучении |
| `--repeats` | 1 | сколько раз каждое фото за эпоху |
| `--shift` | 3.0 | discrete flow shift |
| `--mem` | auto | `gpu` (обе модели в VRAM, нужно 48 ГБ), `offload`, `swap:N` для карт на 24 ГБ |
| `--no-previews`, `--recache`, `--restart`, `--dry-run` | | без превью; пересчитать кэш; учить заново; только показать команды |

Свои промпты для превью: `jobs/train/NAME/preview_prompts.txt`, по строке на промпт, `{trigger}` заменится на триггер. Формат опций musubi: `--w 640 --h 832 --f 1 --d 42 --s 20`.

## Ролик с тобой

Под с 48 ГБ, как для обучения. Подготовку роликов (шаг 1–2) делай **дома**, она бесплатная. ComfyUI запускается сам в фоне при первой задаче и остаётся работать: следующие ролики не ждут загрузки моделей. Остановить: `make_video.sh --stop`.

**1. Подготовка дома** (нужен только ffmpeg; ролик любого формата кладётся в папку задачи как `clip.*`):
```bash
mkdir -p ~/wan/ws/jobs/video/test01 && cp my_clip.mp4 ~/wan/ws/jobs/video/test01/clip.mp4
cd ~/workspace/github/Wan2.2-lora
WORKSPACE=~/wan/ws bash bin/make_video.sh test01 --prep --lora NAME     # --start 12 --max-seconds 5 to cut a part
```

**2. Выбор человека** — открыть `~/wan/ws/jobs/video/test01/pick.html` в браузере.
Скрипт приводит ролик к 16 кадрам/с и размеру ~832×480 (с `--hq` — ~1280×720) с сохранением пропорций, отдельно сохраняет звук. Открой `pick.html` в браузере: **клик** по человеку, которого заменить (зелёная точка), **Shift+клик** по соседу, если люди стоят близко (красная). Страница сама соберёт команду.

**3. Замена** (на поде; перед этим отправить подготовленные задания и LoRA, см. `docs/step-by-step.md`):
```bash
# reference picture made from your LoRA (outfit via --ref-prompt)
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 412,230 --lora NAME --ref-prompt "black leather jacket, jeans"
# or your own full-body photo as the reference
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 412,230 --ref /workspace/my_photo.jpg
rsync -avP pod:/workspace/jobs/video/test01/out.mp4 pod:/workspace/jobs/video/test01/compare.mp4 pod:/workspace/jobs/video/test01/check_mask.png ./
```
- `out.mp4` — результат со звуком оригинала, `compare.mp4` — оригинал и результат рядом.
- `check_mask.png`, `check_pose.png`, `check_face.png` — первый кадр: кого заменили (чёрная область), найденная поза, лицо. Если заменили не того — поставь точку точнее или добавь `--not`.
- Референс сохраняется как `ref.png` и переиспользуется. Новый — через `--ref-prompt`; выбрать из нескольких: `--refs --lora NAME --ref-prompt "..." --count 4`, потом `--ref refs/ref_03.png`.

**Как это устроено** (`bin/comfy.py`, граф по официальному шаблону ComfyUI для Wan 2.2 Animate):
1. SAM2 по твоей точке ведёт выбранного человека через весь ролик (маска).
2. Всё, кроме этого человека, закрашивается, и только потом ViTPose ищет позу и лицо: детектор не перескочит на соседа.
3. Wan 2.2 Animate в режиме замены: фон из оригинала, на месте маски — персонаж с референса, движения из позы. LightX2V (6 шагов) + relight LoRA под освещение сцены.
4. Ролики длиннее 81 кадра генерируются кусками по 77 кадров, каждый следующий продолжает движение с 5 последних кадров.
5. Кадры + звук оригинала → mp4 через ffmpeg.

**Очередь:** файл, где каждая строка — аргументы одной задачи, затем `make_video.sh --queue file.txt`:
```
test01 --point 412,230 --lora me_v1 --ref-prompt "orange ninja jumpsuit, spiky blond hair"
test02 --point 300,180 --not 520,200 --lora me_v1
```

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--hq` | 480p | подготовить ролик в ~720p (в ~2.5 раза дольше) |
| `--fps` / `--start` / `--max-seconds` | 16 / 0 / 10 | частота кадров, откуда и сколько секунд брать |
| `--seed` / `--steps` | 42 / 6 | другой сид — другой вариант |
| `--relight` | 1.0 | подгонка света персонажа под сцену (0 — выкл.) |
| `--identity X` | выкл. | эксперимент: твоя LoRA поверх модели Animate (0.3–0.6) |
| `--fast` | | референсы за 4 шага вместо 20 |
| `--keep-frames`, `--dry-run` | | оставить PNG-кадры; только записать граф в `logs/` |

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

Итого около 118 ГБ, поэтому диск пода — 200 ГБ.

## Структура `/workspace` на поде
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
- В musubi `--offload_inactive_dit` работает только **без** `--blocks_to_swap`. На 48 ГБ ни то, ни другое не нужно: обе модели в fp8 (~30 ГБ) помещаются в VRAM, это режим `--mem gpu`.
- musubi не принимает веса `fp8_scaled`, поэтому для обучения скачиваются fp16 и квантуются на лету (`--fp8_base --fp8_scaled`).
- Формат LoRA от musubi (`lora_unet_*`) ComfyUI читает напрямую, конвертировать не нужно.
- Для замены человека нужен Wan 2.2 Animate (v1). Wan Animate 2 только переносит движение и генерирует фон по промпту; это кандидат на «вариант Б» вместо VACE (+16.7 ГБ).
