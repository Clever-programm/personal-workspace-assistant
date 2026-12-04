# Personal OS

Личный контур для учёбы, GitLab, финансов, маркетплейсов и черновиков форм. Домашний сервер держит PostgreSQL, Redis, Qdrant и локальную модель. Телефон позже распознаёт и озвучивает речь сам; на сервер уходит уже текст.

Сейчас в репозитории скелет MCP-серверов и ядро:

- вход в два шага (пароль, затем TOTP) и JWT;
- дашборды по таблицам из `ARCHITECTURE.md`;
- WebSocket `/ws/chat`: LangGraph, Ollama по OpenAI-совместимому API, внешние MCP по SSE;
- нарезка ответа модели по предложениям (`speech_chunk`);
- терминальный TUI для отладки.

Парсеры сайтов и Playwright живут не в `core/`. Пока каталоги `mcp_servers/` почти пустые: инструментов нет, в compose их сервисов нет.

## Состав

| Путь | Зачем |
| --- | --- |
| `core/` | FastAPI, LangGraph, доступ к Postgres и Redis |
| `cli/` | TUI (`python -m cli`) |
| `mcp_servers/` | по домену, эталон в `mcp_servers/_template/` |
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

## Проверки без GPU

```powershell
python -m ruff check core cli tests
python -m ruff format --check core cli tests
python -m mypy --strict core cli tests
python -m pytest
```

Живые Postgres, Redis, Ollama и MCP этим набором не требуются.
