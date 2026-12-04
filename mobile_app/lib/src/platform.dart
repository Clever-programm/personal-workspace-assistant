import "dart:async";

import "package:flutter/services.dart";

class SpeechBridge {
  SpeechBridge({MethodChannel? methods, EventChannel? events})
    : methods = methods ?? const MethodChannel("personal_os/speech"),
      events = events ?? const EventChannel("personal_os/speech_events");

  final MethodChannel methods;
  final EventChannel events;

  Stream<Map<String, Object?>> mic() {
    return events.receiveBroadcastStream().map((event) {
      if (event is Map) {
        return event.cast<String, Object?>();
      }
      return <String, Object?>{};
    });
  }

  Future<String> init() async {
    final provider = await methods.invokeMethod<String>("init");
    return provider ?? "";
  }

  Future<bool> requestMic() async {
    final granted = await methods.invokeMethod<bool>("requestMic");
    return granted ?? false;
  }

  Future<void> startPtt() => methods.invokeMethod<void>("startPtt");

  Future<void> stopPtt() => methods.invokeMethod<void>("stopPtt");

  Future<void> speak(String text) => methods.invokeMethod<void>("speak", {"text": text});
}

class BankBridge {
  BankBridge({MethodChannel? methods}) : methods = methods ?? const MethodChannel("personal_os/bank");

  final MethodChannel methods;

  Future<void> setTargets({
    required String accountId,
    required String envelopeId,
    required String pushUrl,
  }) {
    return methods.invokeMethod<void>("setTargets", {
      "accountId": accountId,
      "envelopeId": envelopeId,
      "pushUrl": pushUrl,
    });
  }

  Future<int> pendingCount() async {
    final count = await methods.invokeMethod<int>("pendingCount");
    return count ?? 0;
  }

  Future<void> openListenerSettings() => methods.invokeMethod<void>("openListenerSettings");
}
