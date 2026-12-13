# Пошагово: одноразовый под

> Это короткая версия. Подробно, с деревьями папок, схемами и всеми промптами — [`manual.md`](manual.md).

**Принцип.** Всё ценное лежит у тебя на компьютере: фото, ролики, подготовленные задания, LoRA, результаты.
Под живёт одну сессию: создал → `setup.sh` (~10 мин) → отправил файлы → поработал → забрал результаты → **Terminate**.
После Terminate на поде не остаётся ничего, поэтому **сначала скачать, потом Terminate**.

Обозначения: **[ПК]** — терминал на компьютере, **[ПОД]** — терминал пода (`ssh pod`).

> **Без команд:** на поде `WEB_TOKEN='токен' bash bin/webapp.sh`, открыть порт 8000 в RunPod и
> зайти на `https://<POD_ID>-8000.proxy.runpod.net/`. В панели — установка этапов, загрузка,
> выбор лица/маска, прогресс и результат. Подробно: [`webapp.md`](webapp.md).

## 0. Один раз на компьютере

```bash
mkdir -p ~/wan/{photos,clips,ws/jobs/video,loras,previews,results}
git -C ~/workspace/github/Wan2.2-lora pull        # scripts (already cloned)
```
```
~/wan/
├── photos/me_v1/          20–30 фото для LoRA (+ .txt-подписи после первой сессии)
├── clips/                 исходные ролики
├── ws/jobs/video/test01/  подготовленные задания (делаются дома, --prep)
├── queue.txt              список роликов к генерации
├── loras/me_v1/           готовая LoRA: me_v1.safetensors + info.json
├── previews/me_v1/        превью обучения
└── results/               готовые видео
```
SSH-ключ `~/.ssh/id_ed25519_runpod` уже добавлен в RunPod → Settings → SSH Public Keys.

## 1. Дома, бесплатно: подготовить ролики и выбрать людей

1. Каждый ролик — в свою папку задачи под именем `clip.*`:
   ```bash
   mkdir -p ~/wan/ws/jobs/video/test01 && cp ~/wan/clips/test01.mp4 ~/wan/ws/jobs/video/test01/clip.mp4
   ```
   Все ролики разом (fish):
   ```fish
   for f in ~/wan/clips/*; set n (string replace -r '\.[^.]+$' '' (basename $f)); set e (string match -r '[^.]+$' $f); mkdir -p ~/wan/ws/jobs/video/$n; cp $f ~/wan/ws/jobs/video/$n/clip.$e; end
   ```
2. Подготовка (нужен только ffmpeg):
   ```bash
   cd ~/workspace/github/Wan2.2-lora
   WORKSPACE=~/wan/ws bash bin/make_video.sh test01 test02 --prep --lora me_v1
   ```
   Кусок из длинного ролика: `--start 12 --max-seconds 5`.
3. Открыть `~/wan/ws/jobs/video/test01/pick.html` в браузере. **Клик** в середину тела того, кого заменить на тебя;
   **Shift+клик** — на соседа, если стоят вплотную. «Скопировать команду» → вставить **строкой** в `~/wan/queue.txt`.
   При кликах файлы не создаются — страница только собирает команду.

Пример `~/wan/queue.txt` (`--ref-prompt` — во что одеть):
```
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 412,230 --lora me_v1 --ref-prompt "orange ninja jumpsuit, spiky blond hair"
bash /workspace/Wan2.2-lora/bin/make_video.sh test02 --point 300,180 --not 520,200 --lora me_v1
```

## 2. Начало каждой сессии на поде

1. RunPod → Pods → **Deploy**:
   - GPU **A40 / RTX A6000 / L40S** (48 ГБ), любой регион, фильтр **CUDA Versions 12.8+**;
   - шаблон **Runpod PyTorch**;
   - диск под `/workspace` — **200 ГБ**;
   - Expose TCP **22**, HTTP **8188**.
2. **[ПК]** В `~/.ssh/config` в блоке `Host pod` обновить `HostName` и `Port` (Connect → SSH over exposed TCP). Проверка: `ssh pod`.
3. **[ПОД]** Установка — **по одной команде**:
   ```bash
   git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
   tmux new -s work
   bash /workspace/Wan2.2-lora/bin/setup.sh
   ```
   ~10 минут. tmux: **Ctrl+B, D** — выйти (работа продолжится), `tmux attach -t work` — вернуться.

## 3А. Сессия обучения (один раз на LoRA)

```bash
# [ПК] photos to the pod
rsync -avP --mkpath ~/wan/photos/me_v1/ pod:/workspace/jobs/train/me_v1/images/
```
```bash
# [ПОД] captions only, so you can check them
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --trigger sofiaL1 --caption-only
rm -rf ~/.cache/captioner          # free 17 GB, the captioning model is not needed any more
```
```bash
# [ПК] check / fix the captions and send them back (they also stay on your PC for next time)
rsync -avP pod:'/workspace/jobs/train/me_v1/images/*.txt' ~/wan/photos/me_v1/
rsync -avP ~/wan/photos/me_v1/*.txt pod:/workspace/jobs/train/me_v1/images/
```
```bash
# [ПОД] training, 2-4 h
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1
```
```bash
# [ПК] previews -> pick the epoch where the face is right and clothes/background still follow the prompt
rsync -avP pod:/workspace/jobs/train/me_v1/output/sample/ ~/wan/previews/me_v1/
```
```bash
# [ПОД] publish that epoch
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --pick 25
```
```bash
# [ПК] keep the LoRA (this is the result of the whole session!)
rsync -avP pod:/workspace/models/loras/me_v1/ ~/wan/loras/me_v1/
```
Осталось время — сразу ролики (3Б, шаг про LoRA можно пропустить: она уже на поде).

## 3Б. Сессия роликов

```bash
# [ПК] what the pod needs: your LoRA, prepared jobs (without the original clips), the queue
rsync -avP --mkpath ~/wan/loras/ pod:/workspace/models/loras/
rsync -avP --mkpath --exclude='clip.*' ~/wan/ws/jobs/video/ pod:/workspace/jobs/video/
rsync -avP ~/wan/queue.txt pod:/workspace/queue.txt
```
```bash
# [ПОД] all videos from the queue
bash /workspace/Wan2.2-lora/bin/make_video.sh --queue /workspace/queue.txt
```
```bash
# [ПК] results of every job at once
rsync -avPm --include='*/' --include='out*.mp4' --include='compare.mp4' --include='check_*.png' --include='ref.png' \
  --exclude='*' pod:/workspace/jobs/video/ ~/wan/results/
```

## 4. Перед Terminate — проверить

- [ ] LoRA скачана: `ls ~/wan/loras/me_v1/` → `me_v1.safetensors`, `info.json`
- [ ] результаты скачаны: `ls ~/wan/results/*/out.mp4`
- [ ] (после обучения) подписи `.txt` и превью у тебя

Потом **Terminate**. Volume не нужен — в следующий раз всё ставится заново за ~10 минут.

## Что где появляется

| Когда | Где | Файлы |
|---|---|---|
| `--prep` дома | `~/wan/ws/jobs/video/test01/` | `video.mp4` (16 к/с, без звука), `audio.m4a`, `frame0.jpg`, `pick.html`, `job.env` |
| Клики в pick.html | — | ничего, только текст команды |
| `--caption-only` | под: `jobs/train/me_v1/images/` | `.txt` рядом с каждым фото |
| Обучение | под: `jobs/train/me_v1/output/` | чекпоинты по эпохам, `sample/` — превью |
| `--pick` | под: `models/loras/me_v1/` | `me_v1.safetensors`, `info.json` (триггер, эпоха) |
| Генерация | под: `jobs/video/test01/` | `out.mp4` (со звуком), `compare.mp4` (до/после), `check_mask.png` (кого заменили — чёрным), `ref.png` |

## Только лицо (без замены тела)

Не Animate, а FaceFusion: тело/одежда/фон из видео, меняется только лицо, повороты головы сохраняются.
На поде достаточно `bash bin/setup.sh --face-only` (~3 ГБ, ~5 мин) — полный setup с Wan/ComfyUI не нужен.
```bash
# [ПК] clip.mp4 + source.jpg (фото лица) в папку задания
rsync -avP --mkpath ~/wan/ws/jobs/video/test01/ pod:/workspace/jobs/video/test01/
# [ПОД]
bash /workspace/Wan2.2-lora/bin/face_swap.sh test01 --hq
# [ПК]
rsync -avP pod:/workspace/jobs/video/test01/face_out.mp4 pod:/workspace/jobs/video/test01/face_compare.mp4 ~/wan/results/test01/
```

## Раздеть фото (референс)

Установка: `bash bin/setup.sh --undress-only` (только SDXL, ~23 ГБ). Для видео потом нужен `--animate-only` (~43 ГБ).
```bash
# [ПК] photo.jpg в папке задания
rsync -avP --mkpath ~/wan/ws/jobs/video/test01/ pod:/workspace/jobs/video/test01/
# [ПОД] авто-маска + авто-промпт + ControlNet позы
bash /workspace/Wan2.2-lora/bin/undress.sh test01 --auto-mask --auto-prompt --count 4
# при желании поправить маску: bash bin/undress.sh test01 --prep --auto-mask, открыть mask.html, дорисовать
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 412,230 --ref /workspace/jobs/video/test01/undressed.png
```

## Если что-то не так

- **Заменили не того / не целиком** — смотри `check_mask.png`: точку в центр тела, ещё 1–2 точки на том же человеке, `--not` на соседа.
- **Не похоже на тебя** — другой референс: `--refs --lora me_v1 --ref-prompt "..." --count 4`, потом `--ref refs/ref_03.png`; или своё фото в полный рост `--ref`.
- **Другой вариант** того же ролика — `--seed 7`.
- **«already running in another terminal»** — задача уже идёт: `tmux attach -t work`.
- **Ошибка** — лог в `jobs/.../logs/` и `/workspace/logs/comfyui-server.log`.
