from cli.format import format_event, format_game_mode


def test_game_mode_label() -> None:
    assert format_game_mode("1", available=True) == "GAME_MODE=1"
    assert format_game_mode("0", available=True) == "GAME_MODE=0"
    assert format_game_mode(None, available=True) == "GAME_MODE="
    assert format_game_mode(None, available=False) == "GAME_MODE=недоступен"


def test_tool_call_shows_name_and_arguments() -> None:
    line = format_event(
        {"type": "tool_call", "name": "list_issues", "arguments": {"state": "opened"}}
    )
    assert line == 'MCP list_issues {"state": "opened"}'


def test_speech_chunk_is_the_sentence() -> None:
    assert format_event({"type": "speech_chunk", "text": "Готово."}) == "Готово."
    assert format_event({"type": "message_done", "text": "Готово."}) is None
