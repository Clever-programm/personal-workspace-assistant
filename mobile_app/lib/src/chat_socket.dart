import "dart:convert";
import "dart:io";

import "chat_events.dart";
import "core_config.dart";

class ChatSocket {
  ChatSocket(this.config, this.token, this.onEvent);

  final CoreConfig config;
  final String token;
  final void Function(Object event) onEvent;
  WebSocket? _socket;

  Future<void> connect() async {
    final socket = await WebSocket.connect(
      config.chatSocket.toString(),
      headers: {HttpHeaders.authorizationHeader: "Bearer $token"},
    );
    _socket = socket;
    socket.listen((raw) {
      if (raw is! String) {
        return;
      }
      final decoded = jsonDecode(raw);
      if (decoded is Map) {
        onEvent(parseChatEvent(Map<String, Object?>.from(decoded)));
      }
    });
  }

  void sendPrompt(String text) {
    final spoken = text.trim();
    if (spoken.isEmpty) {
      return;
    }
    _socket?.add(
      jsonEncode({
        "type": "prompt",
        "text": spoken,
        "interface": "mobile_ws",
      }),
    );
  }

  Future<void> close() async {
    await _socket?.close();
  }
}
