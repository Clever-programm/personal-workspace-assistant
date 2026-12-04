"""ruff, mypy и pytest только для сервисов из плана select_changes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from select_changes import diff_range, plan_from_git  # noqa: E402


def python() -> list[str]:
    for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.is_file():
            return [str(candidate)]
    return [sys.executable]


def run(args: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(args), flush=True)
    completed = subprocess.run(args, cwd=cwd or ROOT, check=False)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def check_core(py: list[str]) -> None:
    run([*py, "-m", "ruff", "check", "core", "tests"])
    run([*py, "-m", "mypy", "--strict", "core"])
    run([*py, "-m", "pytest", "tests"])


def check_server(py: list[str], name: str) -> None:
    directory = ROOT / "mcp_servers" / name
    relative = f"mcp_servers/{name}"
    run([*py, "-m", "ruff", "check", relative])
    config = directory / "mypy.ini"
    if config.is_file():
        run([*py, "-m", "mypy", "--config-file", f"{relative}/mypy.ini", relative])
    else:
        run([*py, "-m", "mypy", "--strict", "."], cwd=directory)
    run([*py, "-m", "pytest", f"{relative}/tests"])


def main() -> int:
    base, head = diff_range()
    plan = plan_from_git(base, head)
    checks = plan["checks"]
    if not isinstance(checks, list) or not checks:
        print("Изменённых сервисов core и mcp_servers нет, проверки пропущены.")
        return 0
    py = python()
    for name in checks:
        if not isinstance(name, str):
            continue
        print(f"== {name}", flush=True)
        if name == "core":
            check_core(py)
        else:
            check_server(py, name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
