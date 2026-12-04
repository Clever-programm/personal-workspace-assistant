from core.agent.llm import TokenEvent, ToolCall, ToolReady
from core.agent.redact import REDACTED
from core.auth import issue_token
from core.db.models import AgentLog
from core.protocol import PromptMessage
from fastapi.testclient import TestClient

from tests.fakes import MemoryRedis, ScriptedLlm
from tests.support import make_app, make_settings


def _events(client: TestClient, token: str, prompt: str) -> list[dict[str, object]]:
    collected: list[dict[str, object]] = []
    headers = {"Authorization": f"Bearer {token}"}
    with client.websocket_connect("/ws/chat", headers=headers) as socket:
        socket.send_text(PromptMessage(text=prompt, interface="cli").model_dump_json())
        while True:
            event = socket.receive_json()
            assert isinstance(event, dict)
            collected.append(event)
            if event.get("type") in {"message_done", "error"}:
                return collected


def test_speech_chunks_are_complete_sentences_only() -> None:
    settings = make_settings()
    llm = ScriptedLlm([[TokenEvent("Hello. "), TokenEvent("Wor")]])
    app = make_app(settings, llm=llm, redis=MemoryRedis())
    token = issue_token(settings.jwt_secret, "access", 60)
    with TestClient(app) as client:
        events = _events(client, token, "say hello")
    kinds = [event["type"] for event in events]
    speeches = [event["text"] for event in events if event["type"] == "speech_chunk"]
    tails = [event["text"] for event in events if event["type"] == "text_tail"]
    done = [event["text"] for event in events if event["type"] == "message_done"]
    assert speeches == ["Hello."]
    assert tails == ["Wor"]
    assert done == ["Hello. Wor"]
    assert "Wor" not in speeches
    assert kinds.index("speech_chunk") < kinds.index("message_done")


def test_tool_call_event_includes_arguments_and_logs_are_redacted() -> None:
    settings = make_settings()
    llm = ScriptedLlm(
        [
            [
                ToolReady(
                    ToolCall(
                        id="c1",
                        name="read_profile",
                        arguments={"is_sensitive": True, "full_name": "Иван"},
                    )
                )
            ],
            [TokenEvent("Готово.")],
        ]
    )
    app = make_app(settings, llm=llm, redis=MemoryRedis({"GAME_MODE": "0"}))
    token = issue_token(settings.jwt_secret, "access", 60)
    with TestClient(app) as client:
        events = _events(client, token, "кто я")
    tool_events = [event for event in events if event["type"] == "tool_call"]
    assert tool_events == [
        {
            "type": "tool_call",
            "name": "read_profile",
            "arguments": {"is_sensitive": True, "full_name": "Иван"},
        }
    ]
    session = app.state.memory_session
    logs = [row for row in session.added if isinstance(row, AgentLog)]
    assert len(logs) == 1
    assert logs[0].interface == "cli"
    assert logs[0].mcp_tool_called == "read_profile"
    assert isinstance(logs[0].tool_args, dict)
    assert logs[0].tool_args["full_name"] == REDACTED
    assert logs[0].tool_args["is_sensitive"] is True
    assert "Иван" not in str(logs[0].tool_args)


def test_game_mode_speaks_without_calling_the_model() -> None:
    settings = make_settings(ollama_model="")
    llm = ScriptedLlm([])
    app = make_app(
        settings,
        llm=llm,
        redis=MemoryRedis({"GAME_MODE": "1"}),
        model_ready=False,
    )
    token = issue_token(settings.jwt_secret, "access", 60)
    with TestClient(app) as client:
        events = _events(client, token, "привет")
    speeches = [event["text"] for event in events if event["type"] == "speech_chunk"]
    assert speeches == ["Режим игры включён, локальная модель не загружается."]
    assert llm.calls == 0


def test_missing_model_is_an_error_when_game_mode_is_off() -> None:
    settings = make_settings(ollama_model="")
    llm = ScriptedLlm([])
    app = make_app(settings, llm=llm, redis=MemoryRedis(), model_ready=False)
    token = issue_token(settings.jwt_secret, "access", 60)
    with TestClient(app) as client:
        events = _events(client, token, "привет")
    assert events == [{"type": "error", "detail": "OLLAMA_MODEL не задан"}]
    assert llm.calls == 0
