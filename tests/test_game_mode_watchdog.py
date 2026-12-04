from __future__ import annotations

import json

import httpx
import pytest
from watchdog.game_mode_watchdog import (
    GAME_MODE_KEY,
    POLL_SECONDS,
    GpuSample,
    ProcessView,
    apply_sample,
    game_detected,
    run_forever,
    unload_model,
)


class MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def set(self, name: str, value: str) -> None:
        self.values[name] = value


def _proc(
    pid: int,
    name: str,
    *,
    exe: str | None = None,
    ppid: int | None = None,
) -> ProcessView:
    return ProcessView(pid=pid, name=name, exe=exe, ppid=ppid)


def _steam() -> ProcessView:
    return _proc(10, "steam.exe", exe=r"C:\Program Files\Steam\steam.exe", ppid=1)


def test_idle_steam_client_is_not_a_game() -> None:
    helper = _proc(12, "steamwebhelper.exe", ppid=10)
    assert game_detected([_steam(), helper], None) is False


def test_steamapps_path_is_a_game_even_when_the_gpu_is_idle() -> None:
    game = _proc(
        11,
        "Hades.exe",
        exe=r"D:/Steam/steamapps/common/Hades/Hades.exe",
        ppid=10,
    )
    gpu = GpuSample(name="NVIDIA GeForce RTX 3090 Ti", utilization=3, process_names=())
    assert game_detected([_steam(), game], gpu) is True


def test_direct_child_of_steam_is_a_game() -> None:
    game = _proc(11, "Hades.exe", exe=None, ppid=10)
    assert game_detected([_steam(), game], None) is True


def test_steam_overlay_is_a_game() -> None:
    overlay = _proc(13, "GameOverlayUI.exe", ppid=10)
    assert game_detected([_steam(), overlay], None) is True


def test_gpu_above_70_by_a_third_party_is_a_game() -> None:
    gpu = GpuSample(
        name="NVIDIA GeForce RTX 3090 Ti",
        utilization=71,
        process_names=("dwm.exe", "Cyberpunk2077.exe"),
    )
    assert game_detected([], gpu) is True


def test_gpu_at_70_is_not_enough() -> None:
    gpu = GpuSample(
        name="NVIDIA GeForce RTX 3090 Ti",
        utilization=70,
        process_names=("Cyberpunk2077.exe",),
    )
    assert game_detected([], gpu) is False


def test_ollama_and_the_desktop_do_not_count_as_a_game() -> None:
    gpu = GpuSample(
        name="NVIDIA GeForce RTX 3090 Ti",
        utilization=96,
        process_names=("ollama.exe", "dwm.exe", "nvdisplay.container.exe"),
    )
    assert game_detected([], gpu) is False


def test_unnamed_gpu_process_counts_as_third_party() -> None:
    gpu = GpuSample(name="RTX 3090 Ti", utilization=80, process_names=("?",))
    assert game_detected([], gpu) is True


def test_game_sets_the_flag_and_unloads_even_if_ollama_fails() -> None:
    store = MemoryStore()

    def boom() -> None:
        assert store.values[GAME_MODE_KEY] == "1"
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        apply_sample(
            store,
            processes=[_proc(11, "Hades.exe", ppid=10), _steam()],
            gpu=None,
            unload=boom,
        )
    assert store.values[GAME_MODE_KEY] == "1"


def test_exit_clears_the_flag_and_does_not_unload() -> None:
    store = MemoryStore()
    calls = 0

    def unload() -> None:
        nonlocal calls
        calls += 1

    detected = apply_sample(store, processes=[_steam()], gpu=None, unload=unload)
    assert detected is False
    assert store.values[GAME_MODE_KEY] == "0"
    assert calls == 0


def test_unload_posts_keep_alive_zero() -> None:
    seen: list[tuple[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"done": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        unload_model("http://127.0.0.1:11434/", "demo", client)
        unload_model("http://127.0.0.1:11434", "", client)
    assert seen == [
        (
            "http://127.0.0.1:11434/api/generate",
            {"model": "demo", "keep_alive": 0, "stream": False},
        )
    ]


def test_loop_waits_five_seconds_and_keeps_the_model_unloaded() -> None:
    store = MemoryStore()
    slept: list[float] = []
    posts: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(json.loads(request.content))
        return httpx.Response(200, json={})

    game = [_steam(), _proc(11, "Hades.exe", ppid=10)]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run_forever(
            store,
            client,
            ollama_base_url="http://127.0.0.1:11434",
            model="demo",
            list_processes_fn=lambda: game,
            read_gpu_fn=lambda: None,
            sleep=slept.append,
            cycles=2,
        )
    assert slept == [POLL_SECONDS]
    assert POLL_SECONDS == 5
    assert store.values[GAME_MODE_KEY] == "1"
    assert posts == [{"model": "demo", "keep_alive": 0, "stream": False}] * 2


def test_loop_survives_a_failed_sample_and_a_failed_unload() -> None:
    store = MemoryStore()

    def explode() -> list[ProcessView]:
        raise OSError("process list")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run_forever(
            store,
            client,
            ollama_base_url="http://ollama:11434",
            model="demo",
            list_processes_fn=explode,
            read_gpu_fn=lambda: None,
            sleep=lambda _seconds: None,
            cycles=1,
        )
        run_forever(
            store,
            client,
            ollama_base_url="http://ollama:11434",
            model="demo",
            list_processes_fn=lambda: [_steam(), _proc(11, "Hades.exe", ppid=10)],
            read_gpu_fn=lambda: None,
            sleep=lambda _seconds: None,
            cycles=1,
        )
    assert store.values[GAME_MODE_KEY] == "1"
