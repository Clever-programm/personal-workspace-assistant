import "dart:convert";

import "package:flutter/material.dart";
import "package:flutter/services.dart";

import "chat_events.dart";
import "chat_socket.dart";
import "core_api.dart";
import "core_config.dart";
import "platform.dart";
import "speech_queue.dart";
import "tasks.dart";

class PersonalOsApp extends StatefulWidget {
  const PersonalOsApp({super.key, this.speech, this.bank});

  final SpeechBridge? speech;
  final BankBridge? bank;

  @override
  State<PersonalOsApp> createState() => _PersonalOsAppState();
}

class _PersonalOsAppState extends State<PersonalOsApp> {
  final _base = TextEditingController();
  final _password = TextEditingController();
  final _code = TextEditingController();
  final _prompt = TextEditingController();

  CoreConfig? _config;
  CoreApi? _api;
  String? _mfa;
  String? _access;
  String? _status;
  int _tab = 0;

  ChatSocket? _socket;
  SpeechQueue? _speechQueue;
  Stream<Map<String, Object?>>? _mic;
  var _speechReady = false;
  String? _speechNote;
  var _holding = false;
  String _partial = "";
  final List<_Line> _lines = [];
  PendingForm? _pending;

  List<Map<String, Object?>> _tasks = [];
  List<Map<String, Object?>> _envelopes = [];
  List<Map<String, Object?>> _accounts = [];
  String? _accountId;
  String? _envelopeId;
  var _queued = 0;

  SpeechBridge get _speech => widget.speech ?? SpeechBridge();

  BankBridge get _bank => widget.bank ?? BankBridge();

  @override
  void dispose() {
    _base.dispose();
    _password.dispose();
    _code.dispose();
    _prompt.dispose();
    _socket?.close();
    super.dispose();
  }

  Future<void> _signIn() async {
    final config = CoreConfig.parse(_base.text);
    if (config == null) {
      setState(() => _status = "Нужен https-адрес ядра");
      return;
    }
    final api = CoreApi(config);
    try {
      final mfa = await api.login(_password.text);
      if (!mounted) {
        return;
      }
      setState(() {
        _config = config;
        _api = api;
        _mfa = mfa;
        _status = null;
      });
    } on CoreFailure catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _status = error.message);
    }
  }

  Future<void> _confirmCode() async {
    final api = _api;
    final mfa = _mfa;
    if (api == null || mfa == null) {
      return;
    }
    try {
      final access = await api.totp(mfa, _code.text.trim());
      if (!mounted) {
        return;
      }
      setState(() {
        _access = access;
        _status = null;
      });
      await _openChat();
    } on CoreFailure catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _status = error.message);
    }
  }

  Future<void> _openChat() async {
    final config = _config;
    final access = _access;
    if (config == null || access == null || _socket != null) {
      return;
    }
    final socket = ChatSocket(config, access, _onEvent);
    _speechQueue = SpeechQueue(_speech.speak);
    try {
      await socket.connect();
    } on Object catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _status = "Чат: $error");
      return;
    }
    _socket = socket;
    _mic = _speech.mic();
    _mic?.listen((event) {
      final kind = event["kind"];
      final text = event["text"];
      if (text is! String || !mounted) {
        return;
      }
      if (kind == "partial") {
        setState(() => _partial = text);
      } else if (kind == "final" && text.trim().isNotEmpty) {
        _send(text);
      }
    });
    try {
      final provider = await _speech.init();
      if (!mounted) {
        return;
      }
      setState(() {
        _speechReady = true;
        _speechNote = "Речь: $provider";
      });
    } on PlatformException catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _speechNote = error.message ?? error.code);
    }
  }

  void _onEvent(Object event) {
    if (!mounted) {
      return;
    }
    if (event is SpeechChunkEvent) {
      setState(() => _lines.add(_Line("ядро", event.text)));
      _speechQueue?.enqueue(event.text);
      return;
    }
    if (event is TextTailEvent) {
      setState(() => _lines.add(_Line("хвост", event.text)));
      return;
    }
    if (event is ToolResultEvent) {
      final form = pendingFormFromTool(event.name, event.text);
      setState(() {
        _lines.add(_Line("инструмент", "${event.name}: ${event.text}"));
        _pending = form ?? _pending;
      });
      if (form != null) {
        _showForm(form);
      }
      return;
    }
    if (event is ToolCallEvent) {
      setState(() => _lines.add(_Line("вызов", event.name)));
      return;
    }
    if (event is ErrorChatEvent) {
      setState(() => _lines.add(_Line("ошибка", event.detail)));
      return;
    }
  }

  void _send(String text) {
    final spoken = text.trim();
    if (spoken.isEmpty) {
      return;
    }
    _socket?.sendPrompt(spoken);
    setState(() {
      _lines.add(_Line("вы", spoken));
      _partial = "";
      _prompt.clear();
    });
  }

  Future<void> _startPtt() async {
    if (!_speechReady || _holding) {
      return;
    }
    final granted = await _speech.requestMic();
    if (!granted || !mounted) {
      setState(() => _speechNote = "Нет доступа к микрофону");
      return;
    }
    setState(() => _holding = true);
    await _speech.startPtt();
  }

  Future<void> _stopPtt() async {
    if (!_holding) {
      return;
    }
    setState(() => _holding = false);
    await _speech.stopPtt();
  }

  Future<void> _showForm(PendingForm form) async {
    if (!mounted) {
      return;
    }
    await showDialog<void>(
      context: context,
      builder: (context) {
        return AlertDialog(
          title: const Text("Форма ждёт подтверждения"),
          content: _shot(form.screenshotBase64),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text("Отмена"),
            ),
            FilledButton(
              onPressed: () {
                Navigator.pop(context);
                _send(confirmPrompt(form));
              },
              child: const Text("Подтвердить"),
            ),
          ],
        );
      },
    );
  }

  Widget _shot(String raw) {
    try {
      final bytes = base64Decode(raw.replaceAll(RegExp(r"\s"), ""));
      return Image.memory(bytes, gaplessPlayback: true);
    } on FormatException {
      return const Text("Скриншот не разобрался");
    }
  }

  Future<void> _loadTasks() async {
    final api = _api;
    final access = _access;
    if (api == null || access == null) {
      return;
    }
    try {
      final rows = await api.tasks(access);
      if (!mounted) {
        return;
      }
      setState(() {
        _tasks = rows.where(isStudyOrGitlab).toList();
        _status = null;
      });
    } on CoreFailure catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _status = error.message);
    }
  }

  Future<void> _loadMoney() async {
    final api = _api;
    final access = _access;
    if (api == null || access == null) {
      return;
    }
    try {
      final envelopes = await api.envelopes(access);
      final accounts = await api.accounts(access);
      final queued = await _bank.pendingCount();
      if (!mounted) {
        return;
      }
      setState(() {
        _envelopes = envelopes;
        _accounts = accounts;
        _queued = queued;
        _accountId ??= _id(accounts);
        _envelopeId ??= _id(envelopes);
        _status = null;
      });
    } on CoreFailure catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _status = error.message);
    } on PlatformException catch (error) {
      if (!mounted) {
        return;
      }
      setState(() => _status = error.message ?? error.code);
    }
  }

  Future<void> _savePushTarget() async {
    final config = _config;
    final accountId = _accountId;
    final envelopeId = _envelopeId;
    if (config == null || accountId == null || envelopeId == null) {
      setState(() => _status = "Выберите счёт и конверт");
      return;
    }
    await _bank.setTargets(
      accountId: accountId,
      envelopeId: envelopeId,
      pushUrl: config.bankPush.toString(),
    );
    if (!mounted) {
      return;
    }
    setState(() => _status = "Пуши пойдут на ${config.bankPush}");
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: "Personal OS",
      home: _access == null ? _login() : _home(),
    );
  }

  Widget _login() {
    return Scaffold(
      appBar: AppBar(title: const Text("Personal OS")),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          TextField(
            controller: _base,
            decoration: const InputDecoration(labelText: "https://ядро"),
            keyboardType: TextInputType.url,
          ),
          TextField(
            controller: _password,
            decoration: const InputDecoration(labelText: "Пароль"),
            obscureText: true,
          ),
          if (_mfa != null)
            TextField(
              controller: _code,
              decoration: const InputDecoration(labelText: "Код TOTP"),
            ),
          const SizedBox(height: 12),
          FilledButton(
            onPressed: _mfa == null ? _signIn : _confirmCode,
            child: Text(_mfa == null ? "Дальше" : "Войти"),
          ),
          if (_status != null) Text(_status!),
        ],
      ),
    );
  }

  Widget _home() {
    return Scaffold(
      appBar: AppBar(title: const Text("Personal OS")),
      body: IndexedStack(
        index: _tab,
        children: [_chat(), _taskList(), _money()],
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (index) => setState(() => _tab = index),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.mic), label: "Чат"),
          NavigationDestination(icon: Icon(Icons.task_alt), label: "Задачи"),
          NavigationDestination(icon: Icon(Icons.account_balance_wallet), label: "Конверты"),
        ],
      ),
    );
  }

  Widget _chat() {
    return Column(
      children: [
        if (_status != null) ListTile(title: Text(_status!)),
        if (_speechNote != null) ListTile(title: Text(_speechNote!)),
        Expanded(
          child: ListView(
            padding: const EdgeInsets.all(12),
            children: [
              for (final line in _lines) ListTile(title: Text(line.text), subtitle: Text(line.role)),
              if (_partial.isNotEmpty) ListTile(title: Text(_partial), subtitle: const Text("микрофон")),
            ],
          ),
        ),
        Padding(
          padding: const EdgeInsets.all(12),
          child: Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _prompt,
                  decoration: const InputDecoration(hintText: "Сообщение"),
                  onSubmitted: _send,
                ),
              ),
              IconButton(onPressed: () => _send(_prompt.text), icon: const Icon(Icons.send)),
              Listener(
                onPointerDown: (_) => _startPtt(),
                onPointerUp: (_) => _stopPtt(),
                onPointerCancel: (_) => _stopPtt(),
                child: Padding(
                  padding: const EdgeInsets.all(12),
                  child: Icon(Icons.mic, color: _holding ? Colors.red : null),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _taskList() {
    final rows = _tasks;
    return ListView(
      padding: const EdgeInsets.all(12),
      children: [
        FilledButton(onPressed: _loadTasks, child: const Text("Обновить")),
        if (_status != null) Text(_status!),
        if (rows.isEmpty) const Text("Задач университета и GitLab нет"),
        for (final task in rows)
          ListTile(
            title: Text("${task["title"] ?? ""}"),
            subtitle: Text("${task["source"]} · ${task["status"]} · ${task["deadline"] ?? ""}"),
          ),
      ],
    );
  }

  Widget _money() {
    return ListView(
      padding: const EdgeInsets.all(12),
      children: [
        FilledButton(onPressed: _loadMoney, child: const Text("Обновить")),
        Text("В очереди пушей: $_queued"),
        if (_config != null) Text("Вебхук: ${_config!.bankPush}"),
        const Text(
          "Caddy не проксирует /internal/bank-push. Адрес можно сменить только сменой https-хоста ядра.",
        ),
        DropdownButton<String>(
          value: _accountId,
          hint: const Text("Счёт"),
          items: [
            for (final account in _accounts)
              DropdownMenuItem(
                value: _id(account),
                child: Text("${account["bank_name"]} · ${account["balance"]} ${account["currency"]}"),
              ),
          ],
          onChanged: (value) => setState(() => _accountId = value),
        ),
        DropdownButton<String>(
          value: _envelopeId,
          hint: const Text("Конверт"),
          items: [
            for (final envelope in _envelopes)
              DropdownMenuItem(
                value: _id(envelope),
                child: Text(
                  "${envelope["category_name"]}: ${envelope["current_spent"]} / ${envelope["monthly_limit"]}",
                ),
              ),
          ],
          onChanged: (value) => setState(() => _envelopeId = value),
        ),
        FilledButton(onPressed: _savePushTarget, child: const Text("Сохранить для пушей")),
        TextButton(onPressed: _bank.openListenerSettings, child: const Text("Доступ к уведомлениям")),
        if (_status != null) Text(_status!),
        for (final envelope in _envelopes)
          ListTile(
            title: Text("${envelope["category_name"]}"),
            subtitle: Text("${envelope["current_spent"]} из ${envelope["monthly_limit"]}"),
          ),
      ],
    );
  }
}

class _Line {
  const _Line(this.role, this.text);

  final String role;
  final String text;
}

String? _id(Object? row) {
  if (row is Map && row["id"] is String) {
    return row["id"] as String;
  }
  if (row is List && row.isNotEmpty) {
    return _id(row.first);
  }
  return null;
}
