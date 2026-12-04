# АРХИТЕКТУРА СИСТЕМЫ (C4, IDEF0, DFD, ERD)

## 1\. C4 Model (Level 2 — Container Diagram)

```
flowchart TB
    User(["Пользователь"])

    subgraph ExtSystems ["Внешние сервисы"]
        GitLab["Корпоративный GitLab (API)"]
        Univ["ЛК ВУЗа (Web/HTML)"]
        Market["Маркетплейсы (Ozon/WB)"]
        Forms["Сайты хакатонов / Формы"]
    end

    subgraph AndroidApp ["Android Client (SM8850 + 12GB RAM)"]
        UI["Flutter UI (Чат, Дашборды, Подтверждения)"]
        Speech["sherpa-onnx (Hexagon NPU)\nLocal STT + Local TTS"]
        NotifListener["NotificationListenerService\n(Перехват пушей банков)"]
    end

    subgraph WindowsHost ["Windows 11 Host"]
        Watchdog["Game Mode Watchdog\n(Мониторинг GPU и игр)"]
    end

    subgraph DockerEnv ["WSL2 / Docker Compose (Home Server)"]
        Caddy["Caddy Reverse Proxy\n(Static IP:443, TLS, JWT + 2FA)"]
        CLI["TUI / CLI Client (Отладка)"]
        Core["Core Orchestrator\n(FastAPI + LangGraph + WS)"]
        
        subgraph StorageAndAI ["AI & Storage Layer"]
            Ollama["Ollama / vLLM (RTX 3090 Ti)\n(LLM 32B)"]
            PG[("PostgreSQL 16")]
            Qdrant[("Qdrant Vector DB")]
            Redis[("Redis")]
        end

        subgraph MCPCluster ["MCP Servers Cluster (FastMCP)"]
            MCP_Git["mcp-gitlab"]
            MCP_Uni["mcp-university"]
            MCP_Fin["mcp-finance"]
            MCP_Mkt["mcp-marketplaces"]
            MCP_Vault["mcp-vault (Encrypted)"]
            MCP_Web["mcp-browser-agent (Playwright)"]
        end
    end

    User <-->|"Голос / Тач"| UI
    UI <--> Speech
    NotifListener -->|"JSON транзакции (HTTPS)"| Caddy
    UI <-->|"WSS / HTTPS"| Caddy
    User -->|"Терминал"| CLI

    Caddy --> Core
    CLI --> Core
    Watchdog -->|"Флаг GAME_MODE"| Redis

    Core <--> Ollama
    Core <--> PG & Qdrant & Redis
    Core <--> MCP_Git & MCP_Uni & MCP_Fin & MCP_Mkt & MCP_Vault & MCP_Web

    MCP_Git <--> GitLab
    MCP_Uni <--> Univ
    MCP_Mkt <--> Market
    MCP_Web <--> Forms
```

## 2\. IDEF0 (Функциональная модель управления)

```
flowchart LR
    C1["Правила агента (AGENTS.md)"]
    C2["Политика Game Mode (GPU > 70% / Steam)"]
    C3["Безопасность (JWT, 2FA, Fernet, Confirm)"]

    I1["Текстовые команды (после STT на SM8850)"]
    I2["Внешние данные (GitLab, ВУЗ, Пуши банков)"]
    I3["Телеметрия процессов Windows / GPU"]

    subgraph IDEF0 ["Функциональная декомпозиция Personal OS"]
        direction TB
        A1["A1. Мониторинг ресурсов и Game Mode"]
        A2["A2. Авторизация и валидация запроса"]
        A3["A3. Оркестрация и вызов MCP-инструментов"]
        A4["A4. Шифрование, хранение и аналитика"]
    end

    O1["Ответы и скриншоты форм (в Mobile UI)"]
    O2["Структурированные записи в БД"]
    O3["Управление VRAM (Unload LLM / Пауза)"]

    M1["RTX 3090 Ti + 64GB RAM"]
    M2["Локальная LLM 32B"]
    M3["Docker + FastMCP + PostgreSQL"]

    I3 --> A1
    C2 --> A1
    A1 --> O3
    O3 -.-> A3

    I1 --> A2
    C3 --> A2
    A2 --> A3

    C1 --> A3
    A3 <--> A4

    I2 --> A4
    A4 --> O2
    A3 --> O1

    M1 -.-> A1 & A2 & A3
    M2 -.-> A2 & A3
    M3 -.-> A3 & A4
```

## 3\. DFD (Data Flow Diagram — Level 1\)

```
flowchart LR
    ExtUser["Мобильный клиент (SM8850)"]
    ExtAPIs["Внешние API / Сайты"]
    ExtGPU["Драйвер NVIDIA / Windows"]

    P1(("1.0\nКонтроль\nресурсов"))
    P2(("2.0\nШлюз и\nAuth/WSS"))
    P3(("3.0\nПланировщик\nLangGraph"))
    P4(("4.0\nMCP-воркеры\nи Playwright"))
    P5(("5.0\nАгрегатор\nвиджетов"))

    D1[("D1: PostgreSQL 16")]
    D2[("D2: Qdrant")]
    D3[("D3: Redis")]

    ExtGPU -->|"Метрики GPU"| P1
    P1 -->|"GAME_MODE = 1/0"| D3
    P1 -->|"Unload VRAM"| P3

    ExtUser -->|"Текст / Банк-пуш + JWT"| P2
    P2 --> P3

    ExtAPIs <-->|"Запросы / HTML / Формы"| P4
    D3 -.->|"Проверка паузы"| P4

    P3 <-->|"MCP-вызовы"| P4
    P3 <-->|"RAG-контекст"| D2
    P4 -->|"Задачи, транзакции, профиль"| D1
    P4 -->|"Скриншот подтверждения"| P2

    D1 --> P5
    P3 --> P5
    P5 -->|"JSON / Поток предложений"| ExtUser
```

## 4\. ERD (Entity-Relationship Diagram — PostgreSQL 16\)

```
erDiagram
    USERS ||--|| USER_PROFILE : has
    USERS ||--o{ USER_DOCUMENTS : stores
    USERS ||--o{ PORTFOLIO_ITEMS : showcases
    USERS ||--o{ TASKS : manages
    USERS ||--o{ FINANCE_ACCOUNTS : owns
    USERS ||--o{ ENVELOPES : budgets
    USERS ||--o{ MARKETPLACE_ORDERS : tracks
    USERS ||--o{ AGENT_LOGS : initiates

    USER_PROFILE {
        uuid id PK
        uuid user_id FK
        string full_name
        date birth_date
        string phone
        string email
        string telegram_handle
        string github_url
        string university
        string faculty_and_group
        string t_shirt_size
        jsonb skills_matrix
        timestamp updated_at
    }

    USER_DOCUMENTS {
        uuid id PK
        uuid user_id FK
        string doc_type "passport | snils | inn | student_id | cv_pdf"
        bytea encrypted_payload
        string file_path
        date expires_at
        boolean is_sensitive
        timestamp updated_at
    }

    PORTFOLIO_ITEMS {
        uuid id PK
        uuid user_id FK
        string project_name
        string role
        text description
        jsonb tech_stack
        string repo_url
        uuid qdrant_point_id
    }

    TASKS {
        uuid id PK
        string source "gitlab | university | hackathon | manual"
        string external_id
        string title
        text description
        string status "todo | in_progress | review | done"
        int priority
        timestamp deadline
        jsonb metadata
        timestamp created_at
    }

    FINANCE_ACCOUNTS {
        uuid id PK
        string bank_name
        string account_type
        decimal balance
        string currency
        timestamp updated_at
    }

    ENVELOPES {
        uuid id PK
        string category_name
        decimal monthly_limit
        decimal current_spent
        date period_start
    }

    TRANSACTIONS {
        uuid id PK
        uuid account_id FK
        uuid envelope_id FK
        decimal amount
        string type "expense | income | transfer"
        string merchant
        string source "android_push | pdf_statement | manual"
        timestamp transacted_at
    }

    MARKETPLACE_ORDERS {
        uuid id PK
        string platform
        string external_order_id
        string item_name
        decimal price
        string status
        timestamp expected_delivery
        timestamp updated_at
    }

    AGENT_LOGS {
        uuid id PK
        string interface "mobile_ws | cli | cron"
        text user_prompt
        string mcp_tool_called
        jsonb tool_args
        text agent_response
        int execution_time_ms
        timestamp created_at
    }

    FINANCE_ACCOUNTS ||--o{ TRANSACTIONS : records
    ENVELOPES ||--o{ TRANSACTIONS : categorizes
```

