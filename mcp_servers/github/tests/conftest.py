"""Подключает ``server.py`` github до импорта тестов этого каталога.

Рядом лежат _template, gitlab и university с теми же именами модулей. Путь и кэш
``sys.modules`` переключаются в момент импорта тестового файла, а не при
загрузке conftest: иначе последний каталог затирает остальные.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _prefer_this_server() -> None:
    root = str(_ROOT)
    for name in ("server", "schemas"):
        module = sys.modules.get(name)
        file = getattr(module, "__file__", None) if module is not None else None
        if file is not None and Path(file).resolve().parent != _ROOT:
            del sys.modules[name]
    kept: list[str] = []
    for entry in sys.path:
        candidate = Path(entry)
        if not candidate.is_absolute():
            kept.append(entry)
            continue
        resolved = candidate.resolve()
        foreign = (
            resolved != _ROOT
            and (resolved / "server.py").is_file()
            and (resolved / "schemas.py").is_file()
        )
        if not foreign:
            kept.append(entry)
    sys.path[:] = kept
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)


class _ServerModule(pytest.Module):
    def _getobj(self) -> object:
        _prefer_this_server()
        loaded: object = super()._getobj()  # type: ignore[no-untyped-call]
        return loaded


@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makemodule(
    module_path: Path,
    parent: pytest.Collector,
) -> pytest.Module | None:
    return _ServerModule.from_parent(parent, path=module_path)
