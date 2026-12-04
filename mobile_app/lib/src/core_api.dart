import "dart:convert";
import "dart:io";

import "core_config.dart";

class CoreApi {
  CoreApi(this.config);

  final CoreConfig config;

  Future<String> login(String password) async {
    final body = await _send("POST", config.login, {"password": password}, token: null);
    final token = body["mfa_token"];
    if (token is! String || token.isEmpty) {
      throw const CoreFailure("В ответе нет mfa_token");
    }
    return token;
  }

  Future<String> totp(String mfaToken, String code) async {
    final body = await _send("POST", config.totp, {"code": code}, token: mfaToken);
    final token = body["access_token"];
    if (token is! String || token.isEmpty) {
      throw const CoreFailure("В ответе нет access_token");
    }
    return token;
  }

  Future<List<Map<String, Object?>>> tasks(String token) async {
    final body = await _send("GET", config.tasks, null, token: token);
    return _list(body);
  }

  Future<List<Map<String, Object?>>> envelopes(String token) async {
    final body = await _send("GET", config.envelopes, null, token: token);
    return _list(body);
  }

  Future<List<Map<String, Object?>>> accounts(String token) async {
    final body = await _send("GET", config.accounts, null, token: token);
    return _list(body);
  }

  Future<Map<String, Object?>> _send(
    String method,
    Uri uri,
    Map<String, Object?>? json, {
    required String? token,
  }) async {
    final client = HttpClient();
    try {
      final request = await client.openUrl(method, uri);
      request.headers.contentType = ContentType.json;
      if (token != null) {
        request.headers.set(HttpHeaders.authorizationHeader, "Bearer $token");
      }
      if (json != null) {
        request.add(utf8.encode(jsonEncode(json)));
      }
      final response = await request.close();
      final raw = await utf8.decodeStream(response);
      if (response.statusCode < 200 || response.statusCode >= 300) {
        throw CoreFailure("HTTP ${response.statusCode}: $raw");
      }
      if (raw.isEmpty) {
        return <String, Object?>{};
      }
      final decoded = jsonDecode(raw);
      if (decoded is Map) {
        return Map<String, Object?>.from(decoded);
      }
      if (decoded is List) {
        return <String, Object?>{"items": decoded};
      }
      throw const CoreFailure("Ответ ядра не объект и не список");
    } on SocketException catch (error) {
      throw CoreFailure(error.message);
    } finally {
      client.close();
    }
  }

  List<Map<String, Object?>> _list(Map<String, Object?> body) {
    final items = body["items"];
    if (items is! List) {
      return const [];
    }
    return [
      for (final item in items)
        if (item is Map) item.cast<String, Object?>(),
    ];
  }
}

class CoreFailure implements Exception {
  const CoreFailure(this.message);

  final String message;

  @override
  String toString() => message;
}
