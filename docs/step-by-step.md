# Пошагово: от фото и роликов до готового видео

Здесь всё по порядку: что лежит у тебя на компьютере, что отправляется на под и какие команды запускать.
Команды `rsync` и `ssh` пишутся **на компьютере**, команды `bash /workspace/...` — **в терминале пода**.

## 0. Один раз: папки на компьютере

```
~/wan/
├── photos/me_v1/     20–30 твоих фото для LoRA (+ .txt-подписи по желанию)
├── clips/            исходные ролики: test01.mp4, test02.mov, ...
├── pick/             скачанные pick.html (по одному на ролик)
├── queue.txt         список роликов к генерации (одна строка — один ролик)
├── previews/         превью обучения, чтобы выбрать эпоху
├── loras/            резервная копия готовых LoRA
└── results/          готовые видео
```
```bash
mkdir -p ~/wan/{photos/me_v1,clips,pick,previews,loras,results}
```

**SSH-алиас `pod`.** После каждого запуска пода в RunPod: Connect → SSH over exposed TCP, взять IP и порт и вписать в `~/.ssh/config`:
```
Host pod
    HostName 194.68.xx.xx
    Port 22145
    User root
    IdentityFile ~/.ssh/id_ed25519
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
```

## 1. Дешёвый CPU-под: установка и подготовка роликов (GPU не нужна)

1. RunPod → Storage → volume → **Configure Pod with volume** → CPU. Обновить IP/порт в `~/.ssh/config`.
2. **На поде** (через `ssh pod`):
   ```bash
   git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora   # first time only
   tmux new -s work
   bash /workspace/Wan2.2-lora/bin/setup.sh       # first time 20-60 min, later ~1 min
   ```
3. **С компьютера** — отправить фото и ролики. Каждый ролик едет в свою папку и называется `clip.<расширение>`:
   ```bash
   rsync -avP --mkpath ~/wan/photos/me_v1/ pod:/workspace/jobs/train/me_v1/images/
   rsync -avP --mkpath ~/wan/clips/test01.mp4 pod:/workspace/jobs/video/test01/clip.mp4
   rsync -avP --mkpath ~/wan/clips/test02.mov pod:/workspace/jobs/video/test02/clip.mov
   ```
   Много роликов сразу (в fish):
   ```fish
   for f in ~/wan/clips/*; set n (string replace -r '\.[^.]+$' '' (basename $f)); set e (string match -r '[^.]+$' $f); rsync -avP --mkpath $f pod:/workspace/jobs/video/$n/clip.$e; end
   ```
4. **На поде** — подготовить ролики (имя LoRA подставится в pick.html):
   ```bash
   bash /workspace/Wan2.2-lora/bin/make_video.sh test01 test02 --prep --lora me_v1
   ```
   Нужен кусок из середины длинного ролика: `--start 12 --max-seconds 5`.
5. **С компьютера** — забрать страницы выбора:
   ```bash
   rsync -avP pod:/workspace/jobs/video/test01/pick.html ~/wan/pick/test01.html
   rsync -avP pod:/workspace/jobs/video/test02/pick.html ~/wan/pick/test02.html
   ```
6. **Terminate** пода. Всё осталось на volume.

## 2. Дома, без пода: выбрать, кого заменить

1. Открыть `~/wan/pick/test01.html` в браузере (двойной клик или `xdg-open`).
2. **Клик** в середину тела человека, которого заменить на тебя (зелёная точка; можно 2–3 точки на нём же).
   **Shift + клик** — на соседа, если люди стоят вплотную (красная точка).
3. «Скопировать команду» и вставить её **отдельной строкой** в `~/wan/queue.txt`.
   Ни один файл при кликах не создаётся — страница только собирает текст команды.

Пример `queue.txt` (можно дописать `--ref-prompt` — во что одеть):
```
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 412,230 --lora me_v1 --ref-prompt "orange ninja jumpsuit, spiky blond hair"
bash /workspace/Wan2.2-lora/bin/make_video.sh test02 --point 300,180 --not 520,200 --lora me_v1
```

## 3. GPU-под (A40): обучение LoRA — один раз на LoRA

1. Под с volume, GPU **A40 / RTX A6000 / L40S**, фильтр CUDA **12.8+**, Container Disk **40 ГБ**. Обновить `~/.ssh/config`.
2. **На поде:**
   ```bash
   git -C /workspace/Wan2.2-lora pull
   tmux new -s work
   bash /workspace/Wan2.2-lora/bin/setup.sh
   bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --trigger sofiaL1      # 2-4 h
   ```
3. **С компьютера** — превью, выбрать эпоху, где лицо похоже, а одежда и фон слушаются промпта:
   ```bash
   rsync -avP pod:/workspace/jobs/train/me_v1/output/sample/ ~/wan/previews/me_v1/
   ```
4. **На поде:**
   ```bash
   bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --pick 25
   ```
5. **С компьютера** — резервная копия:
   ```bash
   rsync -avP pod:/workspace/models/loras/me_v1/ ~/wan/loras/me_v1/
   ```

## 4. GPU-под: ролики по очереди

1. **С компьютера:** `rsync -avP ~/wan/queue.txt pod:/workspace/queue.txt`
2. **На поде:** `bash /workspace/Wan2.2-lora/bin/make_video.sh --queue /workspace/queue.txt`
3. **С компьютера** — забрать результаты всех роликов разом:
   ```bash
   rsync -avPm --include='*/' --include='out.mp4' --include='compare.mp4' --include='check_*.png' --exclude='*' \
     pod:/workspace/jobs/video/ ~/wan/results/
   ```
4. **Terminate.**

## Что где появляется

| Когда | Где | Файлы |
|---|---|---|
| После `--prep` | под: `jobs/video/test01/` | `video.mp4` (ролик 16 к/с без звука), `audio.m4a`, `frame0.jpg`, `pick.html`, `job.env` |
| Клики в pick.html | — | ничего, только текст команды |
| После генерации | под: `jobs/video/test01/` | `ref.png` (ты на референсе), `check_mask.png` (кого заменили — чёрным), `check_pose.png`, `check_face.png`, `out.mp4` (результат со звуком), `compare.mp4` (до/после), `logs/` |
| После обучения | под: `jobs/train/me_v1/output/` и `models/loras/me_v1/` | чекпоинты, `sample/` (превью), опубликованная LoRA + `info.json` |

## Если что-то не так

- **Заменили не того / не целиком** — `check_mask.png`: точку в центр тела, ещё 1–2 точки на том же человеке, `--not` на соседа. Перезапустить ту же строку.
- **Не похоже на тебя** — другой референс: `--refs --lora me_v1 --ref-prompt "..." --count 4`, выбрать `--ref refs/ref_03.png`; или своё фото в полный рост `--ref`.
- **Другой вариант того же ролика** — `--seed 7`.
- **Ошибка** — лог в `jobs/video/<ролик>/logs/` и `/workspace/logs/comfyui-server.log`.
