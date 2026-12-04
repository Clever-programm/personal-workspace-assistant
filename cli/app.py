"""TUI: промпт в /ws/chat, вызовы MCP по мере прихода и GAME_MODE из Redis."""

from __future__ import annotations

import asyncio
import json
from typing import Literal

import httpx
from core.game_mode import GAME_MODE_KEY
from core.protocol import PromptMessage
from redis.asyncio import Redis
from textual.app import App, ComposeResult
from textual.widgets import Input, RichLog, Static
from websockets.asyncio.client import ClientConnection, connect

from cli.config import CliConfig
from cli.format import format_event, format_game_mode


class DebugApp(App[None]):
    CSS = """
    Screen { layout: vertical; }
    #status { height: 1; padding: 0 1; }
    #log { height: 1fr; }
    #entry { height: 3; }
    """

    def __init__(self, config: CliConfig) -> None:
        super().__init__()
        self.config = config
        self.phase: Literal["password", "totp", "chat"] = "password"
        self._mfa = ""
        self._token = ""
        self._ws: ClientConnection | None = None

    def compose(self) -> ComposeResult:
        yield Static(format_game_mode(None, available=True), id="status")
        yield RichLog(id="log", highlight=False, markup=False, wrap=True)
        yield Input(placeholder="Пароль", password=True, id="entry")

    def on_mount(self) -> None:
        self._journal().write("Пароль, затем код TOTP. GAME_MODE читается из Redis.")
        self.run_worker(self._poll_game_mode(), group="redis", exclusive=True)

    async def on_unmount(self) -> None:
        if self._ws is not None:
            await self._ws.close()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value
        event.input.clear()
        self.run_worker(self._submit(value), group="input")

    async def _submit(self, value: str) -> None:
        if self.phase == "password":
            await self._login(value)
            return
        if self.phase == "totp":
            await self._confirm_totp(value)
            return
        text = value.strip()
        if text == "" or self._ws is None:
            return
        await self._ws.send(PromptMessage(text=text, interface="cli").model_dump_json())

    async def _login(self, password: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    f"{self.config.core_http}/auth/login",
                    json={"password": password},
                )
        except httpx.HTTPError as exc:
            self._journal().write(f"нет связи с ядром: {exc}")
            return
        if response.status_code != 200:
            self._journal().write(_http_error(response))
            return
        body = response.json()
        token = body.get("mfa_token") if isinstance(body, dict) else None
        if not isinstance(token, str):
            self._journal().write("ответ /auth/login без mfa_token")
            return
        self._mfa = token
        self.phase = "totp"
        entry = self.query_one("#entry", Input)
        entry.password = False
        entry.placeholder = "Код TOTP"
        self._journal().write("Введите код TOTP.")

    async def _confirm_totp(self, code: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    f"{self.config.core_http}/auth/totp",
                    json={"code": code},
                    headers={"Authorization": f"Bearer {self._mfa}"},
                )
        except httpx.HTTPError as exc:
            self._journal().write(f"нет связи с ядром: {exc}")
            return
        if response.status_code != 200:
            self._journal().write(_http_error(response))
            return
        body = response.json()
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str):
            self._journal().write("ответ /auth/totp без access_token")
            return
        self._token = token
        try:
            self._ws = await connect(
                self.config.core_ws,
                additional_headers={"Authorization": f"Bearer {token}"},
            )
        except Exception as exc:
            self._journal().write(f"WebSocket не открылся: {exc}")
            return
        self.phase = "chat"
        self.query_one("#entry", Input).placeholder = "Сообщение"
        self._journal().write("Соединение /ws/chat открыто.")
        self.run_worker(self._read_ws(), group="ws", exclusive=True)

    async def _read_ws(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            async for raw in ws:
                text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                line = format_event(json.loads(text))
                if line is not None:
                    self._journal().write(line)
        except Exception as exc:
            self._journal().write(f"соединение закрыто: {exc}")

    async def _poll_game_mode(self) -> None:
        client = Redis.from_url(self.config.redis_url, decode_responses=True)
        try:
            while True:
                try:
                    value = await client.get(GAME_MODE_KEY)
                except Exception:
                    label = format_game_mode(None, available=False)
                else:
                    shown = value if isinstance(value, str) or value is None else None
                    label = format_game_mode(shown, available=True)
                self.query_one("#status", Static).update(label)
                await asyncio.sleep(1)
        finally:
            await client.aclose()

    def _journal(self) -> RichLog:
        return self.query_one("#log", RichLog)


def _http_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        return f"HTTP {response.status_code}"
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return f"HTTP {response.status_code}: {detail}"
    return f"HTTP {response.status_code}"
