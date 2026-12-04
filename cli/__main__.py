"""Запуск TUI: `python -m cli` из корня репозитория."""

from cli.app import DebugApp
from cli.config import load_cli_config


def main() -> None:
    DebugApp(load_cli_config()).run()


if __name__ == "__main__":
    main()
