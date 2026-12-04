import sys


def test_importing_core_does_not_load_playwright() -> None:
    import core.main

    assert core.main.app.title == "Personal OS Core"
    assert "playwright" not in sys.modules
