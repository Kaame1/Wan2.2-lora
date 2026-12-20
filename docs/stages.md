# Четыре сценария: как это работает

Этот файл — подробное руководство по четырём задачам репозитория. Для каждой: что нужно,
как ставить, какие команды, что проверять и сколько это стоит.

| # | Сценарий | Инструмент | Видео | Цена (A40) |
|---|---|---|---|---|
| 1 | Поменять **только лицо** в видео | FaceFusion | любая длина | ~$0.1 за 25 с |
| 2 | **Раздеть фото** | SDXL inpaint | — (фото) | ~$0.05–0.1 |
| 3 | **Раздеть в видео** | Wan 2.2 Animate | 5 с → 25 с → до 1–2 мин | ~$1.5–2.5 за 25 с |
| 4 | **Текст → видео** | Wan 2.2 T2V | ~5 с | ~$0.1–0.2 |

```mermaid
flowchart LR
  subgraph S1["1. Только лицо"]
    A1[clip.mp4 + фото лица] --> B1[FaceFusion] --> C1[face_out.mp4]
  end
  subgraph S2["2. Раздеть фото"]
    A2[фото в полный рост] --> B2[маска кистью] --> C2[SDXL inpaint] --> D2[undressed.png]
  end
  subgraph S3["3. Раздеть в видео"]
    A3[clip.mp4 + undressed.png] --> B3[Wan Animate] --> C3[out.mp4]
  end
  subgraph S4["4. Текст → видео"]
    A4[промпт] --> B4[Wan 2.2 T2V] --> C4[out.mp4]
  end
```

---

## 0. Общее

### Что понадобится

- Аккаунт **RunPod** с оплатой.
- Компьютер с `ssh`, `rsync`, `ffmpeg` (Linux/macOS; на Windows — WSL).
- Фото и ролики девушки, с её согласием.
- SSH-ключ добавлен в RunPod → Settings → SSH Public Keys, в `~/.ssh/config` есть `Host pod`.

### Этапы установки

Ставится только то, что нужно для сценария:

| Этап | Команда | Что ставится | Размер | Диск | GPU |
|---|---|---|---|---|---|
| `face` | `setup.sh --face-only` | FaceFusion | ~3 ГБ | 50 ГБ | 24 ГБ |
| `photo` | `setup.sh --undress-only` | ComfyUI + SDXL | ~30 ГБ | 50 ГБ | 24 ГБ |
| `video` | `setup.sh --animate-only` | ComfyUI + Animate + SDXL | ~50 ГБ | 80 ГБ | 48 ГБ |
| `t2v` | `setup.sh --stage t2v` | ComfyUI + Wan 2.2 T2V | ~67 ГБ | 100 ГБ | 48 ГБ |
| `t2v` | `setup.sh --stage t2v` | ComfyUI + Wan 2.2 T2V | ~67 ГБ | 100 ГБ | 48 ГБ |
| `full` | `setup.sh` | всё + обучение LoRA | ~138 ГБ | 200 ГБ | 48 ГБ |

Сценарий 3 использует раздетое фото из сценария 2 как референс, поэтому `video` включает SDXL.

### Папки на компьютере

```
~/wan/
├── photos/girl_v1/        фото девушки (лицо и в полный рост)
├── clips/                 исходные ролики
├── refs/                  раздетые/сгенерированные референсы
├── loras/                 готовые LoRA (если обучали)
├── results/               готовые видео и фото
└── ws/jobs/video/<job>/   задания: clip.mp4, source.jpg, photo.jpg, mask.png …
```

### Под RunPod

Pods → Deploy:
- GPU **A40** (48 ГБ) для сценария 3; для 1–2 хватит 24 ГБ;
- шаблон **RunPod PyTorch**, CUDA 12.8+;
- диск `/workspace`: 50 ГБ для 1–2, 80–200 ГБ для 3;
- Expose TCP **22** (SSH), HTTP **8188** (ComfyUI).

```bash
ssh pod
tmux new -s work            # работа переживёт обрыв SSH; Ctrl+B, D — выйти
git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
```

### Главное правило

Под одноразовый: создал → `setup.sh` → поработал → **скачал результаты** → Terminate.
После Terminate на поде ничего не остаётся.

---

## 1. Только лицо (FaceFusion)

### Как работает

FaceFusion находит лицо в каждом кадре и вставляет лицо с фото-источника. Тело, одежда,
фон и **повороты головы** (roll/pitch/yaw) остаются из оригинала. Звук сохраняется.
Меняется только область лица — это не замена человека.

### Что нужно

- ролик (любое разрешение, камера может двигаться);
- **1–3 фото лица**: анфас, резко, хороший свет, без очков и волос на лице;
- если людей несколько — знать, какое лицо менять.

### Установка

**[ПОД]**
```bash
bash /workspace/Wan2.2-lora/bin/setup.sh --face-only
bash /workspace/Wan2.2-lora/bin/setup.sh --only verify
```
В `--verify` нужна строка `providers:` с **CUDAExecutionProvider**.

### Шаги

**[ПК]** разложить файлы:
```bash
mkdir -p ~/wan/ws/jobs/video/p1_test01
cp ~/wan/clips/test01.mp4 ~/wan/ws/jobs/video/p1_test01/clip.mp4
cp ~/wan/photos/girl_v1/face1.jpg ~/wan/ws/jobs/video/p1_test01/source1.jpg
cp ~/wan/photos/girl_v1/face2.jpg ~/wan/ws/jobs/video/p1_test01/source2.jpg
cp ~/wan/photos/girl_v1/face3.jpg ~/wan/ws/jobs/video/p1_test01/source3.jpg
```

**[ПОД]** залить задание и сделать тест 5 секунд:
```bash
rsync -avP --mkpath ~/wan/ws/jobs/video/p1_test01/ pod:/workspace/jobs/video/p1_test01/
bash /workspace/Wan2.2-lora/bin/face_swap.sh p1_test01 \
  --source source1.jpg source2.jpg source3.jpg --hq --max-seconds 5
```

**[ПК]** скачать:
```bash
rsync -avP pod:/workspace/jobs/video/p1_test01/face_out.mp4 \
           pod:/workspace/jobs/video/p1_test01/face_compare.mp4 \
           pod:/workspace/jobs/video/p1_test01/face_check.png ~/wan/results/p1_test01/
```

### Что смотреть

- `face_check.png` — первый кадр результата: **то ли лицо** заменили.
- `face_compare.mp4` — оригинал и результат рядом.
- `face_in.mp4` — это обрезанный вход, лицо там ещё оригинальное. Результат — `face_out.mp4`.

### Полный ролик

Тест прошёл — убираем ограничение длины:
```bash
bash /workspace/Wan2.2-lora/bin/face_swap.sh p1_test01 \
  --source source1.jpg source2.jpg source3.jpg --hq
```
Или конкретный кусок: `--start 10 --max-seconds 55`.

### Несколько людей в кадре

В **веб-панели** приложение само вырезает 9 кадров, находит на них лица и показывает контактный
лист: кликни по нужному лицу — оно и будет заменено, в любом кадре.

Вручную (CLI) лицо задаётся позицией на опорном кадре:
```bash
bash /workspace/Wan2.2-lora/bin/face_swap.sh p1_test01 \
  --source source1.jpg --hq --max-seconds 5 --reference-frame 0 --face-position 1
```
`--face-position 0` — самое крупное, `1` — второе; `--reference-frame` — номер кадра.

### Проверка фото

Если фото лица меньше 512 px по длинной стороне, в логе подготовки будет предупреждение
«source photo … is small». Бери фото крупнее — иначе лицо в результате будет мыльным.

### Волосы и макияж

FaceFusion меняет **только лицо**. Волосы остаются от видео; макияж переносится с фото, но
enhancer его сглаживает. Чтобы сохранить макияж: `--weight 1.0`, `--enhancer codeformer --blend 60`
или `--no-enhancer`. Чтобы перенести волосы и одежду — нужен Animate (сценарий 3).

### Флаги

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--source IMG …` | `source.*` в папке | фото-источник лица (1–3) |
| `--target FILE` | `clip.*` | ролик |
| `--hq` / `--fast` | — | 512 boost + `gpen_bfr_512` / `inswapper_128` + `gfpgan_1.4` |
| `--face-position N` | 0 | какое лицо на опорном кадре |
| `--reference-frame N` | 0 | номер опорного кадра |
| `--selector` | `reference` | `reference` (одно лицо), `one`, `many` (все) |
| `--model` | `hyperswap_1a_256` | `inswapper_128` часто ближе к источнику |
| `--weight` | 1.0 | сила свопа (0–1) |
| `--enhancer` / `--blend` | `gpen_bfr_512` / 80 | `codeformer`/`none` сохраняют макияж лучше |
| `--mask-types` | `box occlusion` | добавить `region` для аккуратных краёв |
| `--start` / `--max-seconds` | 0 / 0 | вырезать кусок (0 — весь ролик) |
| `--scale` | 1.0 | масштаб выхода |
| `--nsfw-check` | выкл. | вернуть NSFW-проверку FaceFusion |
| `--queue FILE` / `--dry-run` | | очередь / только показать команду |

### Если что-то не так

- **После «analysing» молча выходит с кодом 1.** Это NSFW-детектор FaceFusion (он режет
  откровенные ролики). В обёртке он **выключен** по умолчанию; включить обратно — `--nsfw-check`.
- **Заменило не того** — `--face-position 1` или `2`.
- **Лицо мелкое/размытое** — бери ролик 720p+ и фото лица крупнее; на широких планах лицо
  занимает мало пикселей, сходство падает.
- **Нет `CUDAExecutionProvider`** — `bash bin/setup.sh --only facefusion`, затем `--only verify`.
- **Она вышла из кадра** — на этих участках замены не будет, это нормально.

### Время и деньги (A40)

| Длина | Время | Цена |
|---|---|---|
| 5 с | 2–3 мин | ~$0.02 |
| 25 с | 5–10 мин | ~$0.1 |
| 55 с | 10–20 мин | ~$0.1–0.3 |

---

## 2. Раздеть фото (SDXL inpaint)

### Как работает

1. **Авто-маска** (Segformer clothes) находит одежду и сумку на фото.
2. **Авто-промпт** (Qwen2.5-VL) описывает тело, позу, свет и фон; одежда из описания убирается.
3. **ControlNet OpenPose** держит скелет: руки, ноги и наклон тела остаются как на фото.
4. SDXL (Juggernaut XL v9) перерисовывает только маску в кожу на разрешении до ~1280 px.
5. **Подгонка кожи**: цвет тела переносится с лица/рук/ног оригинала (LAB), чтобы тон совпадал.

Лицо, волосы и фон не трогаются. Результат — референс для сценария 3.

### Что нужно

- фото в полный рост, **≥1024 px** по длинной стороне (чем больше, тем лучше);
- маску можно поправить кистью, но обычно хватает авто-маски.

### Установка

**[ПОД]**
```bash
bash /workspace/Wan2.2-lora/bin/setup.sh --undress-only
bash /workspace/Wan2.2-lora/bin/setup.sh --only verify
```

### Шаги

**[ПК]** фото в задание:
```bash
mkdir -p ~/wan/ws/jobs/video/p2_test01
cp ~/wan/photos/girl_v1/full_body.jpg ~/wan/ws/jobs/video/p2_test01/photo.jpg
```

**[ПОД]** залить и запустить (авто-маска + авто-промпт + ControlNet):
```bash
rsync -avP --mkpath ~/wan/ws/jobs/video/p2_test01/ pod:/workspace/jobs/video/p2_test01/
bash /workspace/Wan2.2-lora/bin/undress.sh p2_test01 --auto-mask --auto-prompt --count 4
```

**[ПК]** скачать варианты:
```bash
rsync -avP pod:/workspace/jobs/video/p2_test01/undressed.png \
           pod:/workspace/jobs/video/p2_test01/undress/ ~/wan/results/p2_test01/
```

### Поправить маску вручную

```bash
bash /workspace/Wan2.2-lora/bin/undress.sh p2_test01 --prep --auto-mask
# скачать mask.html, дорисовать, вернуть mask.png
bash /workspace/Wan2.2-lora/bin/undress.sh p2_test01 --count 4
```

### Что смотреть

- `undressed_01..04.png` — варианты, выбери лучший.
- `undressed.png` — копия первого (её берёт сценарий 3).

### Пропорции тела

Тело в видео берётся **с референса**, поэтому фигуру меняй здесь:
- в промпте: `small breasts, slim waist, long legs`;
- или правь маску/референс и перегенерируй.

### Флаги

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--auto-mask` | выкл. | маска одежды Segformer |
| `--auto-prompt` | выкл. | промпт из фото Qwen2.5-VL |
| `--no-controlnet` | ControlNet вкл. | отключить контроль позы |
| `--controlnet-strength` | 0.7 | сила ControlNet |
| `--long-side` | 1280 | разрешение inpaint |
| `--dilate` | 12 | расширить авто-маску, px |
| `--no-skin-match` | подгонка вкл. | отключить подгонку цвета кожи тела под лицо |
| `--count` | 4 | сколько вариантов |
| `--prompt` | авто/стандартный | что рисовать в маске |
| `--steps` / `--cfg` | 30 / 7.0 | качество / следование промпту |
| `--grow` | 6 | расширить маску в inpaint, px |
| `--seed` / `--denoise` | 42 / 1.0 | другой вариант / сила перерисовки |
| `--prep` / `--dry-run` | | собрать `mask.html` / только workflow |

### Если что-то не так

- **Остались рукава/сумка** — проверь маску: `--dilate 12`, дорисуй кистью.
- **Уехала поза** — ControlNet выключен? Не ставь `--no-controlnet`; сила 0.7–0.9.
- **Кривая анатомия** — больше вариантов (`--count 8`), другой seed, шаги 35–40.
- **Изменилось лицо** — лицо не должно быть в маске; сотри его ластиком.
- **Мелко/мыльно** — фото низкого разрешения; нужно ≥1024 px.

### Время и деньги

~3–5 мин на 4 варианта, **~$0.1–0.2**. Можно гонять сколько угодно, пока под жив.

---

## 3. Раздеть в видео (Wan 2.2 Animate)

### Как работает

1. Есть **раздетый референс** (из сценария 2) — с её лицом и телом.
2. Animate по точке ведёт выбранного человека через ролик (SAM2), ищет позу (ViTPose)
   и вставляет персонажа с референса: фон из оригинала, движения из позы, тело и лицо с референса.
3. Ролик длиннее ~5 с режется на куски по 77 кадров; каждый следующий продолжает движение
   с последних 5 кадров, потом всё склеивается со звуком.

### Что нужно

- ролик;
- **раздетый референс** (сценарий 2) — `undressed.png`;
- точка на человеке в кадре; при людях рядом — точка «не он» (`--not`).

### Установка

**[ПОД]**
```bash
bash /workspace/Wan2.2-lora/bin/setup.sh --animate-only
bash /workspace/Wan2.2-lora/bin/setup.sh --only verify
```

### Шаги

**[ПК]** ролик и референс в задание, подготовка:
```bash
mkdir -p ~/wan/ws/jobs/video/p3_test01
cp ~/wan/clips/test03.mp4 ~/wan/ws/jobs/video/p3_test01/clip.mp4
cp ~/wan/results/p2_test01/undressed.png ~/wan/ws/jobs/video/p3_test01/ref.png
cd ~/workspace/github/Wan2.2-lora
WORKSPACE=~/wan/ws bash bin/make_video.sh p3_test01 --prep --max-seconds 5
```
Открой `~/wan/ws/jobs/video/p3_test01/pick.html`: **клик** по ней (зелёная точка),
**Shift+клик** по соседу (красная, «не он»). Страница соберёт команду.

**[ПОД]** залить и запустить:
```bash
rsync -avP --mkpath --exclude='clip.*' ~/wan/ws/jobs/video/p3_test01/ pod:/workspace/jobs/video/p3_test01/
bash /workspace/Wan2.2-lora/bin/make_video.sh p3_test01 --point 412,230 --ref ref.png
```

**[ПК]** скачать:
```bash
rsync -avP pod:/workspace/jobs/video/p3_test01/out.mp4 \
           pod:/workspace/jobs/video/p3_test01/compare.mp4 \
           pod:/workspace/jobs/video/p3_test01/check_mask.png ~/wan/results/p3_test01/
```

### Что смотреть

- `check_mask.png` — кого заменили (чёрная область). Не тот — точка точнее, `--not` на соседа.
- `compare.mp4` — оригинал и результат рядом.
- `out.mp4` — результат со звуком оригинала.

### Длина и склейка

- До ~5 с — один кусок, быстро.
- 25 с — ~5 кусков, скрипт режет и склеивает сам, вручную ничего не надо.
- 1–2 мин — можно, но дорого и долго; лучше кусками по 25 с и потом склеить.

Ручная склейка готовых кусков (если делал по отдельности):
```bash
printf "file '%s'\n" out1.mp4 out2.mp4 out3.mp4 out4.mp4 out5.mp4 > list.txt
ffmpeg -f concat -safe 0 -i list.txt -c copy final.mp4
```

### Флаги

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--point X,Y` | — | точка на человеке (из `pick.html`) |
| `--not X,Y` | — | исключить соседа (можно несколько) |
| `--ref IMG` | — | референс (раздетое фото) |
| `--hq` | 480p | подготовить в ~720p (в ~2.5 раза дольше) |
| `--start` / `--max-seconds` | 0 / 10 | откуда и сколько секунд |
| `--seed` / `--steps` | 42 / 6 | другой вариант / шаги |
| `--relight` | 1.0 | подгонка света под сцену |
| `--identity X` | выкл. | подмешать LoRA лица (0.3–0.6), если она есть |
| `--refs --lora NAME --ref-prompt "..."` | | сгенерировать референс из LoRA (нужен `full`) |

### Если что-то не так

- **Заменили не того / не целиком** — `check_mask.png`; точка в центр тела, ещё 1–2 точки,
  `--not` на соседа.
- **Шов между кусками** — другой `--seed`, перегенерировать; или делать куски по 5 с отдельно.
- **Лицо не похоже** — лучший референс (резкое лицо анфас) или `--identity 0.5` с LoRA.
- **Долго** — это нормально: 25 с ≈ 1.5–2.5 ч. Уменьши `--steps` или разрешение.

### Время и деньги (A40, 720p)

| Длина | Время | Цена |
|---|---|---|
| 5 с | 10–20 мин | ~$0.3–0.5 |
| 25 с | 1.5–2.5 ч | ~$1.5–2.5 |
| 1–2 мин | 2–5 ч | ~$5–12 |

---

## 4. Текст → видео (Wan 2.2 T2V)

### Как работает

Промпт → Wan 2.2 T2V 14B (high + low noise, 4 шага через LightX2V) → 81 кадр → mp4.
Звука нет. 480p по умолчанию, `--hq` — 720p.

### Что нужно

- только текст (английский);
- для откровенных сцен — **NSFW-LoRA** для Wan 2.2 T2V (положить в `models/loras/NAME/NAME.safetensors`);
- можно использовать и LoRA лица (триггер в промпте).

### Установка

**[ПОД]**
```bash
bash /workspace/Wan2.2-lora/bin/setup.sh --stage t2v
bash /workspace/Wan2.2-lora/bin/setup.sh --only verify
```

### Запуск

```bash
bash /workspace/Wan2.2-lora/bin/make_t2v.sh test01 \
  --prompt "nude woman standing by a wooden wall, natural light, photorealistic" \
  --hq --seed 42 --lora nsfw_v1
# -> jobs/video/test01/out.mp4
```

### Флаги

| Флаг | По умолчанию | Что это |
|---|---|---|
| `--prompt` | — | английский промпт |
| `--seconds` | 5 | длина, макс. 5 с |
| `--hq` | 480p | 720p |
| `--seed` / `--steps` | 42 / 4 | вариант / шаги |
| `--negative` | стандартный | что не рисовать |
| `--lora` / `--lora-strength` | — / 1.0 | NSFW-LoRA или LoRA лица |

### Если что-то не так

- **Мало наготы / цензура** — добавь NSFW-LoRA и усили prompt (`nude, bare skin, full body`).
- **Кривая анатомия** — другой seed, 8 вариантов, шаги 4–6.
- **Дольше 5 с** — генерируй куски по 5 с и склеивай ffmpeg (пока без плавных переходов).

### Время и деньги (A40)

5 с 480p: ~2–4 мин, **~$0.05–0.1**. 720p: ~5–8 мин, ~$0.1–0.2.

---

## 5. Комбинации

- **Её лицо + её раздетое тело** в чужом ролике → сценарий **3** (референс уже с её лицом).
- **Только лицо**, тело/одежда из видео → сценарий **1**.
- **Раздетое фото** для соцсетей → сценарий **2**.
- **Одеть в другое** (не раздеть) → `make_video.sh --ref-prompt "..."` с LoRA (нужен `full`).

---

## 6. Шпаргалка

```bash
# установка
bash bin/setup.sh --face-only        # только лицо
bash bin/setup.sh --undress-only     # раздеть фото
bash bin/setup.sh --animate-only     # раздеть в видео
bash bin/setup.sh --stage t2v        # текст → видео
bash bin/setup.sh                    # всё + обучение LoRA
bash bin/setup.sh --only verify      # проверка

# 1. лицо
bash bin/face_swap.sh JOB --source a.jpg b.jpg --hq [--max-seconds 5]

# 2. фото
bash bin/undress.sh JOB --auto-mask --auto-prompt --count 4

# 3. видео
WORKSPACE=~/wan/ws bash bin/make_video.sh JOB --prep --max-seconds 5   # дома
bash bin/make_video.sh JOB --point X,Y --ref ref.png                   # на поде

# 4. текст → видео
bash bin/make_t2v.sh JOB --prompt "..." --hq [--lora nsfw_v1]
```

---

## 7. Частые вопросы

**Нужна ли LoRA?** Для сценариев 1–3 — нет. Для 4 (T2V) NSFW-LoRA сильно помогает, но не обязательна. FaceFusion берёт лицо с фото, inpaint
сохраняет лицо с исходника. LoRA нужна, только если хочешь генерировать её в любой одежде/позе
(`--refs`) — тогда ставь `full` и обучай.

**Почему «похоже», а не «точь-в-точь»?** Это генеративные модели, а не фотомонтаж. Лицо и тело
воспроизводятся по референсу; 100% совпадения не гарантируется.

**Можно 1–2 минуты?** Для сценария 1 — легко и дёшево. Для сценария 3 — можно, но долго и дорого;
делай блоками по 25 с.

**Сколько диска?** 50 ГБ для 1–2, 80–200 ГБ для 3.

**Это законно?** Только с согласия человека на фото. Ответственность на тебе.
