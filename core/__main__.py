"""Запуск Core: `python -m core`."""

import uvicorn


def main() -> None:
    uvicorn.run("core.main:app", host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
