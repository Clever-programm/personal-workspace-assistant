"""Буфер токенов: наружу уходит только текст до границы предложения."""

from __future__ import annotations

_TERMINATORS = ".!?"


def _sentence_end(text: str) -> int | None:
    for index, char in enumerate(text):
        if char not in _TERMINATORS:
            continue
        end = index + 1
        while end < len(text) and text[end] in _TERMINATORS:
            end += 1
        return end
    return None


class SentenceBuffer:
    """Копит токены и отдаёт предложения, заканчивающиеся на «.», «!» или «?»."""

    def __init__(self) -> None:
        self._raw = ""
        self._pending = ""

    def push(self, token: str) -> list[str]:
        self._raw += token
        self._pending += token
        ready: list[str] = []
        while True:
            end = _sentence_end(self._pending)
            if end is None:
                break
            sentence = self._pending[:end].strip()
            self._pending = self._pending[end:]
            if sentence and any(char.isalnum() for char in sentence):
                ready.append(sentence)
        return ready

    def pending_text(self) -> str:
        """Хвост без завершающего знака. Это не speech_chunk."""

        return self._pending.strip()

    @property
    def text(self) -> str:
        return self._raw
