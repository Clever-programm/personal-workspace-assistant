import "dart:async";

import "package:flutter_test/flutter_test.dart";
import "package:personal_os/src/app.dart";
import "package:personal_os/src/chat_events.dart";
import "package:personal_os/src/core_config.dart";
import "package:personal_os/src/speech_queue.dart";
import "package:personal_os/src/tasks.dart";

void main() {
  testWidgets("login asks for the core https address", (tester) async {
    await tester.pumpWidget(const PersonalOsApp());
    expect(find.text("Personal OS"), findsOneWidget);
    expect(find.text("Дальше"), findsOneWidget);
  });

  test("https base becomes the existing core paths", () {
    final config = CoreConfig.parse("https://os.example/");
    expect(config, isNotNull);
    expect(config!.chatSocket.toString(), "wss://os.example/ws/chat");
    expect(config.tasks.path, "/api/dashboard/tasks");
    expect(config.envelopes.path, "/api/dashboard/finance/envelopes");
    expect(config.bankPush.path, "/internal/bank-push");
    expect(CoreConfig.parse("http://os.example"), isNull);
  });

  test("only speech_chunk is spoken", () {
    final chunk = parseChatEvent({"type": "speech_chunk", "text": "Раз."});
    final tail = parseChatEvent({"type": "text_tail", "text": "хвост"});
    expect(speaksAloud(chunk), isTrue);
    expect(speaksAloud(tail), isFalse);
    expect(chunk, isA<SpeechChunkEvent>());
  });

  test("fill tool text opens the confirm form", () {
    const payload =
        '{"status":"PENDING_CONFIRMATION","session_id":"abc","screenshot_base64":"aGVsbG8="}';
    final form = pendingFormFromTool("mcp-browser-agent/fill_registration_form", payload);
    expect(form?.sessionId, "abc");
    expect(confirmPrompt(form!), contains("confirm_and_submit"));
    expect(confirmPrompt(form), contains("session_id=abc"));
    expect(pendingFormFromTool("other", payload), isNull);
  });

  test("tasks keep university and gitlab", () {
    expect(isStudyOrGitlab({"source": "university"}), isTrue);
    expect(isStudyOrGitlab({"source": "gitlab"}), isTrue);
    expect(isStudyOrGitlab({"source": "github"}), isFalse);
  });

  test("speech chunks play in order without overlap", () async {
    final spoken = <String>[];
    var active = 0;
    final gate = Completer<void>();
    final queue = SpeechQueue((text) async {
      active += 1;
      expect(active, 1);
      spoken.add(text);
      await gate.future;
      active -= 1;
    });
    final first = queue.enqueue("Раз.");
    final second = queue.enqueue("Два.");
    await Future<void>.delayed(Duration.zero);
    expect(spoken, ["Раз."]);
    gate.complete();
    await Future.wait([first, second]);
    expect(spoken, ["Раз.", "Два."]);
  });
}
