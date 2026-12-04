# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: Personal OS (JARVIS-Core)

## 1\. Общее описание и цели

Модульный программный комплекс для автоматизации личных, учебных (ВУЗ) и рабочих (GitLab) задач, учета финансов, трекинга маркетплейсов и автозаполнения форм (хакатоны, заявки) на базе локальной LLM и распределенной клиент-серверной архитектуры.

## 2\. Аппаратная архитектура и распределение нагрузки

1. **Home Server (Windows 11 \+ WSL2 / Docker):**  
   * **GPU:** NVIDIA RTX 3090 Ti (24 GB VRAM) — выделена исключительно под инференс LLM (модели класса 27B–32B в квантовании Q4\_K\_M / AWQ).  
   * **RAM:** 64 GB DDR5 — PostgreSQL 16, Qdrant, Redis, контейнеры MCP-серверов, headless-браузеры Playwright.  
   * **Сеть:** Статический внешний IP, проброс только порта `443` через Caddy Reverse Proxy.  
2. **Mobile Client (Android — Qualcomm Snapdragon 8 Elite Gen 5 / SM8850 \+ 12 GB RAM):**  
   * Локальный речевой контур (`sherpa-onnx` на Hexagon NPU / Oryon): STT (распознавание голоса) и TTS (озвучка ответов по предложениям).  
   * Нативный перехватчик банковских пушей (`NotificationListenerService`).  
   * UI-клиент (Flutter): чат, дашборды, подтверждение действий агента (Human-in-the-Loop).

## 3\. Стек технологий

* **Backend Core:** Python 3.12+, FastAPI, LangGraph, Pydantic v2, WebSockets.  
* **MCP Layer:** `FastMCP` (каждый домен — отдельный изолированный сервис/контейнер).  
* **LLM Runtime:** Ollama / vLLM (OpenAI-compatible API).  
* **Databases:** PostgreSQL 16 (`SQLAlchemy 2.0 + asyncpg` \+ `Alembic`), Qdrant (RAG), Redis (Pub/Sub, кэш, состояние Game Mode).  
* **Reverse Proxy & Security:** Caddy (авто-SSL Let's Encrypt), JWT \+ TOTP 2FA, Fernet-шифрование чувствительных документов.  
* **Mobile App:** Flutter (Dart) \+ Kotlin MethodChannels (`sherpa-onnx`, `NotificationListenerService`).  
* **CI/CD:** GitHub Actions / GitLab CI с локальным Self-Hosted Runner в WSL2.

## 4\. Функциональные модули (MCP-серверы)

1. **`mcp-gitlab` (Работа):** Интеграция по Personal Access Token. Чтение назначенных Issue, статусов Merge Request, пайплайнов и коммитов.  
2. **`mcp-university` (Учеба):** Парсер личного кабинета ВУЗа (расписание, оценки, дедлайны, скачивание методичек).  
3. **`mcp-finance` (Финансы):** Прием JSON-вебхуков от банковских пушей с Android-клиента, парсинг PDF/CSV-выписок, учет конвертного бюджетирования.  
4. **`mcp-marketplaces` (Маркетплейсы):** Адаптеры для Ozon / Wildberries / Яндекс Маркет (статусы заказов, отслеживание цен, аналитика).  
5. **`mcp-vault` (Цифровой двойник):** Зашифрованное хранилище профиля пользователя (ФИО, ВУЗ, стек, размеры одежды) и документов (паспорт, ИНН, СНИЛС, резюме PDF). Чувствительные поля маскируются в логах.  
6. **`mcp-browser-agent` (Автозаполнение форм):** Автоматизация браузера (`Playwright`). Заполнение форм регистрации (хакатоны и др.) данными из `mcp-vault` и RAG-портфолио. **Обязателен паттерн Human-in-the-Loop:** скриншот заполненной формы отправляется пользователю на подтверждение перед нажатием кнопки Submit.

## 5\. Нефункциональные требования

* **Game Mode Watchdog:** Нативный демон на Windows отслеживает запуск игр (Steam, загрузка GPU \> 70% сторонним процессом). При активации Game Mode выставляет флаг `GAME_MODE=1` в Redis, выгружает LLM из VRAM (`keep_alive: 0`) и ставит на паузу фоновые парсеры.  
* **Стриминг речи:** Core стримит ответ LLM по WebSocket, разбивая по предложениям, чтобы Android-клиент начинал озвучку через локальный TTS с минимальной задержкой.