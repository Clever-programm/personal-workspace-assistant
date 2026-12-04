from core.agent.speech import SentenceBuffer


def test_splits_on_sentence_boundaries() -> None:
    buffer = SentenceBuffer()
    assert buffer.push("Hello. World!") == ["Hello.", "World!"]
    assert buffer.pending_text() == ""
    assert buffer.text == "Hello. World!"


def test_keeps_a_partial_sentence() -> None:
    buffer = SentenceBuffer()
    assert buffer.push("Hel") == []
    assert buffer.push("lo. Wor") == ["Hello."]
    assert buffer.push("ld!") == ["World!"]
    assert buffer.pending_text() == ""


def test_tail_without_terminator_is_not_a_sentence() -> None:
    buffer = SentenceBuffer()
    assert buffer.push("Hello. Wor") == ["Hello."]
    assert buffer.pending_text() == "Wor"
    assert buffer.text == "Hello. Wor"


def test_groups_repeated_terminators() -> None:
    buffer = SentenceBuffer()
    assert buffer.push("Wow!!! Next?") == ["Wow!!!", "Next?"]


def test_ellipsis_without_words_is_not_spoken() -> None:
    buffer = SentenceBuffer()
    assert buffer.push("...") == []
    assert buffer.pending_text() == ""


def test_period_inside_a_number_is_still_a_boundary() -> None:
    buffer = SentenceBuffer()
    assert buffer.push("3.14 is pi.") == ["3.", "14 is pi."]
