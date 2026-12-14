# Wan2.2-lora: полное руководство

Это руководство для тех, кто делает всё впервые. Оно проводит от «у меня есть аккаунт RunPod» до готовой LoRA своего лица и роликов, где ты стоишь на месте другого человека.

Обозначения в командах:
- **[ПК]** — терминал на твоём компьютере;
- **[ПОД]** — терминал пода. Туда попадаешь командой `ssh pod`.

Комментарии внутри команд написаны по-английски, команды можно копировать как есть.

> Три отдельных сценария (только лицо / раздеть фото / раздеть в видео) с командами и ценами — в [`stages.html`](stages.html) (или [`stages.md`](stages.md)).

---

## 1. Что это и как устроено

Здесь две вещи:

1. **LoRA твоего лица.** Небольшой файл (сотни МБ), который «учит» видеомодель Wan 2.2 рисовать тебя по слову-триггеру, например `sofiaL1`. Обучается один раз на 20–40 твоих фото.
2. **Ролики с тобой.** Берёшь любой короткий ролик, кликаешь по человеку в кадре, и Wan 2.2 Animate заменяет его на тебя. Движения, камера, фон и звук остаются от оригинала.

Вся тяжёлая работа идёт на **арендованной видеокарте RunPod (под)**. Под **одноразовый**: создал, поработал, скачал результаты, удалил (Terminate). Всё ценное хранится **у тебя на компьютере**.

```mermaid
flowchart LR
  subgraph PC["Твой компьютер: бесплатно, хранит всё ценное"]
    photos["Фото<br/>~/wan/photos/me_v1"]
    clips["Ролики<br/>~/wan/clips"]
    prep["#45;#45;prep дома<br/>pick.html → queue.txt"]
    loras[("Твои LoRA<br/>~/wan/loras")]
    results[("Готовые видео<br/>~/wan/results")]
  end
  subgraph POD["Под RunPod: платно, живёт одну сессию"]
    setup["setup.sh<br/>~10 мин"]
    train["train_lora.sh<br/>~2.5–3 ч"]
    video["make_video.sh<br/>~5 мин на ролик"]
  end
  setup --> train
  setup --> video
  photos -->|rsync| train
  train -->|"#45;#45;pick, rsync"| loras
  clips --> prep
  prep -->|"rsync: задания + очередь"| video
  loras -->|rsync| video
  video -->|rsync| results
```

**Почему без Network Volume.** Установка с нуля занимает ~10 минут: модели качаются со скоростью около 1 ГБ/с, это примерно $0.10 за сессию. Volume стоит $10.50 в месяц и привязывает к одному региону, где видеокарты бывают заняты днями. Без него можно брать A40 там, где она свободна.

---

## 2. Словарик

| Слово | Что это |
|---|---|
| **Под (pod)** | Арендованный компьютер с видеокартой на RunPod. Платишь, пока он запущен |
| **Terminate** | Удалить под. Всё, что было на нём, исчезает, оплата прекращается |
| **ssh / rsync** | `ssh pod` — зайти в терминал пода; `rsync` — копировать файлы между ПК и подом |
| **tmux** | «Окно», которое живёт на поде, даже если ssh оборвался. **Ctrl+B, затем D** — выйти, `tmux attach -t work` — вернуться |
| **LoRA** | Файл-дополнение к модели, который «помнит» твоё лицо |
| **Триггер** | Редкое слово (`sofiaL1`), которое в промпте означает «ты» |
| **Подпись (.txt)** | Текст к каждому фото: что на нём, кроме лица |
| **Эпоха** | Один проход обучения по всем фото. Всего 40, каждые 5 сохраняется версия LoRA |
| **Превью** | Тестовые картинки, которые рисует каждая версия LoRA, чтобы выбрать лучшую |
| **Референс (ref.png)** | Картинка «ты в нужном образе» в полный рост. Animate берёт с неё внешность |
| **Задание (job)** | Папка одного ролика: `test01`, `test02`… |
| **Очередь (queue.txt)** | Список заданий, которые под сделает подряд |
| **ComfyUI** | Программа, в которой на поде выполняется генерация видео. Скрипт управляет ей сам |

---

## 3. Один раз: подготовка компьютера и RunPod

### 3.1. Папки на компьютере

**[ПК]**
```bash
mkdir -p ~/wan/{photos/me_v1,clips,ws/jobs/video,loras,previews,results}
git clone https://github.com/Kaame1/Wan2.2-lora.git ~/workspace/github/Wan2.2-lora   # if not cloned yet
git -C ~/workspace/github/Wan2.2-lora pull                                           # update scripts
```

### 3.2. SSH-ключ для RunPod

**[ПК]** создать ключ (Enter, Enter — без пароля):
```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_runpod -C runpod
cat ~/.ssh/id_ed25519_runpod.pub          # copy this whole line
```
RunPod → **Settings** → **SSH Public Keys** → вставить строку → **Save**. Каждый новый под получит ключ сам.

**[ПК]** добавить в `~/.ssh/config` блок (выше блока `Host *`):
```
# RunPod: HostName and Port change with every new pod
Host pod
    HostName 0.0.0.0
    Port 22
    User root
    IdentityFile ~/.ssh/id_ed25519_runpod
    IdentitiesOnly yes
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
```
`IdentitiesOnly yes` обязательна: без неё ssh сначала перебирает все твои ключи, и сервер обрывает соединение.

### 3.3. Деньги
Пополни баланс RunPod. Ориентиры по ценам — в разделе 10.

---

## 4. Где что лежит

### 4.1. На твоём компьютере

```
~/workspace/github/Wan2.2-lora/      ← scripts (this repository), update: git pull
~/.ssh/
├── id_ed25519_runpod                ← secret key, never send it anywhere
├── id_ed25519_runpod.pub            ← public key, added to RunPod
└── config                           ← "Host pod": update HostName/Port for every pod
~/wan/
├── photos/me_v1/                    ← your photos for a LoRA (+ .txt captions after the 1st session)
├── clips/                           ← source videos as you downloaded them
├── ws/jobs/video/test01/            ← prepared video job (made at home with --prep)
│   ├── clip.mp4                     ← copy of the source, stays on the PC
│   ├── video.mp4                    ← the cut piece: 16 fps, ~832×480, no sound   → pod
│   ├── audio.m4a                    ← its sound                                   → pod
│   ├── frame0.jpg, pick.html        ← first frame + page to click the person      → pod
│   └── job.env                      ← size, fps, frames (written by --prep)       → pod
├── queue.txt                        ← one line = one video to make                → pod
├── loras/
│   ├── me_v1/                       ← YOUR LoRA: me_v1.safetensors + info.json    → pod
│   └── me_v1_e40/                   ← another epoch of the same training (optional)
├── previews/me_v1/                  ← training previews, to choose an epoch
└── results/test01/                  ← out.mp4, compare.mp4, check_*.png, ref.png
```
В `~/wan/loras/` должны быть **только твои** LoRA. Служебные (lightx2v, relight) `setup.sh` скачивает на под сам, их скачивать не нужно.

### 4.2. На поде

```
/workspace/
├── Wan2.2-lora/                     ← scripts (git clone)
├── queue.txt                        ← your queue (rsync from the PC)
├── models/                          ← ~125 GB, downloaded by setup.sh
│   ├── diffusion_models/
│   │   ├── wan2.2_t2v_high_noise_14B_fp16.safetensors   ← Wan T2V (training, reference pictures)
│   │   ├── wan2.2_t2v_low_noise_14B_fp16.safetensors
│   │   └── wan2.2_animate_14B_int8_convrot.safetensors  ← Wan Animate (replacing a person)
│   ├── text_encoders/               ← umT5: .pth for training, fp8 for ComfyUI
│   ├── vae/  clip_vision/           ← helpers
│   ├── detection/                   ← YOLO + ViTPose (find the person, pose, face)
│   ├── sam2/                        ← SAM2 (person mask by your click)
│   └── loras/
│       ├── lightx2v_*.safetensors, wan2.2_*_relight_*.safetensors   ← service LoRAs
│       ├── me_v1/me_v1.safetensors + info.json                      ← your LoRA (after --pick)
│       └── me_v1_e40/...                                            ← extra version (--as)
├── jobs/
│   ├── train/me_v1/                 ← one training job
│   │   ├── images/                  ← photos + .txt captions
│   │   ├── caption_prompt.txt       ← (optional) your instruction for auto captions
│   │   ├── preview_prompts.txt      ← (optional) your preview prompts
│   │   ├── job.env  train.env       ← trigger / training settings (written by the script)
│   │   ├── dataset.toml, .preview_prompts.txt, cache/   ← generated, do not edit
│   │   ├── output/
│   │   │   ├── me_v1-000005.safetensors … me_v1-000035.safetensors  ← LoRA after epoch 5…35
│   │   │   ├── me_v1.safetensors    ← LoRA after the last epoch (40)
│   │   │   ├── me_v1-0000NN-state/  ← resume point if the pod stops mid-training
│   │   │   └── sample/              ← previews: me_v1_e000025_02_….png
│   │   └── logs/
│   ├── video/test01/                ← one video job
│   │   ├── video.mp4 audio.m4a frame0.jpg pick.html job.env   ← from --prep
│   │   ├── refs/ref_01.png …        ← reference candidates (--refs)
│   │   ├── ref.png, ref_padded.png  ← the reference used (padded to the clip size)
│   │   ├── check_mask.png           ← frame 0: who is replaced (black area)
│   │   ├── check_pose.png, check_face.png
│   │   ├── out.mp4                  ← RESULT with the original sound (latest run)
│   │   ├── out_<date>_seed42.mp4    ← every run is kept
│   │   ├── compare.mp4              ← original | result side by side
│   │   └── logs/
│   └── .comfy-output/               ← ComfyUI temp files (moved out automatically)
├── ComfyUI/, musubi-tuner/, venvs/, .python/, .local/   ← installed software
├── logs/                            ← setup-*.log, comfyui-server.log, queue logs
└── .state/                          ← locks (no two GPU jobs at once), setup marker
```

### 4.3. В репозитории

```
Wan2.2-lora/
├── bin/
│   ├── setup.sh         ← install everything on a pod (~10 min, re-run safe)
│   ├── train_lora.sh    ← photos → captions → training → previews → --pick
│   ├── make_video.sh    ← --prep, references, person replacement, queue
│   ├── face_swap.sh     ← только лицо (FaceFusion), тело/одежда/фон из оригинала
│   ├── undress.sh       ← фото → без одежды (маска + SDXL inpaint), референс для Animate
│   ├── webapp.sh        ← веб-панель на поде (установка этапов, загрузка, прогресс, результат)
│   ├── webapp.py        ← бэкенд панели (FastAPI): очередь, SSE, файлы
│   ├── webapp_pipelines.py ← сценарии панели (команды для face_swap/undress/make_video)
│   ├── comfy.py         ← builds the ComfyUI workflows (prompts, models, sampler settings)
│   ├── comfyui.sh       ← start ComfyUI by hand (UI on port 8188)
│   └── lib.sh           ← shared paths and helpers
├── config/
│   ├── versions.sh      ← pinned versions (torch, ComfyUI, musubi, node packs, captioner)
│   └── models.tsv       ← list of models setup.sh downloads
├── docs/
│   ├── manual.md / manual.html   ← this guide
│   ├── step-by-step.md           ← short version
│   └── pipeline.html             ← diagram
└── tools/build_manual.py         ← rebuilds manual.html from manual.md
```

---

## 5. Сессия на поде: запуск

Каждая сессия начинается одинаково.

```mermaid
flowchart TD
  A["RunPod → Pods → Deploy<br/>A40 · CUDA 12.8+ · диск 200 ГБ"] --> B["Connect → SSH over exposed TCP<br/>IP и порт → ~/.ssh/config"]
  B --> C["ssh pod"]
  C --> D["git clone → tmux new -s work → setup.sh<br/>~10 мин"]
  D --> E{"Что делаем?"}
  E -->|"новая LoRA"| F["Сценарий А<br/>(раздел 6)"]
  E -->|"ролики"| G["Сценарий Б<br/>(раздел 7)"]
  F --> H["Скачать LoRA и результаты к себе"]
  G --> H
  H --> I["Terminate"]
```

### 5.1. Создать под
RunPod → **Pods** → **Deploy**:
1. **GPU**: **A40**, **RTX A6000** или **L40S** (48 ГБ). Регион любой, где карта есть.
2. Фильтр **CUDA Versions**: отметь **12.8 и новее**.
3. Шаблон: **Runpod PyTorch** (Ubuntu 22.04 или 24.04).
4. **Edit Template**:
   - диск под `/workspace` — **200 ГБ**: поле Volume Disk, как в первый раз, а если его нет — Container Disk;
   - Expose TCP Ports: **22**, HTTP Ports: **8188**;
   - по желанию переменная `HF_TOKEN`.
5. Тариф **On-Demand**. Spot дешевле, но его могут прервать посреди работы.
6. **Deploy**.

### 5.2. Подключиться
1. Открой под → **Connect** → строка **SSH over exposed TCP** (или Direct TCP ports): `IP:PORT → :22`.
2. **[ПК]** в `~/.ssh/config`, блок `Host pod`, поменяй `HostName` на IP и `Port` на порт.
3. **[ПК]** проверь:
   ```bash
   ssh pod
   nvidia-smi              # should show A40 / A6000 / L40S
   ```

### 5.3. Установка
**[ПОД]** команды **по одной**. Не вставляй их пачкой, иначе `setup.sh` запустится дважды:
```bash
git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
tmux new -s work
bash /workspace/Wan2.2-lora/bin/setup.sh
```
Через ~10 минут появится `done in …`. Строку `… is on the pod's own disk` можно не бояться: это просто напоминание скачать результаты до Terminate.

Если хочешь проверить, что всё работает: `bash /workspace/Wan2.2-lora/bin/setup.sh --verify`. Должно быть `CUDA: True` и `ok: ComfyUI + node packs import`.

---

## 6. Сценарий А: сделать LoRA

```mermaid
flowchart TD
  ph["Фото<br/>images/"] --> cap["Подписи<br/>Qwen2.5-VL"]
  cap --> chk["Ты проверяешь .txt"]
  chk --> cache["Кэш<br/>VAE + umT5"]
  cache --> tr["Обучение musubi<br/>high + low noise · 40 эпох"]
  tr --> ck["Каждые 5 эпох:<br/>версия LoRA + 3 превью"]
  ck --> pick["Ты выбираешь эпоху<br/>#45;#45;pick N"]
  pick --> pub[("models/loras/me_v1/<br/>me_v1.safetensors + info.json")]
  pub --> home[("~/wan/loras/me_v1")]
```

### 6.1. Фото (дома)
Положи **20–40** фото в `~/wan/photos/me_v1/`:
- [ ] на каждом **только ты**;
- [ ] разные ракурсы (анфас, вполоборота, профиль), свет, фон, одежда;
- [ ] 5–7 фото **в полный рост**, остальные — крупный и средний план;
- [ ] лицо в фокусе, без тёмных очков, масок и сильных фильтров;
- [ ] у скриншотов из соцсетей **обрежь интерфейс**: иконки, ник, подписи, полосу прогресса. Иначе LoRA их запомнит;
- [ ] `.heic` с iPhone переведи в `.jpg`.

### 6.2. Отправить фото и сделать подписи
**[ПК]**
```bash
rsync -avP --mkpath ~/wan/photos/me_v1/ pod:/workspace/jobs/train/me_v1/images/
```
**[ПОД]** (в tmux)
```bash
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --trigger sofiaL1 --caption-only
rm -rf ~/.cache/captioner          # frees 17 GB: the captioning model is not needed any more
```
- `--name me_v1` — имя LoRA и папки обучения. Для новой LoRA придумай новое: `me_v2`, `me_summer`…
- `--trigger sofiaL1` — слово-триггер. Пишется один раз, потом скрипт помнит его сам (`job.env`).

### 6.3. Проверить подписи
**[ПК]**
```bash
rsync -avP pod:'/workspace/jobs/train/me_v1/images/*.txt' ~/wan/photos/me_v1/
```
Открой несколько `.txt`. Хорошая подпись выглядит так:
```
sofiaL1, the person with short dark hair stands in a sunny park, smiling, wearing a white t-shirt and jeans, trees in the background, medium shot, natural daylight.
```
Правила:
- триггер стоит **первым**;
- описаны **одежда, причёска, поза, фон, свет, план**. Всё, что описано, LoRA считает «сменным»;
- **не описаны черты лица** (глаза, нос, форма лица, возраст). Всё не описанное LoRA привяжет к триггеру, то есть к тебе;
- **причёска описана обязательно**, иначе её будет трудно поменять (например, на светлые волосы Наруто).

Исправил что-то — отправь обратно:
```bash
rsync -avP ~/wan/photos/me_v1/*.txt pod:/workspace/jobs/train/me_v1/images/
```
После первой сессии подписи остаются у тебя в `~/wan/photos/me_v1/`. В следующий раз отправляй их вместе с фото, и шаг подписей пропустится сам.

### 6.4. Обучение
**[ПОД]** (в tmux)
```bash
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1
```
Что происходит:
1. Кэш: ~1 минута.
2. Загрузка двух моделей по 28 ГБ и 3 стартовых превью (картинки **до** обучения): ~5 минут.
3. Строка прогресса: `steps: 12%| 175/1400 [18:20<2:08:00, 6.28s/it, avr_loss=0.05]`. На A40 один шаг занимает ~6.3 с; 35 фото × 40 эпох = 1400 шагов ≈ **2 ч 25 мин** плюс ~23 минуты превью.

Можно выйти из tmux (**Ctrl+B, D**) и закрыть ноутбук. Вернуться: `ssh pod`, затем `tmux attach -t work`. За нагрузкой следи в RunPod → под → **Telemetry**: GPU Utilization ~100%, VRAM ~36 из 45 ГБ — это норма.

Если обучение прервалось, а под жив (например, процесс упал или ты нажал Ctrl+C), та же команда продолжит с последней сохранённой эпохи. Если удалить под, пропадёт и незаконченное обучение.

### 6.5. Выбрать эпоху по превью
**[ПК]** (можно скачивать по ходу обучения, rsync докачивает только новое)
```bash
rsync -avP pod:/workspace/jobs/train/me_v1/output/sample/ ~/wan/previews/me_v1/
```
Как читать имена файлов:
```
me_v1_000000_00_….png    ← before training (for comparison)
me_v1_e000025_02_….png   ← epoch 25 (this number goes to --pick), prompt 02
```
| Промпт | Что на картинке | Что проверяет |
|---|---|---|
| `00` | портрет крупным планом | похож ли ты |
| `01` | кожаная куртка, ночной город | слушается ли одежды и фона |
| `02` | ниндзя, светлые торчащие волосы | меняется ли причёска |

Бери **самую раннюю** эпоху, где на `00` уже явно ты, а на `02` волосы и костюм меняются. Обычно это 20–35. Превью рисует одна модель (low noise), поэтому они «сыроваты» — смотри на похожесть лица.

### 6.6. Опубликовать и забрать
**[ПОД]**
```bash
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --pick 30
# optional: keep another epoch as its own LoRA
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --pick 40 --as me_v1_e40
```
**[ПК]** (только твои папки, без слеша на конце):
```bash
rsync -avP pod:/workspace/models/loras/me_v1 ~/wan/loras/
rsync -avP pod:/workspace/models/loras/me_v1_e40 ~/wan/loras/
```
`--pick` кладёт выбранную версию в `models/loras/ИМЯ/ИМЯ.safetensors` вместе с `info.json` (триггер, эпоха, настройки). `make_video.sh` берёт LoRA именно оттуда. Выбор можно менять сколько угодно, пока под жив.

---

## 7. Сценарий Б: ролики с готовой LoRA

```mermaid
flowchart TD
  clip["clip.mp4"] --> prep["#45;#45;prep (дома)<br/>16 к/с · ~832×480 · звук отдельно"]
  prep --> pick["pick.html<br/>клик → #45;#45;point"]
  pick --> q["queue.txt"]
  q --> ref["Референс<br/>LoRA + #45;#45;ref-prompt → ref.png"]
  q --> sam["SAM2 по точке<br/>маска человека"]
  sam --> pose["ViTPose<br/>поза + лицо"]
  ref --> anim["Wan 2.2 Animate<br/>замена"]
  sam --> anim
  pose --> anim
  anim --> enc["ffmpeg + звук оригинала"]
  enc --> out[("out.mp4 · compare.mp4")]
```

### 7.1. Подготовить ролик (дома, бесплатно)
**[ПК]** каждый ролик — в свою папку задания, под именем `clip.*`:
```bash
mkdir -p ~/wan/ws/jobs/video/test01
cp ~/wan/clips/my_video.mp4 ~/wan/ws/jobs/video/test01/clip.mp4
cd ~/workspace/github/Wan2.2-lora
WORKSPACE=~/wan/ws bash bin/make_video.sh test01 --prep --lora me_v1 --start 10 --max-seconds 5
```
- `--start 10 --max-seconds 5` — взять кусок 10–15 с. 5 секунд = 81 кадр = **один проход** генерации, это быстрее всего.
- `--lora me_v1` — подставит имя LoRA в команду на странице выбора.
- `--hq` — подготовить в ~720p вместо ~480p. Выйдет в 2–3 раза дольше.

Какой ролик подойдёт:
- кусок **без монтажных склеек** (одна сцена);
- нужный человек **виден на первом кадре** (на `--start`);
- лучше всего — живые люди. Аниме под реалистичную LoRA выглядит чужеродно, и поза определяется хуже;
- лучше, если человек целиком в кадре и не закрыт другими.

Посмотреть вырезанный кусок: `xdg-open ~/wan/ws/jobs/video/test01/video.mp4`.

### 7.2. Выбрать человека
**[ПК]** `xdg-open ~/wan/ws/jobs/video/test01/pick.html`
- **клик** в середину тела того, кого заменить на тебя (зелёная точка). Можно 2–4 точки на нём же: голова, грудь, ноги;
- **Shift + клик** — на соседа, если люди стоят вплотную (красная точка);
- **«Скопировать команду»** и вставь её **отдельной строкой** в `~/wan/queue.txt`.

При кликах файлы не создаются: страница только собирает команду.

### 7.3. Очередь: `~/wan/queue.txt`
Одна строка — один ролик. Можно дописывать параметры:
```
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 202,254 --point 214,652 --lora me_v1 --ref-prompt "orange and black ninja jumpsuit, metal forehead protector, spiky blond hair"
bash /workspace/Wan2.2-lora/bin/make_video.sh test01 --point 202,254 --point 214,652 --lora me_v1 --seed 7
test02 --point 300,180 --not 520,200 --lora me_v1_e40
```
Начало строки `bash …/make_video.sh` можно оставить или убрать. Строки с `#` пропускаются.

### 7.4. Отправить и запустить
**[ПК]**
```bash
rsync -avP --mkpath ~/wan/loras/ pod:/workspace/models/loras/
rsync -avP --mkpath --exclude='clip.*' ~/wan/ws/jobs/video/ pod:/workspace/jobs/video/
rsync -avP ~/wan/queue.txt pod:/workspace/queue.txt
```
LoRA отправлять не нужно, если ты в этой же сессии её и обучил.

**[ПОД]** (в tmux)
```bash
bash /workspace/Wan2.2-lora/bin/make_video.sh --queue /workspace/queue.txt
```
Первый ролик идёт дольше: запускается ComfyUI и грузятся модели. Следующие делаются быстрее, модели уже в памяти.

### 7.5. Забрать результаты
**[ПК]**
```bash
rsync -avPm --include='*/' --include='out*.mp4' --include='compare.mp4' --include='check_*.png' --include='ref.png' \
  --exclude='*' pod:/workspace/jobs/video/ ~/wan/results/
xdg-open ~/wan/results/test01/compare.mp4
```
| Файл | Что смотреть |
|---|---|
| `out.mp4` | результат со звуком оригинала |
| `compare.mp4` | оригинал и результат рядом |
| `check_mask.png` | первый кадр: **кого заменили** (чёрная область) |
| `check_pose.png` | найденная поза: скелет должен лежать на человеке |
| `check_face.png` | найденное лицо |
| `ref.png` | каким ты получился на референсе |

### 7.6. Не получилось — что менять
| Что не так | Что сделать |
|---|---|
| Заменили не того / не целиком | Точка в центр тела, ещё 1–3 точки на нём, `--not` на соседа |
| Не похоже на тебя | Новый референс: `--ref-prompt "..."`. Или выбрать из нескольких: `--refs --count 4`, потом `--ref refs/ref_03.png`. Или своё фото в полный рост: `rsync -avP photo.jpg pod:/workspace/` и `--ref /workspace/photo.jpg` |
| Хочется другой вариант | `--seed 7` (любое число) |
| Свет персонажа не совпадает со сценой | `--relight 1.0` (по умолчанию), попробуй `0.5` |
| Лицо «плывёт» | Эксперимент: `--identity 0.4` — твоя LoRA поверх модели Animate |
| Нужно лучше качество | `--prep --hq` (720p) и новый выбор точки: координаты меняются |

`ref.png` переиспользуется, пока ты не укажешь новый `--ref-prompt`.

---

## 8. Где менять промпты

```mermaid
flowchart LR
  subgraph TRAIN["Обучение LoRA"]
    capp["caption_prompt.txt<br/>инструкция для подписей"] --> txt[".txt подписи к фото"]
    trig["#45;#45;trigger sofiaL1"] --> txt
    txt --> lora[("LoRA")]
    prev["preview_prompts.txt"] --> pv["превью эпох"]
  end
  subgraph VIDEO["Видео"]
    rp["#45;#45;ref-prompt<br/>во что одеть"] --> refimg["ref.png"]
    pr["#45;#45;prompt<br/>сцена и движение"] --> anim["Wan Animate"]
    neg["WAN_NEGATIVE<br/>bin/comfy.py"] --> anim
    refimg --> anim
  end
  lora --> refimg
```

| Что | Где менять | На что влияет | По умолчанию |
|---|---|---|---|
| **Подписи к фото** | файлы `.txt` рядом с фото (`~/wan/photos/me_v1/`, на поде `jobs/train/me_v1/images/`) | **главное для качества LoRA** | пишет Qwen2.5-VL |
| **Инструкция для автоподписей** | файл `jobs/train/ИМЯ/caption_prompt.txt` на поде, создать перед `--caption-only` | только фото **без** `.txt` | в `bin/train_lora.sh`, переменная `CAPTION_PROMPT` |
| **Триггер** | `--trigger` при первом запуске, хранится в `jobs/train/ИМЯ/job.env` и в `info.json` LoRA | обучение; сам подставляется в промпты референса | — |
| **Промпты превью** | файл `jobs/train/ИМЯ/preview_prompts.txt` на поде, до запуска обучения | только тестовые картинки | портрет / куртка в городе / ниндзя (`bin/train_lora.sh`, `write_preview_prompts`) |
| **Образ на видео** | `--ref-prompt "..."` в строке очереди или команде | одежда, причёска, вид на `ref.png` → на видео | `DEFAULT_REF_PROMPT` в `bin/make_video.sh`: в полный рост, серый фон |
| **Промпт сцены** | `--prompt "..."` | слабо: Animate берёт движение из ролика | `the person moves naturally, realistic video, natural lighting` (`bin/comfy.py`) |
| **Негативный промпт** | `WAN_NEGATIVE` в `bin/comfy.py` | чего избегать (стандартный от Wan, на китайском) | менять обычно не нужно |

### 8.1. Примеры
**Свой промпт для подписей** — `jobs/train/me_v1/caption_prompt.txt`:
```
Describe this photo in one or two plain English sentences. Mention clothing, hairstyle and hair color, pose, background, lighting and framing. Do not describe the face. Refer to the subject as 'the person'.
```

**Свои превью** — `jobs/train/me_v1/preview_prompts.txt`. Одна строка — одна картинка, `{trigger}` заменится на триггер:
```
{trigger}, close-up portrait, looking at the camera, soft light --w 640 --h 832 --f 1 --d 42 --s 20
{trigger} as a ninja, orange jumpsuit, spiky blond hair, cinematic --w 832 --h 640 --f 1 --d 44 --s 20
{trigger}, full body, black suit, standing on a beach at sunset --w 640 --h 960 --f 1 --d 45 --s 20
```
Опции: `--w`/`--h` — размер (кратно 16), `--f 1` — картинка, а не видео, `--d` — сид, `--s` — шаги. Ещё есть `--fs` (flow shift), `--l` (CFG) и `--n` (негативный промпт).

**Образ на видео** (`--ref-prompt` пишут по-английски, триггер добавится сам):
```
--ref-prompt "orange and black ninja jumpsuit, metal forehead protector, spiky blond hair"
--ref-prompt "black leather jacket, white t-shirt, blue jeans, sneakers"
--ref-prompt "elegant black suit and tie, slicked back hair"
```

---

## 9. Все параметры

### 9.1. `train_lora.sh`
| Параметр | По умолчанию | Что это |
|---|---|---|
| `--name ИМЯ` | — | имя LoRA и папки обучения |
| `--trigger СЛОВО` | — | слово-триггер (один раз) |
| `--caption-only` | | только подписи, без обучения |
| `--pick N` | | опубликовать эпоху N |
| `--pick N --as ДРУГОЕ` | | опубликовать эпоху N под другим именем |
| `--clean` | | удалить кэш, точки возобновления и невыбранные эпохи |
| `--queue ФАЙЛ` | | несколько обучений подряд, строки `ИМЯ ТРИГГЕР` |
| `--epochs` / `--save-every` | 40 / 5 | эпохи / как часто сохранять версию и превью |
| `--lr` | 2e-4 | скорость обучения |
| `--dim` / `--alpha` | 32 / 16 | «размер» LoRA |
| `--resolution` | 960 | размер фото при обучении |
| `--repeats` | 1 | повторов каждого фото за эпоху |
| `--shift` | 3.0 | discrete flow shift |
| `--seed` | 42 | сид обучения |
| `--mem` | auto | `gpu` (48 ГБ), `offload`, `swap:N` (24 ГБ) |
| `--no-previews` / `--recache` / `--restart` / `--dry-run` | | без превью / пересчитать кэш / учить заново / только показать команды |

### 9.2. `make_video.sh`
| Параметр | По умолчанию | Что это |
|---|---|---|
| `--prep` | | подготовить ролик(и): `test01 test02 --prep` |
| `--start` / `--max-seconds` | 0 / 10 | откуда и сколько секунд брать |
| `--fps` | 16 | кадров в секунду (Wan работает на 16) |
| `--hq` | 480p | ~720p |
| `--clip ФАЙЛ` | `clip.*` | взять другой файл ролика |
| `--point X,Y` | — | точка на заменяемом человеке (можно несколько) |
| `--not X,Y` | — | точка «не он» (можно несколько) |
| `--lora ИМЯ` | — | чья LoRA (папка в `models/loras/`) |
| `--ref ФАЙЛ` | — | своё фото-референс вместо LoRA |
| `--ref-prompt "…"` | серый фон, в полный рост | образ на референсе (новый `ref.png`) |
| `--refs --count N` | 4 | только нарисовать N референсов на выбор |
| `--ref-seed` | 42 | сид референса |
| `--fast` | | референсы за 4 шага вместо 20 |
| `--prompt "…"` | см. раздел 8 | промпт сцены |
| `--seed` / `--steps` | 42 / 6 | вариант / шаги генерации |
| `--relight` | 1.0 | подгонка света под сцену |
| `--identity X` | выкл. | эксперимент: LoRA лица на модели Animate |
| `--keep-frames` / `--dry-run` | | оставить PNG-кадры / только записать граф |
| `--queue ФАЙЛ` / `--stop` | | очередь / остановить фоновый ComfyUI |

### 9.3. `setup.sh`
`--verify` — глубокая проверка; `--no-models` — без моделей; `--only ШАГ` — один шаг (`system`, `uv`, `python`, `musubi`, `comfyui`, `facefusion`, `models`, `verify`).

`--stage face|photo|video|t2v|full` — ставить только нужное: `face` (~3 ГБ, FaceFusion), `photo` (~30 ГБ, SDXL inpaint), `video` (~50 ГБ, + Animate), `t2v` (~67 ГБ, текст → видео), `full` (~138 ГБ, + обучение LoRA). Алиасы: `--face-only`, `--undress-only`, `--animate-only`.

---

## 10. Время и деньги (A40, ~$0.59/ч)

| Что | Время | Деньги |
|---|---|---|
| Установка `setup.sh` | ~10 мин | ~$0.10 |
| Подписи (35 фото, с загрузкой модели) | ~3–5 мин | ~$0.05 |
| Обучение LoRA (35 фото, 40 эпох) | ~2 ч 50 мин (измерено) | ~$1.70 |
| Первый ролик 5 с в сессии | ~8–10 мин (оценка) | ~$0.10 |
| Каждый следующий ролик 5 с | ~4–5 мин (оценка) | ~$0.05 |
| Ролик 5 с в 720p (`--hq`) | ~12–15 мин (оценка) | ~$0.15 |

Время роликов пока оценочное: после первых настоящих генераций его стоит уточнить.

---

## 11. Перед Terminate

- [ ] LoRA у тебя: `ls ~/wan/loras/me_v1/` → `me_v1.safetensors`, `info.json`
- [ ] Результаты у тебя: `ls ~/wan/results/*/out.mp4`
- [ ] После обучения: подписи `.txt` в `~/wan/photos/me_v1/`, превью в `~/wan/previews/me_v1/`

Потом RunPod → под → **Terminate**.

---

## 12. Частые проблемы

| Сообщение / симптом | Причина и решение |
|---|---|
| `ssh pod` спрашивает пароль | Проверь `IdentitiesOnly yes` в `~/.ssh/config`. Ключ добавлен в RunPod **до** создания пода? Если нет, добавь его на поде в `~/.ssh/authorized_keys` (строка начинается с `ssh-ed25519`, первая буква важна) и выполни `service ssh start` |
| `Too many authentication failures` | Нет `IdentitiesOnly yes` |
| `… is already running in another terminal` | Задача уже идёт: `tmux attach -t work`. Две GPU-задачи сразу не запускаются специально |
| `size mismatch … got 0` при установке | Запускались два `setup.sh` сразу. Запусти один ещё раз: скачанное не перекачивается |
| `DiT weights are in fp16, mixed precision must be fp16` | Старые скрипты: `git -C /workspace/Wan2.2-lora pull` |
| `no GPU visible` | Под без GPU или не той: нужна A40 / A6000 / L40S |
| `not enough space` | Диск меньше 200 ГБ, или осталась модель подписей: `rm -rf ~/.cache/captioner` |
| Скачивание LoRA очень долгое | Скачивай **только свои** папки (`me_v1`), а не всю `models/loras/` |
| Заменили не того | См. раздел 7.6 |
| Скрипт упал | Лог в `jobs/…/logs/`, сервер ComfyUI — `/workspace/logs/comfyui-server.log` |

---

## 13. Шпаргалка

```bash
# --- every session (POD), one by one ---
git clone https://github.com/Kaame1/Wan2.2-lora.git /workspace/Wan2.2-lora
tmux new -s work
bash /workspace/Wan2.2-lora/bin/setup.sh

# --- LoRA ---
rsync -avP --mkpath ~/wan/photos/me_v1/ pod:/workspace/jobs/train/me_v1/images/              # PC
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --trigger sofiaL1 --caption-only   # POD
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1                                     # POD
rsync -avP pod:/workspace/jobs/train/me_v1/output/sample/ ~/wan/previews/me_v1/                 # PC
bash /workspace/Wan2.2-lora/bin/train_lora.sh --name me_v1 --pick 30                           # POD
rsync -avP pod:/workspace/models/loras/me_v1 ~/wan/loras/                                       # PC

# --- videos ---
WORKSPACE=~/wan/ws bash bin/make_video.sh test01 --prep --lora me_v1 --start 10 --max-seconds 5 # PC, in the repo
rsync -avP --mkpath ~/wan/loras/ pod:/workspace/models/loras/                                   # PC
rsync -avP --mkpath --exclude='clip.*' ~/wan/ws/jobs/video/ pod:/workspace/jobs/video/          # PC
rsync -avP ~/wan/queue.txt pod:/workspace/queue.txt                                             # PC
bash /workspace/Wan2.2-lora/bin/make_video.sh --queue /workspace/queue.txt                      # POD
rsync -avPm --include='*/' --include='out*.mp4' --include='compare.mp4' --include='check_*.png' --include='ref.png' --exclude='*' pod:/workspace/jobs/video/ ~/wan/results/   # PC

# --- then: Terminate ---
```
