"""Демон Windows 11: игры и загрузка RTX 3090 Ti (SPEC.md §5).

Каждые 5 секунд читает список процессов (psutil) и загрузку GPU (pynvml).
Игра обнаружена, если выполняется хотя бы одно условие:

- процесс Steam-игры: путь содержит ``steamapps\\common``, имя
  ``GameOverlayUI.exe``, либо прямой родитель — ``steam.exe``, а сам процесс
  не служебный клиент Steam;
- загрузка RTX 3090 Ti строго выше 70%, и среди процессов на этом GPU есть
  сторонний: не Ollama/vLLM и не оболочка Windows или служебный процесс NVIDIA.

Открытый клиент Steam без игры флаг не включает. Пока игра есть, в Redis
пишется ``GAME_MODE=1`` и нативный API Ollama получает ``keep_alive: 0``,
чтобы модель сразу ушла из VRAM. Когда игра закрылась — ``GAME_MODE=0``.
Модель обратно демон не поднимает.

Скрипт хоста. Имена ``redis`` и ``ollama`` из compose он не подставляет:
по умолчанию ``127.0.0.1``. Файл ``.env`` не читает.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx
import psutil
import pynvml
from redis import Redis

log = logging.getLogger("game_mode_watchdog")

GAME_MODE_KEY = "GAME_MODE"
POLL_SECONDS = 5
GPU_BUSY_ABOVE = 70
TARGET_GPU_MARK = "3090 ti"
UNKNOWN_GPU_PROCESS = "?"

LLM_PROCESS_NAMES = frozenset(
    {
        "ollama",
        "ollama.exe",
        "ollama_llama_server",
        "ollama_llama_server.exe",
        "vllm",
        "vllm.exe",
    }
)
GPU_HOST_PROCESSES = frozenset(
    {
        "dwm.exe",
        "csrss.exe",
        "explorer.exe",
        "svchost.exe",
        "winlogon.exe",
        "fontdrvhost.exe",
        "sihost.exe",
        "ctfmon.exe",
        "searchhost.exe",
        "startmenuexperiencehost.exe",
        "textinputhost.exe",
        "shellexperiencehost.exe",
        "runtimebroker.exe",
        "nvcontainer.exe",
        "nvdisplay.container.exe",
        "nvidia share.exe",
        "nvidia web helper.exe",
    }
)
STEAM_CLIENT_NAMES = frozenset(
    {
        "steam.exe",
        "steamwebhelper.exe",
        "steamservice.exe",
        "steamerrorreporter.exe",
        "steamerrorreporter64.exe",
        "streaming_client.exe",
    }
)

_DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"
_DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_missing_gpu_logged = False


class GameModeStore(Protocol):
    def set(self, name: str, value: str) -> object: ...


@dataclass(frozen=True)
class ProcessView:
    pid: int
    name: str
    exe: str | None
    ppid: int | None


@dataclass(frozen=True)
class GpuSample:
    name: str
    utilization: int
    process_names: tuple[str, ...]


class RedisFlag:
    def __init__(self, client: Redis) -> None:
        self._client = client

    def set(self, name: str, value: str) -> None:
        self._client.set(name, value)

    def close(self) -> None:
        self._client.close()


def _fold(name: str) -> str:
    return name.casefold()


def is_steam_game(proc: ProcessView, by_pid: Mapping[int, ProcessView]) -> bool:
    name = _fold(proc.name)
    if name == "gameoverlayui.exe":
        return True
    exe = (proc.exe or "").replace("/", "\\").casefold()
    if "\\steamapps\\common\\" in exe:
        return True
    if proc.ppid is None or proc.ppid <= 0:
        return False
    parent = by_pid.get(proc.ppid)
    if parent is None or _fold(parent.name) != "steam.exe":
        return False
    return name not in STEAM_CLIENT_NAMES


def third_party_gpu_process(names: Sequence[str]) -> bool:
    for name in names:
        key = _fold(name)
        if key == "" or key in LLM_PROCESS_NAMES or key in GPU_HOST_PROCESSES:
            continue
        return True
    return False


def game_detected(processes: Sequence[ProcessView], gpu: GpuSample | None) -> bool:
    by_pid = {proc.pid: proc for proc in processes}
    if any(is_steam_game(proc, by_pid) for proc in processes):
        return True
    if gpu is None or gpu.utilization <= GPU_BUSY_ABOVE:
        return False
    return third_party_gpu_process(gpu.process_names)


def apply_sample(
    store: GameModeStore,
    *,
    processes: Sequence[ProcessView],
    gpu: GpuSample | None,
    unload: Callable[[], None],
) -> bool:
    detected = game_detected(processes, gpu)
    if detected:
        store.set(GAME_MODE_KEY, "1")
        unload()
    else:
        store.set(GAME_MODE_KEY, "0")
    return detected


def unload_model(base_url: str, model: str, client: httpx.Client) -> None:
    """``POST /api/generate`` с ``keep_alive`` 0. Пустой тег модели не вызывает API."""

    if model == "":
        return
    response = client.post(
        f"{base_url.rstrip('/')}/api/generate",
        json={"model": model, "keep_alive": 0, "stream": False},
    )
    response.raise_for_status()


def _device_name(handle: object) -> str | None:
    raw: object = pynvml.nvmlDeviceGetName(handle)
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        return raw
    return None


def _utilization(handle: object) -> int | None:
    rates: object = pynvml.nvmlDeviceGetUtilizationRates(handle)
    gpu: object = getattr(rates, "gpu", None)
    if isinstance(gpu, int) and not isinstance(gpu, bool):
        return gpu
    return None


def _gpu_pids(handle: object) -> list[int]:
    pids: list[int] = []
    for getter_name in (
        "nvmlDeviceGetGraphicsRunningProcesses",
        "nvmlDeviceGetComputeRunningProcesses",
    ):
        getter: object = getattr(pynvml, getter_name, None)
        if not callable(getter):
            continue
        try:
            raw: object = getter(handle)
        except Exception:
            log.exception("Список процессов GPU не прочитан (%s)", getter_name)
            continue
        if not isinstance(raw, list):
            continue
        for item in raw:
            pid: object = getattr(item, "pid", None)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid not in pids:
                pids.append(pid)
    return pids


def _pid_name(pid: int) -> str:
    try:
        proc: object = psutil.Process(pid)
        name_of: object = getattr(proc, "name", None)
        if not callable(name_of):
            return UNKNOWN_GPU_PROCESS
        name: object = name_of()
    except Exception:
        return UNKNOWN_GPU_PROCESS
    if isinstance(name, str) and name != "":
        return name
    return UNKNOWN_GPU_PROCESS


def list_processes() -> list[ProcessView]:
    found: list[ProcessView] = []
    raw: object = psutil.process_iter(["pid", "name", "exe", "ppid"])
    if not isinstance(raw, Iterable):
        return found
    for proc in raw:
        try:
            info: object = getattr(proc, "info", None)
        except Exception:
            continue
        if not isinstance(info, dict):
            continue
        pid = info.get("pid")
        name = info.get("name")
        exe = info.get("exe")
        ppid = info.get("ppid")
        if not isinstance(name, str) or name == "":
            continue
        if not isinstance(pid, int) or isinstance(pid, bool):
            continue
        parent = ppid if isinstance(ppid, int) and not isinstance(ppid, bool) else None
        path = exe if isinstance(exe, str) else None
        found.append(ProcessView(pid=pid, name=name, exe=path, ppid=parent))
    return found


def read_gpu() -> GpuSample | None:
    """Снимок RTX 3090 Ti. Нет драйвера или карты — ``None``, список процессов всё равно жив."""

    global _missing_gpu_logged
    try:
        pynvml.nvmlInit()
    except Exception:
        log.exception("NVML не инициализировался, сигнал GPU пропущен")
        return None
    try:
        count_raw: object = pynvml.nvmlDeviceGetCount()
        if not isinstance(count_raw, int) or isinstance(count_raw, bool):
            return None
        for index in range(count_raw):
            handle: object = pynvml.nvmlDeviceGetHandleByIndex(index)
            name = _device_name(handle)
            if name is None or TARGET_GPU_MARK not in name.casefold():
                continue
            utilization = _utilization(handle)
            if utilization is None:
                return None
            names = tuple(_pid_name(pid) for pid in _gpu_pids(handle))
            return GpuSample(name=name, utilization=utilization, process_names=names)
        if not _missing_gpu_logged:
            log.warning("GPU с именем RTX 3090 Ti не найден")
            _missing_gpu_logged = True
        return None
    except Exception:
        log.exception("Не удалось прочитать загрузку RTX 3090 Ti")
        return None
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception:
            log.exception("nvmlShutdown не выполнился")


def _env(name: str, default: str) -> str:
    raw = os.environ.get(name, default).strip()
    return raw or default


def open_redis(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


def run_forever(
    store: GameModeStore,
    http: httpx.Client,
    *,
    ollama_base_url: str,
    model: str,
    list_processes_fn: Callable[[], list[ProcessView]] = list_processes,
    read_gpu_fn: Callable[[], GpuSample | None] = read_gpu,
    sleep: Callable[[float], None] = time.sleep,
    cycles: int | None = None,
) -> None:
    def unload() -> None:
        try:
            unload_model(ollama_base_url, model, http)
        except httpx.HTTPError:
            log.exception("Ollama не выгрузил модель из VRAM")

    completed = 0
    while cycles is None or completed < cycles:
        try:
            processes = list_processes_fn()
            gpu = read_gpu_fn()
        except Exception:
            log.exception("Опрос GPU и процессов не удался")
        else:
            try:
                apply_sample(store, processes=processes, gpu=gpu, unload=unload)
            except Exception:
                log.exception("Не удалось записать GAME_MODE")
        completed += 1
        if cycles is not None and completed >= cycles:
            return
        sleep(POLL_SECONDS)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    redis_url = _env("REDIS_URL", _DEFAULT_REDIS_URL)
    ollama_base_url = _env("OLLAMA_BASE_URL", _DEFAULT_OLLAMA_URL)
    model = os.environ.get("OLLAMA_MODEL", "").strip()
    store = RedisFlag(open_redis(redis_url))
    try:
        with httpx.Client(timeout=10.0) as http:
            run_forever(
                store,
                http,
                ollama_base_url=ollama_base_url,
                model=model,
            )
    finally:
        store.close()


if __name__ == "__main__":
    main()
