# Веб-панель заданий (generic media job runner)

Небольшое самохостящееся веб-приложение для RunPod-пода: выбрать сценарий, установить его
этап (зависимости), загрузить файлы, подготовить, при необходимости отметить точки или нарисовать
маску, запустить, следить за логом и скачать результат.

Приложение **ничего не знает о пайплайнах**. Все этапы, сценарии и команды описываются в
`bin/webapp_pipelines.py`. Приложение только исполняет argv, который вернул этот модуль.

## Файлы

```
bin/webapp.sh             запуск (создаёт venv при первом старте)
bin/webapp.py             бэкенд: FastAPI + uvicorn, очередь, SSE, файлы
bin/webapp_pipelines.py   адаптер пайплайнов (здесь заглушка; интегратор заменяет её)
web/index.html            страница (без сборки, без CDN)
web/app.js                интерфейс на чистом JS
web/style.css             стили
```

Зависимости: Python 3.12, `fastapi`, `uvicorn`, `python-multipart`. Больше ничего.

## Запуск

```bash
tmux new -s web
WEB_TOKEN='придумайте-токен' bash bin/webapp.sh
```

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `WORKSPACE` | `/workspace` | корень тома; задания лежат в `$WORKSPACE/jobs/video/<id>/` |
| `WEB_PORT` | `8000` | порт (сервер слушает `0.0.0.0`) |
| `WEB_TOKEN` | пусто | токен входа; если пусто, авторизации нет (скрипт предупредит) |
| `RUNPOD_API_KEY`, `RUNPOD_POD_ID` | — | для кнопки «Terminate pod» |

В RunPod откройте HTTP-порт 8000 в настройках пода и зайдите на
`https://<POD_ID>-8000.proxy.runpod.net/`. Скрипт печатает эту ссылку при старте.

`webapp.sh` создаёт `$WORKSPACE/venvs/web` через `uv` (`$WORKSPACE/.local/bin/uv`), если venv нет
или в нём не хватает пакетов, затем выполняет `exec uvicorn webapp:app --app-dir bin` из корня репо.

Остановка: Ctrl+C. **Текущее задание при этом прерывается** (SIGTERM группе процессов) и
помечается `failed: server restarted`. Иначе после рестарта осиротевший процесс мог бы занимать
GPU одновременно с новым.

## Как это работает

- **Одна очередь, один процесс.** Установки, подготовки и запуски идут через одну очередь в
  одном рабочем потоке, поэтому на GPU всегда работает только одна команда.
- Команда запускается так: `Popen(argv, cwd=<repo>, env=os.environ + WORKSPACE, stdout=log,
  stderr=STDOUT, start_new_session=True)`. В окружение добавляется `PYTHONUNBUFFERED=1`
  (живой лог у Python-скриптов), а `WEB_TOKEN` из него убирается.
- **Отмена:** `killpg(SIGTERM)`, через 10 с `SIGKILL`; состояние `canceled`.
- **Ошибка:** ненулевой код выхода, состояние `failed`, в `error` последние 50 строк лога.
- **Состояние на диске:** `app.json` в папке задания (запись атомарная). Обновление страницы и
  рестарт сервера задания не теряют. Папки в `jobs/video/` без `app.json` (созданные
  shell-скриптами) панель не показывает.
- **Лог (SSE):** `/events` отдаёт лог текущей фазы (`install.log` / `prep.log` / `run.log`) с
  начала и дальше следит за ним; при длинном логе при подключении отдаются последние 2 МБ.
  Каждые 15 с при тишине шлётся комментарий-heartbeat. Интерфейс обрабатывает `\r`
  (прогресс-бары tqdm перерисовываются на месте) и убирает ANSI-цвета. Полоса прогресса берёт
  последнее `NN%` из текущей строки лога, иначе показывает анимированную полосу без процента.

### Состояния

```
run:     created → uploading → preparing → prepped → queued → running → done | failed | canceled
install: created → queued → running → done | failed | canceled
```

К состояниям из спецификации добавлены `preparing` (идёт `prep`) и `queued` (ждёт очереди),
чтобы интерфейс честно показывал, что происходит. Активные состояния: `preparing`, `queued`,
`running`.

При старте сервера задания в активных состояниях помечаются `failed` с ошибкой
`server restarted`. **`prepped` не трогается**: для него ничего не выполнялось, и после рестарта
его можно запустить (в спецификации было «running/prepped → failed»; так пользователь не теряет
готовую разметку).

Новая загрузка файла сбрасывает подготовку (`uploading`, нужно снова «Подготовить»). Задание в
`done`/`failed`/`canceled`, у которого была успешная подготовка, можно «Запустить снова».

## Контракт `bin/webapp_pipelines.py`

Сигнатуры не менять. Модуль импортируется один раз при старте (после правок перезапустите сервер).

```python
STAGES = {"upscale": {"title": "Апскейл", "size_gb": 2, "install": ["bash", "bin/setup.sh", "--stage", "upscale"]}}

PIPELINES = [{
    "id": "upscale_video", "title": "Апскейл видео", "description": "…", "stage": "upscale",
    "inputs":  [{"name": "clip", "type": "video", "required": True, "label": "Видео"}],   # video | image | images
    "options": [{"name": "scale", "type": "int", "default": 2, "label": "Масштаб"}],     # bool | int | float | text
    "picker": "none",                                                                   # point | mask | none
    "outputs": [{"name": "out.mp4", "type": "video"}],
}]

def installed(stage_id) -> bool
def prep(pipeline_id, job) -> list[str] | None              # None: запускать нечего
def run(pipeline_id, job, points, mask_path) -> list[str]   # None тоже допустим: «нечего запускать»
def outputs(pipeline_id, job) -> list[str]                  # имена относительно job["dir"], которые существуют
def pick_frame(pipeline_id, job) -> str | None              # имя относительно job["dir"]
```

- `job = {"id", "dir": "/workspace/jobs/video/<id>", "inputs": {имя: путь | [пути]}, "params": {...}}`;
  пути абсолютные, `params` уже приведены к типам опций.
- `points = [{"x": int, "y": int, "neg": bool}]`: пиксели исходного кадра, может быть пустым.
- `mask_path`: абсолютный путь к `mask.png` (PNG в разрешении кадра, белое на чёрном) или `None`.
- Элементы argv приводятся к `str` (можно передавать `int`, `Path`).
- Функции должны быть быстрыми (копирование/ссылки на файлы). Долгая работа — только в argv.
- `prep()` и `run()` вызываются в момент нажатия кнопки, а не когда подойдёт очередь.
  Исключение в них возвращается пользователю как ошибка, трейсбек пишется в лог фазы.
- `outputs()` может вернуть и папку: панель покажет файлы внутри. Тип вывода берётся из
  `PIPELINES[...]["outputs"]` (по полному имени или имени файла), иначе по расширению.
- Необязательное расширение: у опции может быть `"choices": [...]`, тогда в форме будет
  выпадающий список, а сервер проверит значение.

Обязательные входы проверяются перед `prep()`. Имена входов должны быть «файловыми»
(`[A-Za-z0-9_.-]`), иначе вход пропускается с предупреждением в логе сервера.

## Файлы задания

```
/workspace/jobs/video/<job_id>/
├── app.json          метаданные задания
├── inputs/<name>.<ext>          вход типа video / image
├── inputs/<name>/<i>.<ext>      вход типа images (порядок загрузки, с 0; в UI сортировка по имени)
├── logs/install.log | prep.log | run.log
├── points.json       от выбора точек
├── mask.png          от редактора маски
└── …                 всё, что пишут скрипты (например out/)
```

Загрузка пишется **потоком сразу в папку задания** (свой разбор multipart, без копии во временный
`/tmp` на диске контейнера и без чтения в память; размер не ограничен), сначала в `*.part`, затем
переименовывается. Повторная загрузка входа заменяет его; `?append=true` дописывает к `images`.
Интерфейс грузит `images` пачками (до 20 файлов / 64 МБ на запрос) с прогрессом.

## API

Если задан `WEB_TOKEN`, все `/api/*` и `/files/*` требуют cookie `web_token` (ставится через
`/login`) или заголовок `Authorization: Bearer <token>`.

| Метод | Путь | Ответ |
|---|---|---|
| GET | `/api/state` | `{stages:[{id,title,size_gb,installed,job}], pipelines:[…]}` |
| POST | `/api/stages/{id}/install` | `{job_id}` (если установка уже идёт, `{job_id, already:true}`) |
| GET | `/api/jobs` | `[{id,title,state,kind,created_at,…}]`, новые сверху |
| POST | `/api/jobs` | тело `{pipeline_id, params}` → `{id}` |
| POST | `/api/jobs/{id}/upload/{name}` | multipart `files` (`?append=true` для `images`) → `{ok, files}` |
| POST | `/api/jobs/{id}/prep` | ждёт окончания prep → `{ok, frame_url, picker}` или `{ok:false, state, error}` |
| GET | `/api/jobs/{id}/frame` | картинка из `pick_frame()` |
| POST | `/api/jobs/{id}/points` | `{points:[{x,y,neg}]}` → `{ok}` |
| POST | `/api/jobs/{id}/mask` | multipart `file` (PNG) → `{ok}` |
| POST | `/api/jobs/{id}/run` | ставит в очередь → `{ok}` |
| GET | `/api/jobs/{id}/status` | `{id,state,error,title,…}` + `params, inputs, picker, frame_url, queue_position, logs, has_points, has_mask` |
| GET | `/api/jobs/{id}/events` | `text/event-stream`: события `phase`, `state`, `log`, `end` |
| GET | `/api/jobs/{id}/outputs` | `[{name,url,type,size}]` |
| GET | `/api/jobs/{id}/zip` | потоковый zip: `inputs/`, `logs/`, `points.json`, `mask.png`, результаты |
| POST | `/api/jobs/{id}/cancel` | `{ok, message?}` |
| DELETE | `/api/jobs/{id}` | удалить папку задания (не для активных) |
| POST | `/api/terminate` | `DELETE https://rest.runpod.io/v1/pods/{RUNPOD_POD_ID}` → `{ok, message}` |
| GET | `/api/system` | GPU (`nvidia-smi`), свободное место на `/workspace`, текущее задание, очередь |
| GET | `/files/{job_id}/{path}` | файл с поддержкой HTTP Range (`?download=1` скачивает файлом) |
| GET/POST | `/login`, POST `/logout` | вход по токену, HttpOnly cookie, SameSite=Lax |

Дополнения к спецификации: `/api/system`, `DELETE /api/jobs/{id}`, `?append=true`,
`?download=1`, Bearer-заголовок, лишние поля в `/status`. FastAPI `/docs` отключён (он грузит
Swagger с CDN).

Про прокси RunPod: у прокси таймаут около 100 с на ответ. Если `POST /prep` обрывается прокси,
интерфейс продолжает опрашивать `/status`; сама подготовка на сервере при этом не прерывается.

## Безопасность

- Пути от клиента и из модуля проверяются: без абсолютных путей и `..`. Симлинки разрешены, только
  если ведут внутрь папки задания или `WORKSPACE` (клиент симлинки создать не может).
- Токен не логируется; сравнение с постоянным временем; неверный токен даёт задержку 1 с.
- Без `WEB_TOKEN` любой, у кого есть URL, может запускать установки и задания.

## Сценарии

`bin/webapp_pipelines.py` уже подключён и описывает три сценария:

| id | Этап | Входы | Разметка | Выход |
|---|---|---|---|---|
| `face_swap` | `face` | видео + 1–3 фото лица | точка на лице (контактный лист) | `face_out.mp4`, `face_compare.mp4`, `face_check.png` |
| `photo_undress` | `photo` | фото в полный рост | маска одежды (авто + кисть) | `undressed.png` + варианты в `undress/` |
| `video_undress` | `video` | видео + раздетый референс | точка на человеке | `out.mp4`, `compare.mp4`, `check_*.png` |
| `t2v` | `t2v` | — | — | `out.mp4` (текст → видео, ~5 с) |

Файлы загружаются и подготовка запускается автоматически после выбора; превью показываются сразу. У `photo_undress` по умолчанию включены авто-маска (Segformer), авто-промпт (Qwen2.5-VL) и ControlNet позы, а также подгонка цвета кожи тела под лицо; маску можно поправить кистью.

Этапы ставятся кнопкой «Установить» (это те же `setup.sh --face-only` / `--undress-only` /
`--animate-only`). LoRA для сценариев не обязательна; для `video_undress` её можно указать
в поле «LoRA лица» вместе с силой.

## Чек-лист интегратора

1. `bin/webapp.sh`, `bin/webapp.py`, `bin/webapp_pipelines.py`, `web/*` — в репозитории.
2. Проверить на поде: `WEB_TOKEN=… bash bin/webapp.sh`, открыть порт 8000.
