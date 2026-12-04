"""На main: alembic, затем только изменённые сервисы compose, затем APK.

``ollama`` и ``postgres`` в ``docker compose up`` не передаются.
``--no-deps`` не поднимает и не пересоздаёт их зависимости.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from select_changes import PROTECTED, diff_range, plan_from_git  # noqa: E402


def run(args: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(args), flush=True)
    completed = subprocess.run(args, cwd=cwd or ROOT, check=False)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def alembic() -> None:
    root = ROOT.as_posix()
    run(
        [
            "docker",
            "compose",
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "-v",
            f"{root}/alembic:/app/alembic:ro",
            "-v",
            f"{root}/alembic.ini:/app/alembic.ini:ro",
            "-v",
            f"{root}/core:/app/core:ro",
            "--entrypoint",
            "alembic",
            "core",
            "upgrade",
            "head",
        ]
    )


def rebuild(services: list[str]) -> None:
    if not services:
        print("Сервисы compose не менялись, пересборка не нужна.")
        return
    for service in services:
        if service in PROTECTED:
            print(f"пропуск {service}")
            continue
        run(["docker", "compose", "up", "-d", "--build", "--no-deps", service])


def apk() -> None:
    run(["flutter", "build", "apk", "--release"], cwd=ROOT / "mobile_app")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-apk", action="store_true")
    parser.add_argument("--apk-only", action="store_true")
    args = parser.parse_args(argv)
    os.environ.setdefault("COMPOSE_PROJECT_NAME", "personal-workspace-assistant")
    base, head = diff_range()
    plan = plan_from_git(base, head)
    compose = plan["compose"]
    skipped = plan["skipped"]
    for name in skipped:
        print(f"не трогаем {name}")
    if not args.apk_only:
        alembic()
        rebuild(compose)
    if args.apk_only or (plan["mobile"] and not args.no_apk):
        if not plan["mobile"] and args.apk_only:
            print("mobile_app не менялся, APK не собирается.")
            return 0
        apk()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
