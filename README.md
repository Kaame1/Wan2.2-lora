# Wan2.2-lora

LoRA своего лица для **Wan 2.2 14B** и вставка себя в короткие ролики через **Wan 2.2 Animate**. Всё работает на **одноразовом поде RunPod**: под создаётся на одну сессию, `setup.sh` ставит всё за ~10 минут, а всё ценное (фото, подготовленные ролики, LoRA, результаты) хранится у тебя на компьютере. Network Volume не нужен — можно брать A40 в любом регионе, где она свободна.

| Скрипт | Что делает | Статус |
|---|---|---|
| `bin/setup.sh` | Ставит всё на под (~10 мин); повторный запуск пропускает готовое | ✅ готов |
| `bin/comfyui.sh` | Запускает ComfyUI на порту 8188 с моделями из `/workspace/models` | ✅ готов |
| `bin/train_lora.sh` | Фото → LoRA (подписи, кэш, обучение, превью по эпохам) | ✅ готов |
| `bin/make_video.sh` | Ролик 5 с + LoRA → ты вместо выбранного человека, со звуком оригинала | ✅ готов |
| `bin/face_swap.sh` | Только лицо в ролике → её лицо (FaceFusion); тело, одежда, фон и повороты головы из оригинала | ✅ готов |
| `bin/undress.sh` | Фото → то же фото без одежды (маска кистью + SDXL inpaint), для референса Animate | ✅ готов |
| `bin/webapp.sh` | Веб-панель на поде: установка этапов, загрузка, выбор лица/маска, прогресс, результат | ✅ готов |
| `bin/make_t2v.sh` | Текст → видео (Wan 2.2 T2V, ~5 с, без звука) | ✅ готов |
| `bin/comfy.py` | Собирает графы ComfyUI в коде и запускает их без интерфейса (для `make_video.sh`) | ✅ готов |

Схема всего процесса: [`docs/pipeline.html`](docs/pipeline.html) (скачать и открыть в браузере).
**Полное руководство для новичка** — запуск пода, все папки деревом, где менять промпты, все параметры, проблемы: [`docs/manual.md`](docs/manual.md) (то же с оглавлением и кнопками копирования: `docs/manual.html`, открыть в браузере).
Короткая шпаргалка по шагам: [`docs/step-by-step.md`](docs/step-by-step.md).
**Быстрый старт** (поднять под и сделать результат за минимум команд): [`QUICKSTART.md`](QUICKSTART.md).
**Три сценария подробно** (только лицо / раздеть фото / раздеть в видео) — [`docs/stages.md`](docs/stages.md), с оглавлением и кнопками копирования: [`docs/stages.html`](docs/stages.html) (открыть в браузере).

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

## Только лицо (без замены тела)

Если нужно поменять **только лицо**, а тело, одежда, фон и движения остаются из оригинала — это FaceFusion, а не Animate. Повороты головы (roll/pitch/yaw) наследуются автоматически, звук сохраняется. LoRA не нужна: достаточно 1–3 фото лица.

```bash
# на поде, после setup.sh; clip.mp4 и source.jpg уже в папке задания
bash /workspace/Wan2.2-lora/bin/face_swap.sh test01              # качество по умолчанию
bash /workspace/Wan2.2-lora/bin/face_swap.sh test01 --hq         # 512 boost + gpen_bfr_512
bash /workspace/Wan2.2-lora/bin/face_swap.sh test01 --fast       # быстрый черновик
bash /workspace/Wan2.2-lora/bin/face_swap.sh test01 --start 12 --max-seconds 25
rsync -avP pod:/workspace/jobs/video/test01/face_out.mp4 pod:/workspace/jobs/video/test01/face_compare.mp4 ./
```

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--source IMG …` | `source.*`/`face.*` в папке | фото лица-источника (1–3) |
| `--target FILE` | `clip.*` в папке | ролик |
| `--hq` / `--fast` | — | 512 boost + `gpen_bfr_512` / `inswapper_128` + `gfpgan_1.4` |
| `--face-position N` | 0 | какое лицо на опорном кадре (0 = самое крупное) |
| `--reference-frame N` | 0 | номер опорного кадра |
| `--selector` | `reference` | `reference` (одно лицо), `one`, `many` (все) |
| `--model` | `hyperswap_1a_256` | модель свопа: `inswapper_128` часто ближе к источнику |
| `--weight` | 1.0 | сила свопа (0–1) |
| `--enhancer` / `--blend` | `gpen_bfr_512` / 80 | улучшайзер и его blend; `none` — без него |
| `--mask-types` | `box occlusion` | маска лица: `box`, `occlusion`, `region` |
| `--start` / `--max-seconds` | 0 / 0 | вырезать кусок (0 — весь ролик) |
| `--scale` | 1.0 | масштаб выхода (1.0 — как в оригинале) |
| `--nsfw-check` | выкл. | включить NSFW-проверку FaceFusion (по умолчанию отключена: иначе на откровенных роликах молча выходит с кодом 1) |
| `--queue FILE` / `--dry-run` | | очередь заданий / только показать команду |

Выход: `face_out.mp4` (со звуком), `face_compare.mp4` (до/после), `face_check.png` (первый кадр).

В **веб-панели** для этого сценария приложение само делает контактный лист из 9 кадров, находит
лица (YuNet) и даёт кликнуть нужное — в любом кадре. Если фото лица меньше 512 px, в логе
подготовки будет предупреждение о низком разрешении.

**Волосы и макияж.** FaceFusion меняет только лицо: волосы остаются от видео, поэтому блондинка
в ролике останется блондинкой, даже если на фото тёмные волосы. Макияж переносится с фото, но
enhancer его сглаживает — для сохранения ставь `--weight 1.0`, `--enhancer codeformer --blend 60`
или `--no-enhancer`. Перенести волосы и одежду целиком умеет Animate (сценарий 3), а не face-only.

## Раздеть фото (референс для Animate)

Если нужно, чтобы в ролике человек был без одежды, проще всего раздеть **фото** и подать его как `--ref`:

```bash
# дома: фото в папку задания
cp her_full_body.jpg ~/wan/ws/jobs/video/test01/photo.jpg
# на поде: авто-маска одежды + авто-промпт + ControlNet позы
bash /workspace/Wan2.2-lora/bin/undress.sh test01 --auto-mask --auto-prompt --count 4
# -> jobs/video/test01/undressed.png (+ undressed_01..04.png)
# затем это фото идёт референсом:
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 412,230 --ref /workspace/jobs/video/test01/undressed.png
```

Авто-маска (Segformer) сама находит одежду и сумку; авто-промпт (Qwen2.5-VL) описывает фото;
ControlNet OpenPose держит скелет, чтобы руки/поза не уезжали. Маску можно поправить кистью
в `mask.html` (или в веб-панели).

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--auto-mask` | выкл. | маска одежды Segformer (в `--prep` тоже) |
| `--auto-prompt` | выкл. | промпт из фото через Qwen2.5-VL |
| `--no-controlnet` | ControlNet вкл. | отключить контроль позы |
| `--controlnet-strength` | 0.7 | сила ControlNet |
| `--long-side` | 1280 | разрешение inpaint (длинная сторона) |
| `--dilate` | 12 | расширить авто-маску, px |
| `--no-skin-match` | подгонка вкл. | отключить подгонку цвета кожи тела под лицо |
| `--prompt` | авто/стандартный | что нарисовать в маске |
| `--count` | 4 | сколько вариантов |
| `--steps` / `--cfg` | 30 / 7.0 | качество/следование промпту |
| `--grow` | 6 | расширить маску в inpaint, px |
| `--seed` / `--denoise` | 42 / 1.0 | другой вариант / сила перерисовки |

## Текст → видео (T2V)

```bash
bash bin/setup.sh --stage t2v          # ComfyUI + Wan 2.2 T2V (~67 ГБ)
bash bin/make_t2v.sh test01 --prompt "nude woman, natural body, soft light, wooden wall" --hq
# -> jobs/video/test01/out.mp4 (5 с, без звука)
```

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--prompt` | — | английский промпт (обязателен) |
| `--seconds` | 5 | длина, макс. 5 с (один кусок 81 кадр) |
| `--hq` | 480p | 720p (медленнее) |
| `--seed` / `--steps` | 42 / 4 | вариант / шаги (4 = LightX2V) |
| `--negative` | стандартный | негатив (уже включает «clothes, censored…») |
| `--lora` / `--lora-strength` | — / 1.0 | NSFW-LoRA или LoRA лица |

Базовая Wan 2.2 наготу понимает, но анатомия нестабильна. Для надёжного NSFW положи
LoRA для Wan 2.2 T2V в `models/loras/NAME/NAME.safetensors` и укажи `--lora NAME`.
Ролики длиннее 5 с пока делаются кусками и склеиваются.

## Веб-панель (всё в браузере)

Вместо команд — страница на поде. Она ставит нужный этап, принимает файлы, даёт выбрать лицо
кликом и нарисовать маску, показывает прогресс и результат.

```bash
# на поде
tmux new -s web
WEB_TOKEN='придумай-токен' bash /workspace/Wan2.2-lora/bin/webapp.sh
# RunPod: Expose HTTP port 8000 -> открыть https://<POD_ID>-8000.proxy.runpod.net/
```

Сценарии и команды для панели лежат в `bin/webapp_pipelines.py`. Подробно: [`docs/webapp.md`](docs/webapp.md).

## Флаги `setup.sh`
| Флаг | Что делает |
|---|---|
| *(без флагов)* | Полная установка или быстрая проверка |
| `--stage STAGE` | Что ставить: `face`, `photo`, `video`, `full` (см. таблицу ниже) |
| `--face-only` | = `--stage face` |
| `--undress-only` | = `--stage photo` |
| `--animate-only` | = `--stage video` |
| `--no-models` | Только софт, без скачивания моделей |
| `--verify` | Глубокая проверка: CUDA, загрузка нод ComfyUI, наличие моделей |
| `--only STEP` | Один шаг: `system`, `uv`, `python`, `musubi`, `comfyui`, `facefusion`, `models`, `aux`, `verify` |

**Этапы установки** (качается только нужное):

| Этап | Что ставится | Модели | Диск | GPU |
|---|---|---|---|---|
| `face` | FaceFusion | FaceFusion (~2 ГБ) | ~3 ГБ | 24 ГБ хватит |
| `photo` | ComfyUI + SDXL inpaint | Juggernaut XL | ~30 ГБ | 24 ГБ |
| `video` | ComfyUI + Animate + SDXL | Animate-набор + SDXL | ~50 ГБ | 48 ГБ |
| `t2v` | ComfyUI + Wan 2.2 T2V | T2V 14B + LightX2V | ~67 ГБ | 48 ГБ |
| `full` | всё + musubi (обучение LoRA) | все | ~138 ГБ | 48 ГБ |

`photo` — только раздеть фото. `video` — раздеть в видео (референс из `photo`). `t2v` — генерация видео по тексту. `full` нужен для обучения LoRA и генерации референсов из LoRA (`--refs`).

Логи каждого запуска: `/workspace/logs/setup-*.log`.

## Что ставится

| Что | Куда | Размер |
|---|---|---|
| uv + Python 3.12 | `/workspace/.local/bin`, `/workspace/.python` | ~0.1 ГБ |
| musubi-tuner + torch 2.11 (CUDA 12.8) | `/workspace/musubi-tuner`, `/workspace/venvs/musubi` | ~7 ГБ |
| ComfyUI v0.46.0 + 5 пакетов нод | `/workspace/ComfyUI`, `/workspace/venvs/comfyui` | ~9 ГБ |
| FaceFusion 3.9.2 + onnxruntime-gpu | `/workspace/facefusion`, `/workspace/venvs/facefusion` | ~2 ГБ |
| Модели (список: `config/models.tsv`) | `/workspace/models` | ~114 ГБ |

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
| Juggernaut XL v9 (SDXL) | 7.1 ГБ | inpainting: раздеть фото под референс |
| ControlNet OpenPose SDXL | 5.0 ГБ | сохранять позу при inpaint |
| Segformer clothes + Qwen2.5-VL-3B | 7.6 ГБ | авто-маска одежды и авто-промпт по фото |

Итого около 138 ГБ, поэтому диск пода — 200 ГБ.

## Структура `/workspace` на поде
```
/workspace/
├── Wan2.2-lora/      # this repo: bin/, config/
├── models/           # all models; ComfyUI runs with --models-directory here
├── jobs/             # train/<name>/, video/<job>/
├── musubi-tuner/  ComfyUI/  facefusion/  venvs/  .python/  .local/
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
