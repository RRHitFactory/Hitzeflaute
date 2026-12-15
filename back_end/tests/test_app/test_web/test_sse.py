import asyncio
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.routes import get_web_router, player_cookie_name
from src.engine.engine import Engine
from src.models.message import GameUpdate
from tests.test_app.test_web.test_pages import SilentFrontEnd

TIMEOUT_SECONDS = 5.0
UNKNOWN_GAME_ID = 999


@dataclass
class OpenStream:
    """One request driven through the app as uvicorn drives it, until the test disconnects."""

    sent: asyncio.Queue[Message]
    disconnected: asyncio.Event
    task: asyncio.Task[None]

    async def read_frames(self, count: int) -> tuple[Message, list[str]]:
        start = await asyncio.wait_for(self.sent.get(), timeout=TIMEOUT_SECONDS)
        frames: list[str] = []
        while len(frames) < count:
            message = await asyncio.wait_for(self.sent.get(), timeout=TIMEOUT_SECONDS)
            if message["body"]:
                frames.append(message["body"].decode())
        return start, frames

    async def disconnect(self) -> None:
        self.disconnected.set()
        await asyncio.wait_for(self.task, timeout=TIMEOUT_SECONDS)


def open_stream(app: FastAPI, path: str, cookie: str | None) -> OpenStream:
    sent: asyncio.Queue[Message] = asyncio.Queue()
    disconnected = asyncio.Event()
    request_sent = False

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.put_nowait(message)

    headers = [] if cookie is None else [(b"cookie", cookie.encode())]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": headers,
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
    }
    task = asyncio.create_task(app(scope, receive, send))
    return OpenStream(sent=sent, disconnected=disconnected, task=task)


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(TIMEOUT_SECONDS):
        while not condition():
            await asyncio.sleep(0.01)


class TestSseRoutes(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cache_dir = tempfile.TemporaryDirectory()
        self.game_repo = FileGameStateRepo(cache_dir=Path(self.cache_dir.name))
        game_manager = GameManager(game_repo=self.game_repo, game_engine=Engine(), front_end=SilentFrontEnd())
        self.lobby_manager = LobbyManager(game_manager=game_manager)
        self.broadcaster = Broadcaster()
        self.app = FastAPI()
        self.app.include_router(get_web_router(game_manager=game_manager, lobby_manager=self.lobby_manager, game_repo=self.game_repo, broadcaster=self.broadcaster))
        self.game_id = GameManager.new_game(game_repo=self.game_repo, player_names=["Alice", "Bob"], turn_type="online")
        self.game_state = self.game_repo.read(self.game_id)
        self.bob = self.game_state.players.human_player_ids[1]

    def tearDown(self) -> None:
        self.cache_dir.cleanup()

    async def test_game_stream_sends_changed_then_a_multi_line_announcement_and_disconnect_clears_the_registry(self) -> None:
        stream = open_stream(app=self.app, path=f"/sse/game/{self.game_id}", cookie=f"{player_cookie_name(self.game_id)}={self.bob}")
        await wait_until(lambda: (self.game_id, self.bob) in self.broadcaster._game_streams)

        game_over = GameUpdate(game_id=self.game_id, game_state=self.game_state, game_over=True, winners=[self.bob])
        await self.broadcaster.broadcast_to_players(game_id=self.game_id, message=game_over)
        start, frames = await stream.read_frames(count=2)
        await stream.disconnect()

        self.assertEqual(start["status"], 200)
        self.assertIn((b"content-type", b"text/event-stream; charset=utf-8"), start["headers"])
        self.assertEqual(frames[0], "event: changed\ndata: \n\n")
        announce_lines = frames[1].removesuffix("\n\n").split("\n")
        self.assertEqual(announce_lines[0], "event: announce")
        self.assertGreater(len(announce_lines), 2)
        self.assertTrue(all(line.startswith("data: ") for line in announce_lines[1:]))
        self.assertIn("You are the winner!", frames[1])
        self.assertEqual(self.broadcaster._game_streams, {})

    async def test_game_stream_with_a_cookie_naming_no_player_of_the_game_is_a_spectator(self) -> None:
        for cookie_value in ["abc", "²", str(UNKNOWN_GAME_ID)]:
            with self.subTest(cookie_value=cookie_value):
                stream = open_stream(app=self.app, path=f"/sse/game/{self.game_id}", cookie=f"{player_cookie_name(self.game_id)}={cookie_value}")
                await wait_until(lambda: (self.game_id, None) in self.broadcaster._game_streams)
                await stream.disconnect()
                self.assertEqual(self.broadcaster._game_streams, {})

    async def test_lobby_stream_sends_started_and_disconnect_clears_the_registry(self) -> None:
        lobby_id = self.lobby_manager.create_lobby()
        stream = open_stream(app=self.app, path=f"/sse/lobby/{lobby_id}", cookie=None)
        await wait_until(lambda: lobby_id in self.broadcaster._lobby_streams)

        self.broadcaster.broadcast_lobby(game_id=lobby_id, event="started")
        _, frames = await stream.read_frames(count=1)
        await stream.disconnect()

        self.assertEqual(frames, ["event: started\ndata: \n\n"])
        self.assertEqual(self.broadcaster._lobby_streams, {})

    def test_unknown_game_ids_give_404(self) -> None:
        client = TestClient(self.app)
        for path in [f"/sse/game/{UNKNOWN_GAME_ID}", f"/sse/lobby/{UNKNOWN_GAME_ID}"]:
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, 404)


class TestServerFrontEnd(IsolatedAsyncioTestCase):
    def test_server_hands_the_game_manager_the_broadcaster(self) -> None:
        from src.app.server import game_manager, web_broadcaster

        self.assertIs(game_manager.front_end, web_broadcaster)

    def test_server_serves_no_json_or_websocket_routes(self) -> None:
        from src.app.server import app

        paths = [getattr(route, "path", "") for route in app.routes]
        self.assertEqual([path for path in paths if path.startswith(("/api", "/ws"))], [])
