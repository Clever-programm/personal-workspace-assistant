# Personal OS, Android

Каркас клиента. Речь остаётся на телефоне (sherpa-onnx: сначала QNN, затем XNNPACK). Чат ходит в уже существующий `/ws/chat`. Дашборды читают `/api/dashboard/tasks`, `/api/dashboard/finance/accounts` и `/api/dashboard/finance/envelopes`. Подтверждение формы — это prompt с `confirm_and_submit`, а не новый маршрут.

Банковские пуши шлёт `NotificationListenerService` на `POST /internal/bank-push`. Caddy этот путь не проксирует: в приложении задаётся https-хост, путь вебхука фиксированный.

Модели sherpa кладутся в каталог приложения `files/sherpa/`: `encoder.onnx`, `decoder.onnx`, `joiner.onnx`, `tokens.txt`, `silero_vad.onnx`, `vits-ru.onnx`, `vits-tokens.txt`. AAR, если он есть, лежит в `android/app/libs/sherpa-onnx.aar`. Без AAR сборка использует заглушку и на устройстве сообщает, что библиотеки нет.
