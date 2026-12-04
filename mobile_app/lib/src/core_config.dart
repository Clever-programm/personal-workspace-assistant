/// Адреса существующего ядра. Новых маршрутов здесь нет.
class CoreConfig {
  const CoreConfig(this.base);

  final Uri base;

  Uri get login => _path("/auth/login");

  Uri get totp => _path("/auth/totp");

  Uri get tasks => _path("/api/dashboard/tasks");

  Uri get envelopes => _path("/api/dashboard/finance/envelopes");

  Uri get accounts => _path("/api/dashboard/finance/accounts");

  /// Caddy сейчас проксирует только core. Вебхук живёт на mcp-finance.
  Uri get bankPush => _path("/internal/bank-push");

  Uri get chatSocket => _path("/ws/chat", scheme: base.scheme == "https" ? "wss" : "ws");

  Uri _path(String path, {String? scheme}) {
    return Uri(
      scheme: scheme ?? base.scheme,
      host: base.host,
      port: base.hasPort ? base.port : null,
      path: path,
    );
  }

  static CoreConfig? parse(String raw) {
    final text = raw.trim();
    if (text.isEmpty) {
      return null;
    }
    final uri = Uri.tryParse(text);
    if (uri == null || uri.scheme != "https" || uri.host.isEmpty) {
      return null;
    }
    return CoreConfig(
      Uri(
        scheme: uri.scheme,
        host: uri.host,
        port: uri.hasPort ? uri.port : null,
      ),
    );
  }
}
