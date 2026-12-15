import asyncio
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster, SseEvent
from src.app.web.routes import get_web_router, player_cookie_name
from src.engine.engine import Engine
from src.engine.referee import Referee
from src.ids import GameId, PlayerId
from src.models.game_state import Phase
from tests.base_test import BaseTest
from tests.test_app.test_web.test_actions import free_bus_away_from_freezer

UNKNOWN_LOBBY_ID = 999


def drain(queue: asyncio.Queue[SseEvent]) -> list[str]:
    events = []
    while not queue.empty():
        events.append(queue.get_nowait().event)
    return events


def page(response: Response) -> BeautifulSoup:
    return BeautifulSoup(response.text, "html.parser")


def alert_text(response: Response) -> str:
    alert = page(response=response).select_one("[role=alert]")
    return "" if alert is None else alert.get_text()


class TestLobbyRoutes(BaseTest):
    def setUp(self) -> None:
        self.cache_dir = tempfile.TemporaryDirectory()
        self.game_repo = FileGameStateRepo(cache_dir=Path(self.cache_dir.name))
        self.broadcaster = Broadcaster()
        game_manager = GameManager(game_repo=self.game_repo, game_engine=Engine(), front_end=self.broadcaster)
        self.lobby_manager = LobbyManager(game_manager=game_manager)
        self.app = FastAPI()
        self.app.include_router(get_web_router(game_manager=game_manager, lobby_manager=self.lobby_manager, game_repo=self.game_repo, broadcaster=self.broadcaster))

    def tearDown(self) -> None:
        self.cache_dir.cleanup()

    def new_client(self) -> TestClient:
        return TestClient(self.app, follow_redirects=False)

    def create_lobby(self) -> GameId:
        response = self.new_client().post("/lobby")
        self.assertEqual(response.status_code, 303)
        location = response.headers["location"]
        self.assertRegex(location, r"^/lobby/\d+$")
        return GameId(int(location.removeprefix("/lobby/")))

    def join(self, client: TestClient, game_id: GameId, player_name: str) -> Response:
        return client.post(f"/lobby/{game_id}/join", data={"player_name": player_name})

    def joined_client(self, game_id: GameId, player_name: str) -> TestClient:
        client = self.new_client()
        response = self.join(client=client, game_id=game_id, player_name=player_name)
        self.assertEqual(response.status_code, 303, msg=response.text)
        self.assertEqual(response.headers["location"], f"/lobby/{game_id}")
        return client

    def cookie(self, client: TestClient, game_id: GameId) -> str | None:
        return client.cookies.get(player_cookie_name(game_id=game_id))

    def listed_names(self, response: Response) -> list[str]:
        return [cell.get_text(strip=True) for cell in page(response=response).select("[data-lobby-player] [data-column=name]")]

    def test_create_lobby_redirects_to_a_lobby_page_with_the_name_form(self) -> None:
        game_id = self.create_lobby()
        response = self.new_client().get(f"/lobby/{game_id}")

        self.assertEqual(response.status_code, 200)
        form = page(response=response).select_one(f"form[action='/lobby/{game_id}/join']")
        assert form is not None
        self.assertIsNotNone(form.select_one("input[name=player_name]"))
        self.assertIsNone(page(response=response).select_one("#lobby-players"))

    def test_two_clients_join_and_each_gets_its_own_cookie(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        ben = self.joined_client(game_id=game_id, player_name="Ben")

        self.assertEqual(self.cookie(client=ann, game_id=game_id), "1")
        self.assertEqual(self.cookie(client=ben, game_id=game_id), "2")
        for client in [ann, ben]:
            with self.subTest(self.cookie(client=client, game_id=game_id)):
                response = client.get(f"/lobby/{game_id}")
                self.assertEqual(self.listed_names(response=response), ["Ann", "Ben"])
                self.assertIn(f"/lobby/{game_id}", page(response=response).select_one("#share-link")["value"])

    def test_lobby_page_refreshes_its_player_list_on_lobby_events(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        soup = page(response=ann.get(f"/lobby/{game_id}"))

        stream = soup.select_one("[sse-connect]")
        players = soup.select_one("#lobby-players")
        assert stream is not None and players is not None
        self.assertEqual(stream["sse-connect"], f"/sse/lobby/{game_id}")
        self.assertEqual(players["hx-get"], f"/lobby/{game_id}/players")
        self.assertEqual(players["hx-trigger"], "sse:changed, sse:started")

    def test_start_shows_to_the_host_only_with_at_least_two_players(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        start_form = f"form[action='/lobby/{game_id}/start']"
        self.assertIsNone(page(response=ann.get(f"/lobby/{game_id}/players")).select_one(start_form))

        ben = self.joined_client(game_id=game_id, player_name="Ben")
        self.assertIsNotNone(page(response=ann.get(f"/lobby/{game_id}/players")).select_one(start_form))
        self.assertIsNone(page(response=ben.get(f"/lobby/{game_id}/players")).select_one(start_form))

    def test_players_fragment_lists_the_players(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        self.joined_client(game_id=game_id, player_name="Ben")

        response = ann.get(f"/lobby/{game_id}/players")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.listed_names(response=response), ["Ann", "Ben"])
        self.assertNotIn("<html", response.text)

    def test_the_same_exact_name_gets_back_its_player_id(self) -> None:
        game_id = self.create_lobby()
        self.joined_client(game_id=game_id, player_name="Ann")
        self.joined_client(game_id=game_id, player_name="Ben")
        returning_ann = self.joined_client(game_id=game_id, player_name="Ann")

        self.assertEqual(self.cookie(client=returning_ann, game_id=game_id), "1")
        lobby = self.lobby_manager.get_lobby(game_id=game_id)
        assert lobby is not None
        self.assertEqual(lobby.get_player_names(), ["Ann", "Ben"])

    def test_refused_joins_show_a_message_and_set_no_cookie(self) -> None:
        cases = [
            ("empty_name", [], "   ", "Enter a name"),
            ("case_insensitive_duplicate", ["Ann"], "ann", "already taken"),
            ("full_lobby", ["Ann", "Ben", "Cat", "Dan", "Eve"], "Fay", "full"),
        ]
        for case_id, present_names, player_name, message in cases:
            with self.subTest(case_id):
                game_id = self.create_lobby()
                for present_name in present_names:
                    self.joined_client(game_id=game_id, player_name=present_name)
                client = self.new_client()
                response = self.join(client=client, game_id=game_id, player_name=player_name)

                self.assertEqual(response.status_code, 400)
                self.assertIn(message, alert_text(response=response))
                self.assertIsNotNone(page(response=response).select_one("input[name=player_name]"))
                self.assertIsNone(self.cookie(client=client, game_id=game_id))

    def test_join_to_a_started_lobby_shows_a_message(self) -> None:
        game_id = self.create_lobby()
        self.joined_client(game_id=game_id, player_name="Ann")
        self.lobby_manager.start_lobby(game_id=game_id)
        response = self.join(client=self.new_client(), game_id=game_id, player_name="Ben")

        self.assertEqual(response.status_code, 400)
        self.assertIn("already started", alert_text(response=response))

    def test_lobby_queue_receives_changed_on_join_and_started_on_start(self) -> None:
        game_id = self.create_lobby()
        queue = self.broadcaster.connect_lobby(game_id=game_id)
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        self.joined_client(game_id=game_id, player_name="Ben")
        self.assertEqual(drain(queue=queue), ["changed", "changed"])

        response = ann.post(f"/lobby/{game_id}/start")
        self.assertEqual(response.status_code, 303, msg=response.text)
        self.assertEqual(response.headers["location"], f"/game/{game_id}")
        self.assertEqual(drain(queue=queue), ["started"])

        self.assertIsNone(self.lobby_manager.get_lobby(game_id=game_id))
        game_state = self.game_repo.read(game_id)
        self.assertEqual(game_state.game_settings.turn_type, "online")
        self.assertEqual(game_state.players.human_player_names, ["Ann", "Ben"])

    def test_start_by_a_non_host_or_with_one_player_is_refused(self) -> None:
        cases = [
            ("one_player", ["Ann"], 0, "at least 2 players"),
            ("non_host", ["Ann", "Ben"], 1, "Only the host"),
            ("no_cookie", ["Ann", "Ben"], None, "Only the host"),
        ]
        for case_id, player_names, starter_index, message in cases:
            with self.subTest(case_id):
                game_id = self.create_lobby()
                queue = self.broadcaster.connect_lobby(game_id=game_id)
                clients = [self.joined_client(game_id=game_id, player_name=player_name) for player_name in player_names]
                starter = self.new_client() if starter_index is None else clients[starter_index]
                response = starter.post(f"/lobby/{game_id}/start")

                self.assertEqual(response.status_code, 400)
                self.assertIn(message, alert_text(response=response))
                self.assertNotIn("started", drain(queue=queue))
                self.assertIsNotNone(self.lobby_manager.get_lobby(game_id=game_id))
                self.assertNotIn(game_id, self.game_repo.list_games())

    def test_lobby_and_players_fragment_lead_into_the_game_once_started(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        ben = self.joined_client(game_id=game_id, player_name="Ben")
        ann.post(f"/lobby/{game_id}/start")

        players_response = ben.get(f"/lobby/{game_id}/players")
        self.assertEqual(players_response.status_code, 200)
        self.assertEqual(players_response.headers["hx-redirect"], f"/game/{game_id}")
        lobby_response = ben.get(f"/lobby/{game_id}")
        self.assertEqual(lobby_response.status_code, 303)
        self.assertEqual(lobby_response.headers["location"], f"/game/{game_id}")

    def test_second_start_redirects_to_the_game(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        self.joined_client(game_id=game_id, player_name="Ben")
        self.assertEqual(ann.post(f"/lobby/{game_id}/start").status_code, 303)

        response = ann.post(f"/lobby/{game_id}/start")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], f"/game/{game_id}")

    def test_lobby_stream_of_a_started_lobby_gives_404(self) -> None:
        game_id = self.create_lobby()
        ann = self.joined_client(game_id=game_id, player_name="Ann")
        self.joined_client(game_id=game_id, player_name="Ben")
        ann.post(f"/lobby/{game_id}/start")

        self.assertEqual(ann.get(f"/sse/lobby/{game_id}").status_code, 404)

    def test_join_refusal_is_the_rule_join_lobby_applies(self) -> None:
        cases = [
            ("accepted", ["Ann"], False, "Ben", None),
            ("case_insensitive_duplicate", ["Ann"], False, "ann", "The name ann is already taken."),
            ("full_lobby", ["Ann", "Ben", "Cat", "Dan", "Eve"], False, "Fay", "The lobby is full: it holds 5 players."),
            ("started_lobby", ["Ann"], True, "Ben", "The game has already started."),
        ]
        for case_id, present_names, is_started, player_name, refusal in cases:
            with self.subTest(case_id):
                game_id = self.lobby_manager.create_lobby()
                for present_name in present_names:
                    self.lobby_manager.join_lobby(game_id=game_id, player_name=present_name)
                if is_started:
                    self.lobby_manager.start_lobby(game_id=game_id)

                self.assertEqual(self.lobby_manager.join_refusal(game_id=game_id, player_name=player_name), refusal)
                joined = self.lobby_manager.join_lobby(game_id=game_id, player_name=player_name)
                self.assertEqual(joined is None, refusal is not None)

    def test_join_refusal_of_an_unknown_lobby(self) -> None:
        self.assertEqual(self.lobby_manager.join_refusal(game_id=GameId(UNKNOWN_LOBBY_ID), player_name="Ann"), f"There is no lobby {UNKNOWN_LOBBY_ID}.")
        self.assertIsNone(self.lobby_manager.join_lobby(game_id=GameId(UNKNOWN_LOBBY_ID), player_name="Ann"))

    def test_player_names_are_escaped(self) -> None:
        game_id = self.create_lobby()
        client = self.joined_client(game_id=game_id, player_name="<b>Ann</b>")

        for path in [f"/lobby/{game_id}", f"/lobby/{game_id}/players"]:
            with self.subTest(path):
                response = client.get(path)
                self.assertNotIn("<b>Ann</b>", response.text)
                self.assertEqual(self.listed_names(response=response), ["<b>Ann</b>"])

    def test_unknown_lobby_gives_404(self) -> None:
        client = self.new_client()
        for lobby_id in [str(UNKNOWN_LOBBY_ID), "abc"]:
            for method, path in [("get", ""), ("get", "/players"), ("post", "/join"), ("post", "/start")]:
                with self.subTest(f"{method}_{lobby_id}{path}"):
                    response = client.request(method, f"/lobby/{lobby_id}{path}", data={"player_name": "Ann"} if path == "/join" else None)
                    self.assertEqual(response.status_code, 404)

    def test_each_client_sees_its_own_viewer_and_plays_an_online_round(self) -> None:
        game_id = self.create_lobby()
        clients = {
            PlayerId(1): self.joined_client(game_id=game_id, player_name="Ann"),
            PlayerId(2): self.joined_client(game_id=game_id, player_name="Ben"),
        }
        clients[PlayerId(1)].post(f"/lobby/{game_id}/start")

        for player_id, client in clients.items():
            with self.subTest(f"viewer_{player_id}"):
                rows = page(response=client.get(f"/game/{game_id}/view")).select("tr.bg-yellow-50[data-player-id]")
                self.assertEqual([row["data-player-id"] for row in rows], [str(player_id)])

        phases_ended = []
        for _ in range(20):
            game_state = self.game_repo.read(game_id)
            if game_state.game_round == 2:
                break
            phases_ended.append(game_state.phase)
            actor_id = next(player_id for player_id in game_state.current_players if player_id in clients)
            if game_state.phase is Phase.MIGRATION:
                loser_id = Referee.get_last_place_player_id(gs=game_state)
                target_bus = free_bus_away_from_freezer(game_state=game_state, player_id=loser_id)
                response = clients[loser_id].post(f"/game/{game_id}/migrate", data={"bus": str(target_bus)})
            else:
                response = clients[actor_id].post(f"/game/{game_id}/end_turn")
            self.assertEqual(response.status_code, 200, msg=response.text)

        game_state = self.game_repo.read(game_id)
        self.assertEqual(game_state.game_round, 2)
        self.assertEqual(game_state.phase, Phase.CONSTRUCTION)
        self.assertTrue({Phase.CONSTRUCTION, Phase.SNEAKY_TRICKS, Phase.BIDDING} <= set(phases_ended))
