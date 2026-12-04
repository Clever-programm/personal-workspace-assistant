"""Какие сервисы затронул диапазон коммитов.

Проверки: только ``core`` (вместе с ``tests/``) и каталоги ``mcp_servers/*``.
Выкладка: только сервисы compose, чей код или свой блок в ``docker-compose.yml``
изменился. ``ollama`` и ``postgres`` не попадают в список никогда.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parents[2]
ZERO = "0000000000000000000000000000000000000000"
PROTECTED = frozenset({"ollama", "postgres"})
CORE_IMAGE_FILES = frozenset({"pyproject.toml", "README.md", "LICENSE", "alembic.ini"})
CORE_IMAGE_PREFIXES = ("core/", "cli/", "alembic/")


class Plan(TypedDict):
    checks: list[str]
    compose: list[str]
    mobile: bool
    skipped: list[str]


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def sha_exists(rev: str) -> bool:
    if not rev or rev.startswith(ZERO[:8]) or set(rev) == {"0"}:
        return False
    return git("cat-file", "-e", f"{rev}^{{commit}}").returncode == 0


def changed_files(base: str, head: str) -> list[str]:
    if sha_exists(base):
        result = git("diff", "--name-only", "--diff-filter=ACDMRTUXB", base, head)
        if result.returncode != 0:
            raise SystemExit(result.stderr.strip() or "git diff не выполнился")
        return [line for line in result.stdout.splitlines() if line]
    main = os.environ.get("GITHUB_BASE_REF") or os.environ.get("CI_DEFAULT_BRANCH") or "main"
    for candidate in (f"origin/{main}", main):
        if sha_exists(candidate):
            merge = git("merge-base", candidate, head)
            if merge.returncode == 0 and merge.stdout.strip():
                return changed_files(merge.stdout.strip(), head)
    result = git("diff-tree", "--no-commit-id", "--name-only", "-r", head)
    if result.returncode != 0:
        raise SystemExit(result.stderr.strip() or "git diff-tree не выполнился")
    return [line for line in result.stdout.splitlines() if line]


def show_file(rev: str, path: str) -> str:
    if not sha_exists(rev):
        return ""
    result = git("show", f"{rev}:{path}")
    if result.returncode != 0:
        return ""
    return result.stdout


def service_blocks(text: str) -> dict[str, str]:
    services: dict[str, str] = {}
    name: str | None = None
    buf: list[str] = []
    in_services = False

    def flush() -> None:
        if name is not None:
            services[name] = "\n".join(buf)

    for line in text.splitlines():
        if line.startswith("services:"):
            in_services = True
            name = None
            buf = []
            continue
        if in_services and line and not line.startswith(" "):
            flush()
            in_services = False
            name = None
            buf = []
            continue
        if (
            in_services
            and line.startswith("  ")
            and not line.startswith("   ")
            and line.rstrip().endswith(":")
        ):
            flush()
            name = line.strip()[:-1]
            buf = [line]
            continue
        if in_services and name is not None:
            buf.append(line)
    flush()
    return services


def compose_name(dirname: str, known: set[str]) -> str | None:
    if dirname == "core":
        return "core" if "core" in known else None
    candidate = "mcp-" + dirname.replace("_", "-")
    if candidate in known:
        return candidate
    return None


def classify(files: list[str], old_compose: str, new_compose: str) -> Plan:
    known = set(service_blocks(new_compose))
    checks: list[str] = []
    compose: list[str] = []
    mobile = False

    def add_check(name: str) -> None:
        if name not in checks:
            checks.append(name)

    def add_compose(name: str) -> None:
        if name in PROTECTED or name not in known:
            return
        if name not in compose:
            compose.append(name)

    for path in files:
        if path == "mobile_app" or path.startswith("mobile_app/"):
            mobile = True
        if path == "Caddyfile":
            add_compose("caddy")
        if path in CORE_IMAGE_FILES or path.startswith(CORE_IMAGE_PREFIXES):
            add_compose("core")
        core_file = path == "core" or path.startswith("core/")
        tests_file = path == "tests" or path.startswith("tests/")
        if core_file or tests_file:
            add_check("core")
        if path == "mcp_servers" or path.startswith("mcp_servers/"):
            parts = path.split("/")
            if len(parts) < 2 or not parts[1] or parts[1].startswith("."):
                continue
            dirname = parts[1]
            server = ROOT / "mcp_servers" / dirname
            if not server.is_dir():
                continue
            add_check(dirname)
            mapped = compose_name(dirname, known)
            if mapped is not None:
                add_compose(mapped)

    old_blocks = service_blocks(old_compose)
    new_blocks = service_blocks(new_compose)
    skipped: list[str] = []
    for name in sorted(set(old_blocks) | set(new_blocks)):
        if old_blocks.get(name) == new_blocks.get(name):
            continue
        if name in PROTECTED:
            skipped.append(name)
            continue
        add_compose(name)
    return {"checks": checks, "compose": compose, "mobile": mobile, "skipped": skipped}


def diff_range() -> tuple[str, str]:
    if os.environ.get("DIFF_BASE") or os.environ.get("DIFF_HEAD"):
        return os.environ.get("DIFF_BASE", ""), os.environ.get("DIFF_HEAD") or "HEAD"
    if os.environ.get("CI_MERGE_REQUEST_DIFF_BASE_SHA"):
        return (
            os.environ["CI_MERGE_REQUEST_DIFF_BASE_SHA"],
            os.environ.get("CI_COMMIT_SHA", "HEAD"),
        )
    if os.environ.get("CI_COMMIT_BEFORE_SHA"):
        return os.environ["CI_COMMIT_BEFORE_SHA"], os.environ.get("CI_COMMIT_SHA", "HEAD")
    return "", "HEAD"


def plan_from_git(base: str, head: str) -> Plan:
    files = changed_files(base, head)
    return classify(
        files,
        show_file(base, "docker-compose.yml"),
        show_file(head, "docker-compose.yml"),
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    env_base, env_head = diff_range()
    base = args.base or env_base
    head = args.head or env_head
    json.dump(plan_from_git(base, head), sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


def _self_test() -> int:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    known = set(service_blocks(compose))
    expected = {
        "caddy",
        "core",
        "mcp-browser-agent",
        "mcp-finance",
        "mcp-github",
        "mcp-gitlab",
        "mcp-marketplaces",
        "mcp-university",
        "mcp-vault",
        "ollama",
        "postgres",
        "qdrant",
        "redis",
    }
    if known != expected:
        raise SystemExit(f"сервисы compose: {sorted(known)}")
    finance = classify(["mcp_servers/finance/server.py"], compose, compose)
    if finance["checks"] != ["finance"] or finance["compose"] != ["mcp-finance"]:
        raise SystemExit(f"finance: {finance}")
    core = classify(["core/api/ws.py"], compose, compose)
    if core["checks"] != ["core"] or core["compose"] != ["core"]:
        raise SystemExit(f"core: {core}")
    tests = classify(["tests/test_api.py"], compose, compose)
    if tests["checks"] != ["core"] or tests["compose"] != []:
        raise SystemExit(f"tests: {tests}")
    project = classify(["pyproject.toml"], compose, compose)
    if project["checks"] != [] or project["compose"] != ["core"]:
        raise SystemExit(f"pyproject: {project}")
    template = classify(["mcp_servers/_template/server.py"], compose, compose)
    if template["checks"] != ["_template"] or template["compose"] != []:
        raise SystemExit(f"template: {template}")
    phone = classify(["mobile_app/lib/main.dart"], compose, compose)
    if phone["mobile"] is not True or phone["compose"] != [] or phone["checks"] != []:
        raise SystemExit(f"mobile: {phone}")
    changed = compose.replace("image: redis:alpine", "image: redis:7-alpine", 1)
    changed = changed.replace("image: postgres:16-alpine", "image: postgres:16", 1)
    blocks = classify([], compose, changed)
    if blocks["compose"] != ["redis"] or blocks["skipped"] != ["postgres"]:
        raise SystemExit(f"blocks: {blocks}")
    browser = classify(["mcp_servers/browser_agent/server.py"], compose, compose)
    if browser["compose"] != ["mcp-browser-agent"]:
        raise SystemExit(f"browser: {browser}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
