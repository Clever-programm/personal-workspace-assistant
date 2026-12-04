from core.agent.redact import REDACTED, redact_for_log
from core.db.models import JSONValue


def test_sensitive_object_is_masked() -> None:
    payload: dict[str, JSONValue] = {
        "is_sensitive": True,
        "full_name": "Иван",
        "nested": {"a": 1},
    }
    masked = redact_for_log(payload)
    assert masked == {
        "is_sensitive": True,
        "full_name": REDACTED,
        "nested": REDACTED,
    }


def test_encrypted_payload_is_masked_even_without_the_flag() -> None:
    payload: dict[str, JSONValue] = {"encrypted_payload": "secret", "doc_type": "passport"}
    masked = redact_for_log(payload)
    assert masked == {"encrypted_payload": REDACTED, "doc_type": "passport"}


def test_plain_arguments_stay() -> None:
    original: dict[str, JSONValue] = {"state": "opened", "count": 2}
    assert redact_for_log(original) == original
