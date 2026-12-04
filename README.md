# Personal OS

Личный контур для учёбы, GitLab, финансов, маркетплейсов и черновиков форм. Домашний сервер держит PostgreSQL, Redis, Qdrant и локальную модель. Телефон позже распознаёт и озвучивает речь сам; на сервер уходит уже текст.

Сейчас в репозитории скелет MCP-серверов и ядро:

- вход в два шага (пароль, затем TOTP) и JWT;
- дашборды по таблицам из `ARCHITECTURE.md`;
- WebSocket `/ws/chat`: LangGraph, Ollama по OpenAI-совместимому API, внешние MCP по SSE;
- нарезка ответа модели по предложениям (`speech_chunk`);
- терминальный TUI для отладки.

Парсеры сайтов и Playwright живут не в `core/`. Доменные каталоги `mcp_servers/` по-прежнему без инструментов и без сервисов в compose. Эталон `mcp_servers/_template/` подключается к PostgreSQL и Redis и перед работой читает `GAME_MODE`. Watchdog — процесс хоста Windows, не часть `core/`.

## Состав

| Путь | Зачем |
| --- | --- |
| `core/` | FastAPI, LangGraph, доступ к Postgres и Redis |
| `cli/` | TUI (`python -m cli`) |
| `mcp_servers/` | по домену, эталон в `mcp_servers/_template/` |
| `watchdog/` | демон Windows: `GAME_MODE` в Redis и выгрузка Ollama |
| `alembic/` | схема PostgreSQL 16 |
| `docker-compose.yml` | Postgres, Qdrant, Redis, Ollama, Caddy, core |
| `SPEC.md`, `ARCHITECTURE.md`, `AGENTS.md` | задание и правила |
| `BACKLOG.md` | что этот срез сознательно не закрывает |

## Требования

Python 3.12, Docker Compose, для модели — NVIDIA GPU, которую забирает сервис `ollama`. Без GPU ядро и тесты поднимаются, чат к модели не ходит.

## Настройка

```powershell
Copy-Item .env.example .env
```

Обязательно заменить плейсхолдеры:

- `POSTGRES_PASSWORD`, `JWT_SECRET`
- `AUTH_PASSWORD` — первый шаг входа
- `TOTP_SECRET` — base32. Тот же секрет добавляется в приложение-аутентификатор. Пока он пуст, `POST /auth/totp` отвечает 503
- `OLLAMA_MODEL` — тег модели в Ollama. Пока пусто, обычный запрос в чат возвращает ошибку и модель не вызывается
- `DOMAIN`, `ACME_EMAIL` — сертификат Caddy

`DATABASE_URL` в `.env.example` указывает на хост `postgres` внутри сети compose. `MCP_SSE_URLS` можно оставить пустым: чат тогда без инструментов.

## Стек

```powershell
docker compose up --build
```

Снаружи публикуется только порт **443**. Postgres, Redis, Qdrant, Ollama и порт core `8000` в compose наружу не проброшены.

Core стартует как `python -m core` и слушает `0.0.0.0:8000` в сети compose. Схему он сам не накатывает. После того как Postgres здоров:

```powershell
docker compose run --rm core alembic upgrade head
```

## Вход

1. `POST /auth/login` с JSON `{"password": "..."}` → `mfa_token` на 5 минут.
2. `POST /auth/totp` с заголовком `Authorization: Bearer <mfa_token>` и JSON `{"code": "123456"}` → `access_token` на 1 час.

Дальше дашборды и WebSocket принимают только access-токен. Токен шага MFA для них не годится. Секреты входа лежат в окружении: в таблице `users` по ERD нет колонок пароля и TOTP.

Дашборды (Bearer access):

- `GET /api/dashboard`
- `GET /api/dashboard/tasks`
- `GET /api/dashboard/finance/accounts`
- `GET /api/dashboard/finance/envelopes`
- `GET /api/dashboard/finance/transactions`
- `GET /api/dashboard/marketplaces/orders`
- `GET /api/dashboard/portfolio`
- `GET /api/dashboard/profile`
- `GET /api/dashboard/documents` — без `encrypted_payload`

Чат: WebSocket `/ws/chat` с `Authorization: Bearer <access_token>` либо `?token=`. Клиент шлёт JSON `{"type":"prompt","text":"...","interface":"mobile_ws"}`. Для TUI интерфейс — `cli`.

Пока модель пишет ответ, законченное предложение (граница `.`, `!` или `?`) уходит событием `{"type":"speech_chunk","text":"..."}`. Хвост без такого знака — `text_tail`, не `speech_chunk`. Вызов инструмента — `tool_call` с именем и аргументами. Если в Redis ключ `GAME_MODE` равен `1`, ядро модель не вызывает.

## TUI

Из корня репозитория, в окружении с установленным пакетом:

```powershell
python -m pip install -e ".[dev]"
python -m cli
```

Сначала пароль, затем код TOTP, затем текст. В журнале по мере потока видны вызовы MCP и их аргументы. Строка `GAME_MODE` читается отдельным запросом в Redis, не из WebSocket.

По умолчанию TUI идёт на `http://127.0.0.1:8000` и `redis://127.0.0.1:6379/0`. Compose эти порты не публикует. Чтобы отлаживать с хоста Windows, пробросьте их сами либо поднимите core на хосте с `DATABASE_URL`, `REDIS_URL` и `OLLAMA_BASE_URL` на localhost. Через Caddy клиент может смотреть на `https://DOMAIN` и `wss://DOMAIN/ws/chat` (`CORE_HTTP_URL`, `CORE_WS_URL`). Без доступного Redis подпись будет `GAME_MODE=недоступен`.

## Game Mode Watchdog

Скрипт `watchdog/game_mode_watchdog.py` работает на хосте Windows 11, не в контейнере и не в `core/`. Каждые 5 секунд он смотрит загрузку RTX 3090 Ti (`pynvml`) и список процессов (`psutil`).

Игра обнаружена, если выполняется хотя бы одно:

- в списке есть процесс Steam-игры: путь содержит `steamapps\common`, имя `GameOverlayUI.exe`, либо прямой родитель — `steam.exe`, а сам процесс не служебный клиент (`steam.exe`, `steamwebhelper.exe`, `steamservice.exe`, `steamerrorreporter.exe`, `streaming_client.exe`);
- загрузка этой видеокарты строго выше 70%, и на ней есть процесс, который не является Ollama или vLLM и не является оболочкой Windows или служебным процессом драйвера NVIDIA.

Открытый клиент Steam без игры флаг не включает. Пока игра есть, скрипт пишет в Redis `GAME_MODE=1` и вызывает `POST {OLLAMA_BASE_URL}/api/generate` с `keep_alive: 0`, чтобы модель сразу ушла из VRAM. Когда игра закрылась — `GAME_MODE=0`. Обратно модель он не грузит: это сделает ядро на следующем запросе, если флаг уже `0`.

Скрипт не читает `.env`: там хосты сети compose. На Windows по умолчанию `redis://127.0.0.1:6379/0` и `http://127.0.0.1:11434`. Compose эти порты наружу не публикует — пробросьте их сами или укажите адрес, который открывается с хоста. `OLLAMA_MODEL` — тот же тег, что у ядра. Пустой тег флаг всё равно ставит, вызов Ollama пропускается: без имени модели выгружать нечего.

```powershell
python -m pip install -e ".[dev,watchdog]"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
$env:OLLAMA_BASE_URL = "http://127.0.0.1:11434"
$env:OLLAMA_MODEL = "your-tag"
$python = (Get-Command python).Source
Start-Process -FilePath $python -ArgumentList "watchdog\game_mode_watchdog.py" -WorkingDirectory (Get-Location) -WindowStyle Hidden
```

`Start-Process` наследует переменные текущего окна и оставляет процесс без консоли. Остановить:

```powershell
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
  Where-Object { $_.CommandLine -like "*game_mode_watchdog.py*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

Чтобы демон поднимался при входе в Windows, один раз запишите те же три переменные в окружение пользователя и зарегистрируйте задачу. После `SetEnvironmentVariable` нужен новый вход, иначе задача их ещё не увидит.

```powershell
[System.Environment]::SetEnvironmentVariable("REDIS_URL", "redis://127.0.0.1:6379/0", "User")
[System.Environment]::SetEnvironmentVariable("OLLAMA_BASE_URL", "http://127.0.0.1:11434", "User")
[System.Environment]::SetEnvironmentVariable("OLLAMA_MODEL", "your-tag", "User")
$python = (Get-Command python).Source
$script = (Resolve-Path .\watchdog\game_mode_watchdog.py).Path
$action = New-ScheduledTaskAction -Execute $python -Argument "`"$script`"" -WorkingDirectory (Get-Location).Path
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "PersonalOS-GameModeWatchdog" -Action $action -Trigger $trigger
```

Снять задачу: `Unregister-ScheduledTask -TaskName "PersonalOS-GameModeWatchdog" -Confirm:$false`.

## Проверки без GPU

```powershell
python -m pip install -e ".[dev,watchdog]"
python -m ruff check core cli tests mcp_servers/_template watchdog
python -m ruff format --check core cli tests mcp_servers/_template watchdog
python -m mypy --strict core cli tests mcp_servers/_template watchdog
python -m pytest
```

Живые Postgres, Redis, Ollama, MCP и видеокарта этим набором не требуются.
