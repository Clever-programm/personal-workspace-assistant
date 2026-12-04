import "dart:convert";

class SpeechChunkEvent {
  const SpeechChunkEvent(this.text);

  final String text;
}

class TextTailEvent {
  const TextTailEvent(this.text);

  final String text;
}

class ToolCallEvent {
  const ToolCallEvent(this.name);

  final String name;
}

class ToolResultEvent {
  const ToolResultEvent(this.name, this.text);

  final String name;
  final String text;
}

class MessageDoneEvent {
  const MessageDoneEvent(this.text);

  final String text;
}

class ErrorChatEvent {
  const ErrorChatEvent(this.detail);

  final String detail;
}

class OtherChatEvent {
  const OtherChatEvent(this.type);

  final String type;
}

/// События `/ws/chat`. Озвучивается только `speech_chunk`.
Object parseChatEvent(Map<String, Object?> json) {
  final type = json["type"];
  final text = json["text"];
  final spoken = text is String ? text : "";
  return switch (type) {
    "speech_chunk" => SpeechChunkEvent(spoken),
    "text_tail" => TextTailEvent(spoken),
    "tool_call" => ToolCallEvent(json["name"] is String ? json["name"] as String : ""),
    "tool_result" => ToolResultEvent(
      json["name"] is String ? json["name"] as String : "",
      spoken,
    ),
    "message_done" => MessageDoneEvent(spoken),
    "error" => ErrorChatEvent(json["detail"] is String ? json["detail"] as String : spoken),
    _ => OtherChatEvent(type is String ? type : ""),
  };
}

bool speaksAloud(Object event) => event is SpeechChunkEvent;

class PendingForm {
  const PendingForm({required this.sessionId, required this.screenshotBase64});

  final String sessionId;
  final String screenshotBase64;
}

/// Скриншот приходит текстом `tool_result` инструмента `fill_registration_form`.
PendingForm? pendingFormFromTool(String name, String text) {
  if (!name.endsWith("fill_registration_form")) {
    return null;
  }
  final start = text.indexOf("{");
  final end = text.lastIndexOf("}");
  if (start < 0 || end <= start) {
    return null;
  }
  final decoded = jsonDecode(text.substring(start, end + 1));
  if (decoded is! Map) {
    return null;
  }
  if (decoded["status"] != "PENDING_CONFIRMATION") {
    return null;
  }
  final sessionId = decoded["session_id"];
  final shot = decoded["screenshot_base64"];
  if (sessionId is! String || shot is! String || sessionId.isEmpty || shot.isEmpty) {
    return null;
  }
  return PendingForm(sessionId: sessionId, screenshotBase64: shot);
}

String confirmPrompt(PendingForm form) {
  return "Подтверждаю отправку формы. Вызови confirm_and_submit, session_id=${form.sessionId}.";
}
