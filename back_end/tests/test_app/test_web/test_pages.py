import tempfile
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.app.game_manager import FrontEndMessageHandler, GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.rendering import render_partial
from src.app.web.routes import get_web_router
from src.engine.engine import Engine
from src.ids import GameId
from src.models.message import GameToPlayerMessage, GameUpdate
from tests.base_test import BaseTest


class SilentFrontEnd:
    async def handle_player_messages(self, msgs: list[GameToPlayerMessage]) -> None:
        return None

    async def broadcast_to_players(self, game_id: GameId, message: GameUpdate) -> None:
        return None


class TestSetupPages(BaseTest):
    def setUp(self) -> None:
        self.cache_dir = tempfile.TemporaryDirectory()
        self.game_repo = FileGameStateRepo(cache_dir=Path(self.cache_dir.name))
        game_manager = GameManager(game_repo=self.game_repo, game_engine=Engine(), front_end=SilentFrontEnd())
        app = FastAPI()
        app.include_router(
            get_web_router(
                game_manager=game_manager,
                lobby_manager=LobbyManager(game_manager=game_manager),
                game_repo=self.game_repo,
                broadcaster=Broadcaster(),
            )
        )
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.cache_dir.cleanup()

    def get_soup(self, url: str) -> BeautifulSoup:
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.text, "html.parser")

    def test_landing_links_to_setup_and_holds_create_lobby_form(self) -> None:
        soup = self.get_soup("/")
        self.assertIsNotNone(soup.select_one('a[href="/setup"]'))
        lobby_form = soup.select_one('form[method="post"][action="/lobby"]')
        assert lobby_form is not None
        self.assertIn("Create lobby", lobby_form.get_text())

    def test_setup_offers_two_to_five_players_with_default_names(self) -> None:
        soup = self.get_soup("/setup")
        radios = soup.select('input[type="radio"][name="player_count"]')
        self.assertEqual([radio["value"] for radio in radios], ["2", "3", "4", "5"])
        self.assertEqual([radio["value"] for radio in radios if radio.has_attr("checked")], ["2"])
        names = soup.select('input[name="player_names"]')
        self.assertEqual([name["value"] for name in names], [f"Player {i}" for i in range(1, 6)])

    def test_setup_lists_existing_games_to_load(self) -> None:
        game_id = GameManager.new_game(game_repo=self.game_repo, player_names=["Ada", "Bo"], turn_type="hotseat")
        soup = self.get_soup("/setup")
        option = soup.select_one(f'select[name="game_id"] option[value="{game_id}"]')
        assert option is not None
        self.assertIn("Ada, Bo", option.get_text())

    def test_player_names_are_escaped(self) -> None:
        GameManager.new_game(game_repo=self.game_repo, player_names=["<b>Ada</b>", "Bo"], turn_type="hotseat")
        response = self.client.get("/setup")
        self.assertNotIn("<b>Ada</b>", response.text)
        self.assertIn("&lt;b&gt;Ada&lt;/b&gt;", response.text)

    def test_render_partial_renders_a_template_outside_a_request(self) -> None:
        html = render_partial("landing.html")
        self.assertIn("Create lobby", html)

    def test_post_setup_creates_hotseat_game_and_redirects_to_it(self) -> None:
        response = self.client.post(
            "/setup",
            data={"action": "create", "player_count": "3", "player_names": ["Ada", "Bo", "Cy", "Player 4", "Player 5"]},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        game_ids = self.game_repo.list_games()
        self.assertEqual(len(game_ids), 1)
        self.assertEqual(response.headers["location"], f"/game/{game_ids[0]}")
        game_state = self.game_repo.read(game_ids[0])
        self.assertTrue(game_state.is_hotseat)
        self.assertEqual(game_state.players.human_player_names, ["Ada", "Bo", "Cy"])

    def test_post_setup_with_blank_name_shows_error_and_creates_nothing(self) -> None:
        response = self.client.post(
            "/setup",
            data={"action": "create", "player_count": "2", "player_names": ["Ada", "  ", "Player 3", "Player 4", "Player 5"]},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Every player needs a name", response.text)
        self.assertEqual(self.game_repo.list_games(), [])

    def test_post_setup_with_player_count_out_of_range_is_refused(self) -> None:
        response = self.client.post(
            "/setup",
            data={"action": "create", "player_count": "6", "player_names": ["A", "B", "C", "D", "E", "F"]},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.game_repo.list_games(), [])

    def test_post_setup_load_redirects_to_the_chosen_game(self) -> None:
        game_id = GameManager.new_game(game_repo=self.game_repo, player_names=["Ada", "Bo"], turn_type="hotseat")
        response = self.client.post("/setup", data={"action": "load", "game_id": str(game_id)}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], f"/game/{game_id}")

    def test_post_setup_load_of_unknown_game_shows_error(self) -> None:
        response = self.client.post("/setup", data={"action": "load", "game_id": "999"}, follow_redirects=False)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Choose a saved game", response.text)


class TestBroadcasterSeam(BaseTest):
    def test_broadcaster_is_a_front_end_message_handler(self) -> None:
        front_end: FrontEndMessageHandler = Broadcaster()
        assert isinstance(front_end, FrontEndMessageHandler)


class TestServerWiring(BaseTest):
    def setUp(self) -> None:
        from src.app.server import app

        self.client = TestClient(app)

    def test_landing_page_is_served_at_root(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('href="/setup"', response.text)

    def test_vendored_scripts_and_stylesheet_serve(self) -> None:
        for path in ["/static/htmx-2.0.11.min.js", "/static/htmx-ext-sse-2.2.4.js", "/static/app.css"]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_base_page_loads_only_local_assets(self) -> None:
        soup = BeautifulSoup(self.client.get("/").text, "html.parser")
        sources = [script["src"] for script in soup.select("script[src]")] + [link["href"] for link in soup.select('link[rel="stylesheet"]')]
        self.assertEqual(sorted(sources), ["/static/app.css", "/static/htmx-2.0.11.min.js", "/static/htmx-ext-sse-2.2.4.js"])

    def test_health_still_answers(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "healthy")
