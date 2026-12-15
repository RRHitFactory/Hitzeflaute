import inspect
import tempfile
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from bs4 import BeautifulSoup, Tag
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.routes import get_web_router, player_cookie_name
from src.app.web.views import build_game_view, resolve_viewer
from src.engine.engine import Engine
from src.ids import AssetId, BusId, GameId, PlayerId
from src.models.assets import AssetInfo, AssetRepo, AssetType
from src.models.colors import Color
from src.models.game_settings import GameSettings, TurnType
from src.models.game_state import GameState, Phase
from src.models.pending_state import PendingState
from src.models.player import Player, PlayerRepo
from tests.base_test import BaseTest
from tests.test_app.test_web.test_pages import SilentFrontEnd
from tests.utils.game_state_maker import GameStateMaker
from tests.utils.repo_maker import BusRepoMaker

ALICE = PlayerId(1)
BOB = PlayerId(2)
CAROL = PlayerId(3)
FOREIGN_PLAYER = PlayerId(99)
UNKNOWN_GAME_ID = 999
PHASE_PILL_TEXT = {
    Phase.CONSTRUCTION: "Construction Phase",
    Phase.SNEAKY_TRICKS: "Sneaky Tricks Phase",
    Phase.BIDDING: "Bidding Phase",
    Phase.DA_AUCTION: "Day-Ahead Auction Phase",
    Phase.MIGRATION: "Migration Phase",
    Phase.GAME_OVER: "Game over Phase",
}

ALICE_GENERATOR = AssetId(10)
ALICE_LOAD = AssetId(11)
ALICE_FREEZER = AssetId(12)
BOB_GENERATOR = AssetId(20)
BOB_FREEZER = AssetId(21)
CAROL_FREEZER = AssetId(22)
NPC_GENERATOR = AssetId(30)


def make_player(player_id: PlayerId, name: str, money: float, is_having_turn: bool) -> Player:
    return Player(id=player_id, name=name, trigram=name[:3].upper(), color=Color("#3366CC"), money=money, is_having_turn=is_having_turn)


def make_asset(asset_id: AssetId, owner: PlayerId, asset_type: AssetType, power: float, marginal_cost: float, bid: float, is_freezer: bool = False, health: int = 0) -> AssetInfo:
    return AssetInfo(
        id=asset_id,
        owner_player=owner,
        asset_type=asset_type,
        bus=BusId(0),
        power_expected=power,
        power_std=0.0,
        marginal_cost=marginal_cost,
        bid_price=bid,
        is_freezer=is_freezer,
        health=health,
    )


def make_game_state(
    turn_type: TurnType,
    phase: Phase,
    having_turn: list[PlayerId],
    alice_money: float = 1000.0,
    pending_state: PendingState = PendingState(),
    alice_name: str = "Alice",
) -> GameState:
    """Three players: Alice owns a generator, a load and a freezer; Bob a generator and a freezer; Carol a melted freezer; the NPC a generator."""
    players = PlayerRepo(
        [
            make_player(player_id=ALICE, name=alice_name, money=alice_money, is_having_turn=ALICE in having_turn),
            make_player(player_id=BOB, name="Bob", money=500.0, is_having_turn=BOB in having_turn),
            make_player(player_id=CAROL, name="Carol", money=-50.0, is_having_turn=CAROL in having_turn),
            Player.make_npc(),
        ]
    )
    assets = AssetRepo(
        [
            make_asset(asset_id=ALICE_GENERATOR, owner=ALICE, asset_type=AssetType.GENERATOR, power=10.0, marginal_cost=30.0, bid=20.0),
            make_asset(asset_id=ALICE_LOAD, owner=ALICE, asset_type=AssetType.LOAD, power=5.0, marginal_cost=40.0, bid=50.0, health=7),
            make_asset(asset_id=ALICE_FREEZER, owner=ALICE, asset_type=AssetType.LOAD, power=2.0, marginal_cost=60.0, bid=60.0, is_freezer=True, health=3),
            make_asset(asset_id=BOB_GENERATOR, owner=BOB, asset_type=AssetType.GENERATOR, power=8.0, marginal_cost=25.0, bid=25.0),
            make_asset(asset_id=BOB_FREEZER, owner=BOB, asset_type=AssetType.LOAD, power=2.0, marginal_cost=60.0, bid=60.0, is_freezer=True, health=4),
            make_asset(asset_id=CAROL_FREEZER, owner=CAROL, asset_type=AssetType.LOAD, power=2.0, marginal_cost=60.0, bid=60.0, is_freezer=True, health=0),
            make_asset(asset_id=NPC_GENERATOR, owner=PlayerId.get_npc(), asset_type=AssetType.GENERATOR, power=10.0, marginal_cost=10.0, bid=10.0),
        ]
    )
    game_state = (
        GameStateMaker()
        .add_game_id(GameId(1))
        .add_game_settings(GameSettings(turn_type=turn_type))
        .add_phase(phase)
        .add_player_repo(players)
        .add_bus_repo(BusRepoMaker.make_quick(n_buses=3, players=players))
        .add_asset_repo(assets)
        .make()
    )
    return replace(game_state, pending_state=pending_state)


class TestResolveViewer(BaseTest):
    def test_hotseat_viewer_is_the_first_player_having_the_turn_whatever_the_cookie(self) -> None:
        game_state = make_game_state(turn_type="hotseat", phase=Phase.BIDDING, having_turn=[BOB, CAROL])
        for cookie_player_id in [None, ALICE]:
            with self.subTest(cookie_player_id=cookie_player_id):
                viewer = resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id)
                self.assertEqual(viewer.player_id, BOB)
                self.assertTrue(viewer.controls_enabled)
                self.assertEqual(viewer.waiting_for, [])

    def test_hotseat_with_nobody_having_the_turn_is_a_spectator(self) -> None:
        viewer = resolve_viewer(game_state=make_game_state(turn_type="hotseat", phase=Phase.DA_AUCTION, having_turn=[]), cookie_player_id=None)
        self.assertIsNone(viewer.player_id)
        self.assertFalse(viewer.controls_enabled)
        self.assertEqual(viewer.waiting_for, [])

    def test_online_one_by_one_phase_enables_only_the_first_active_player(self) -> None:
        game_state = make_game_state(turn_type="online", phase=Phase.CONSTRUCTION, having_turn=[ALICE, BOB])
        first = resolve_viewer(game_state=game_state, cookie_player_id=ALICE)
        second = resolve_viewer(game_state=game_state, cookie_player_id=BOB)
        self.assertEqual((first.player_id, first.controls_enabled, first.waiting_for), (ALICE, True, []))
        self.assertEqual((second.player_id, second.controls_enabled, second.waiting_for), (BOB, False, ["Alice"]))

    def test_online_simultaneous_phase_enables_every_active_player(self) -> None:
        game_state = make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB])
        for player_id in [ALICE, BOB]:
            with self.subTest(player_id=player_id):
                self.assertTrue(resolve_viewer(game_state=game_state, cookie_player_id=player_id).controls_enabled)
        finished = resolve_viewer(game_state=game_state, cookie_player_id=CAROL)
        self.assertEqual((finished.player_id, finished.controls_enabled, finished.waiting_for), (CAROL, False, ["Alice", "Bob"]))

    def test_online_without_a_player_of_this_game_is_a_read_only_spectator(self) -> None:
        game_state = make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB])
        for cookie_player_id in [None, FOREIGN_PLAYER, PlayerId.get_npc()]:
            with self.subTest(cookie_player_id=cookie_player_id):
                viewer = resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id)
                self.assertIsNone(viewer.player_id)
                self.assertFalse(viewer.controls_enabled)
                self.assertEqual(viewer.waiting_for, ["Alice", "Bob"])


class TestBuildGameView(BaseTest):
    def test_player_table_holds_human_players_with_summed_freezer_health(self) -> None:
        game_state = make_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[BOB])
        view = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=None), notices=[])
        self.assertEqual([row.player_id for row in view.players], [ALICE, BOB, CAROL])
        self.assertEqual([row.ice_creams for row in view.players], [3, 4, 0])
        self.assertEqual([row.is_viewer for row in view.players], [False, False, False])
        self.assertEqual(view.players[0].colour, "#3366CC")

    def test_online_viewer_row_comes_first_and_is_marked(self) -> None:
        game_state = make_game_state(turn_type="online", phase=Phase.CONSTRUCTION, having_turn=[ALICE])
        view = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=BOB), notices=[])
        self.assertEqual([row.player_id for row in view.players], [BOB, ALICE, CAROL])
        self.assertEqual([row.is_viewer for row in view.players], [True, False, False])

    def test_bidding_costs_use_the_pending_bid_of_the_viewer_own_assets(self) -> None:
        pending_state = PendingState(bids=MappingProxyType({ALICE_GENERATOR: 25.0, BOB_GENERATOR: 1.0}))
        game_state = make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB], pending_state=pending_state)
        bidding = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=ALICE), notices=[]).bidding
        assert bidding is not None
        self.assertEqual([row.asset_id for row in bidding.rows], [ALICE_GENERATOR, ALICE_LOAD, ALICE_FREEZER])
        self.assertEqual([row.label for row in bidding.rows], ["Gen 10", "Load 11", "Freezer 12"])
        self.assertEqual([row.bid for row in bidding.rows], [25.0, 50.0, 60.0])
        # generator max(0, 10 * (30 - 25)); load max(0, 5 * (50 - 40)); freezer max(0, 2 * (60 - 60))
        self.assertEqual([row.cost for row in bidding.rows], [50.0, 50.0, 0.0])
        self.assertEqual((bidding.total_cost, bidding.budget, bidding.over_budget), (100.0, 1000.0, False))

    def test_costs_never_go_below_zero(self) -> None:
        pending_state = PendingState(bids=MappingProxyType({ALICE_GENERATOR: 100.0, ALICE_LOAD: 0.0}))
        game_state = make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE], pending_state=pending_state)
        bidding = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=ALICE), notices=[]).bidding
        assert bidding is not None
        self.assertEqual([row.cost for row in bidding.rows], [0.0, 0.0, 0.0])

    def test_over_budget_against_zero_for_negative_money_disables_end_turn(self) -> None:
        game_state = make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE], alice_money=-10.0)
        view = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=ALICE), notices=[])
        assert view.bidding is not None
        self.assertEqual((view.bidding.total_cost, view.bidding.budget, view.bidding.over_budget), (150.0, 0.0, True))
        self.assertTrue(view.viewer.controls_enabled)
        self.assertFalse(view.end_turn_enabled)

    def test_no_bidding_table_outside_bidding_or_without_controls(self) -> None:
        cases = [
            (make_game_state(turn_type="online", phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE]), ALICE),
            (make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[BOB]), ALICE),
            (make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE]), None),
        ]
        for game_state, cookie_player_id in cases:
            with self.subTest(phase=game_state.phase, cookie_player_id=cookie_player_id):
                view = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id), notices=[])
                self.assertIsNone(view.bidding)

    def test_only_the_last_bidder_end_turn_clears_the_auction(self) -> None:
        # (turn type, phase, players having the turn, viewer's cookie, whether End Turn clears the auction)
        cases: list[tuple[TurnType, Phase, list[PlayerId], PlayerId | None, bool]] = [
            ("online", Phase.BIDDING, [ALICE], ALICE, True),
            ("online", Phase.BIDDING, [ALICE, BOB], ALICE, False),
            ("online", Phase.BIDDING, [BOB], ALICE, False),
            ("online", Phase.SNEAKY_TRICKS, [ALICE], ALICE, False),
            ("hotseat", Phase.BIDDING, [CAROL], None, True),
            ("hotseat", Phase.BIDDING, [ALICE], None, False),
        ]
        for turn_type, phase, having_turn, cookie_player_id, clears_auction in cases:
            with self.subTest(turn_type=turn_type, phase=phase.name, having_turn=having_turn):
                game_state = make_game_state(turn_type=turn_type, phase=phase, having_turn=having_turn)
                view = build_game_view(game_state=game_state, viewer=resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id), notices=[])
                self.assertEqual(view.end_turn_clears_auction, clears_auction)

    def test_market_is_available_only_with_a_market_result(self) -> None:
        game_state = make_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[ALICE])
        viewer = resolve_viewer(game_state=game_state, cookie_player_id=None)
        self.assertTrue(build_game_view(game_state=game_state, viewer=viewer, notices=[]).market_available)
        without_market = replace(game_state, market_coupling_result=None)
        self.assertFalse(build_game_view(game_state=without_market, viewer=viewer, notices=[]).market_available)


class TestGamePages(BaseTest):
    def setUp(self) -> None:
        self.cache_dir = tempfile.TemporaryDirectory()
        self.game_repo = FileGameStateRepo(cache_dir=Path(self.cache_dir.name))
        game_manager = GameManager(game_repo=self.game_repo, game_engine=Engine(), front_end=SilentFrontEnd())
        self.broadcaster = Broadcaster()
        self.app = FastAPI()
        self.app.include_router(get_web_router(game_manager=game_manager, lobby_manager=LobbyManager(game_manager=game_manager), game_repo=self.game_repo, broadcaster=self.broadcaster))
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.cache_dir.cleanup()

    def store(self, game_state: GameState) -> GameId:
        self.game_repo.delete(game_id=game_state.game_id)
        self.game_repo.create(game=game_state)
        return game_state.game_id

    def get_view_text(self, game_id: GameId, cookie: str | None) -> str:
        # The cookie goes as raw header bytes, so a non-ASCII value reaches the server as a browser would send it.
        headers = {} if cookie is None else {b"cookie": f"{player_cookie_name(game_id=game_id)}={cookie}".encode()}
        response = self.client.get(f"/game/{game_id}/view", headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.text

    def get_view(self, game_id: GameId, cookie: str | None) -> BeautifulSoup:
        return BeautifulSoup(self.get_view_text(game_id=game_id, cookie=cookie), "html.parser")

    def select_tag(self, soup: BeautifulSoup | Tag, selector: str) -> Tag:
        tag = soup.select_one(selector)
        assert tag is not None, f"Nothing matches {selector}"
        return tag

    def test_game_routes_run_on_the_event_loop(self) -> None:
        # A sync route runs on a worker thread, where its read of a game file can meet the engine's write of it.
        repo_reading_paths = {
            "/setup",
            "/game/{game_id}",
            "/game/{game_id}/view",
            "/lobby",
            "/lobby/{game_id}",
            "/lobby/{game_id}/players",
            "/lobby/{game_id}/start",
            "/sse/game/{game_id}",
        }
        routes = [route for route in self.app.routes if isinstance(route, APIRoute) and route.path in repo_reading_paths]
        self.assertEqual({route.path for route in routes}, repo_reading_paths)
        for route in routes:
            with self.subTest(path=route.path, methods=sorted(route.methods)):
                self.assertTrue(inspect.iscoroutinefunction(route.endpoint))

    def test_shell_follows_the_dom_contract(self) -> None:
        game_id = self.store(make_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[ALICE]))
        response = self.client.get(f"/game/{game_id}")
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.text, "html.parser")
        game_view = self.select_tag(soup, "#game-view")
        self.assertEqual(game_view["hx-get"], f"/game/{game_id}/view")
        self.assertEqual(game_view["hx-trigger"], "load, sse:changed")
        self.assertEqual(game_view["hx-swap"], "innerHTML")
        self.assertIn("view-normal", self.select_tag(soup, "#game-shell")["class"])
        self.assertEqual(self.select_tag(soup, "[sse-connect]")["sse-connect"], f"/sse/game/{game_id}")
        self.assertEqual(self.select_tag(soup, "#announcement-slot")["sse-swap"], "announce")
        self.assertIsNotNone(soup.select_one("#connection-dot"))
        self.assertIsNotNone(soup.select_one("#notice-banner"))
        self.assertIsNotNone(soup.select_one("linearGradient#tower-grad-wind"))
        self.assertIn("Power Flow Game", self.select_tag(soup, "h1").get_text())

    def test_every_phase_in_both_modes_shows_the_right_controls(self) -> None:
        # (phase, players having the turn, viewer's cookie, expected controls, waited-for names)
        cases: list[tuple[TurnType, Phase, list[PlayerId], PlayerId | None, str, list[str]]] = [
            ("hotseat", Phase.CONSTRUCTION, [BOB], None, "your-turn", []),
            ("hotseat", Phase.SNEAKY_TRICKS, [ALICE, BOB], None, "your-turn", []),
            ("hotseat", Phase.BIDDING, [BOB, CAROL], None, "your-turn", []),
            ("hotseat", Phase.DA_AUCTION, [], None, "auction", []),
            ("hotseat", Phase.MIGRATION, [CAROL], None, "your-turn", []),
            ("hotseat", Phase.GAME_OVER, [], None, "game-over", []),
            ("online", Phase.CONSTRUCTION, [ALICE, BOB], BOB, "waiting", ["Alice"]),
            ("online", Phase.CONSTRUCTION, [ALICE, BOB], ALICE, "your-turn", []),
            ("online", Phase.SNEAKY_TRICKS, [ALICE, BOB], BOB, "your-turn", []),
            ("online", Phase.BIDDING, [ALICE, BOB], CAROL, "waiting", ["Alice", "Bob"]),
            ("online", Phase.DA_AUCTION, [], ALICE, "auction", []),
            ("online", Phase.MIGRATION, [BOB], ALICE, "waiting", ["Bob"]),
            ("online", Phase.MIGRATION, [BOB], BOB, "your-turn", []),
            ("online", Phase.GAME_OVER, [], ALICE, "game-over", []),
        ]
        for turn_type, phase, having_turn, cookie_player_id, expected_controls, expected_waiting in cases:
            with self.subTest(turn_type=turn_type, phase=phase.name, cookie_player_id=cookie_player_id):
                game_id = self.store(make_game_state(turn_type=turn_type, phase=phase, having_turn=having_turn))
                soup = self.get_view(game_id=game_id, cookie=None if cookie_player_id is None else str(cookie_player_id))
                controls = self.select_tag(soup, "[data-controls]")
                self.assertEqual(controls["data-controls"], expected_controls)
                self.assertEqual([item.get_text(strip=True) for item in soup.select("#waiting-for li")], expected_waiting)
                end_turn = soup.select_one("#end-turn")
                self.assertEqual(end_turn is not None, expected_controls == "your-turn")
                if end_turn is not None:
                    self.assertFalse(end_turn.has_attr("disabled"))
                    self.assertEqual(self.select_tag(soup, "form:has(#end-turn)")["hx-post"], f"/game/{game_id}/end_turn")
                self.assertEqual(soup.select_one("#bidding-table") is not None, phase == Phase.BIDDING and expected_controls == "your-turn")
                pill = self.select_tag(soup, "#game-status [data-phase-pill]")
                self.assertEqual(pill.get_text(strip=True), PHASE_PILL_TEXT[phase])

    def test_status_and_round_are_swapped_into_the_header(self) -> None:
        game_id = self.store(make_game_state(turn_type="hotseat", phase=Phase.BIDDING, having_turn=[ALICE]))
        soup = self.get_view(game_id=game_id, cookie=None)
        status = self.select_tag(soup, "#game-status")
        self.assertEqual(status["hx-swap-oob"], "true")
        self.assertIn("Round 1", status.get_text())
        pill = self.select_tag(status, "[data-phase-pill]")
        self.assertEqual(pill["title"], "Submit bids for the electricity market")
        self.assertIn("bg-yellow-200", pill["class"])

    def test_player_table_order_and_ice_creams(self) -> None:
        game_id = self.store(make_game_state(turn_type="online", phase=Phase.CONSTRUCTION, having_turn=[ALICE]))
        soup = self.get_view(game_id=game_id, cookie=str(CAROL))
        rows = soup.select("#player-table tbody tr")
        self.assertEqual([row["data-player-id"] for row in rows], [str(CAROL), str(ALICE), str(BOB)])
        self.assertEqual([self.select_tag(row, "[data-column=ice-creams]").get_text(strip=True) for row in rows], ["0", "3", "4"])
        self.assertIn("bg-yellow-50", rows[0]["class"])
        self.assertNotIn("bg-yellow-50", rows[1].get("class", []))
        self.assertEqual(self.select_tag(rows[0], "[data-column=money]").get_text(strip=True), "$-50")

    def test_pending_bids_are_shown_to_their_owner_only(self) -> None:
        pending_state = PendingState(bids=MappingProxyType({ALICE_GENERATOR: 27.0}))
        game_id = self.store(make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB], pending_state=pending_state))

        alice_soup = self.get_view(game_id=game_id, cookie=str(ALICE))
        alice_row = self.select_tag(alice_soup, f"#bidding-table tr[data-asset-id='{ALICE_GENERATOR}']")
        self.assertEqual(self.select_tag(alice_row, "input[name=bid_price]")["value"], "27")
        self.assertEqual(self.select_tag(alice_row, "input[name=asset_id]")["value"], str(ALICE_GENERATOR))
        bid_form = self.select_tag(alice_row, "form")
        self.assertEqual((bid_form["hx-post"], bid_form["hx-trigger"]), (f"/game/{game_id}/bid", "change"))
        self.assertEqual(self.select_tag(alice_row, "[data-column=cost]").get_text(strip=True), "30")

        bob_soup = self.get_view(game_id=game_id, cookie=str(BOB))
        self.assertEqual([row["data-asset-id"] for row in bob_soup.select("#bidding-table tbody tr")], [str(BOB_GENERATOR), str(BOB_FREEZER)])
        self.assertNotIn("27", self.select_tag(bob_soup, "#bidding-table").get_text())

    def test_over_budget_shows_the_total_red_and_disables_end_turn(self) -> None:
        game_id = self.store(make_game_state(turn_type="hotseat", phase=Phase.BIDDING, having_turn=[ALICE], alice_money=-10.0))
        soup = self.get_view(game_id=game_id, cookie=None)
        total = self.select_tag(soup, "#bidding-total")
        self.assertIn("text-red-600", total["class"])
        self.assertEqual(total.get_text(strip=True), "150 / 0")
        self.assertIn("exceeds available money", self.select_tag(soup, "#bidding-table").get_text())
        self.assertTrue(self.select_tag(soup, "#end-turn").has_attr("disabled"))

    def test_within_budget_shows_the_total_green(self) -> None:
        game_id = self.store(make_game_state(turn_type="hotseat", phase=Phase.BIDDING, having_turn=[ALICE]))
        soup = self.get_view(game_id=game_id, cookie=None)
        self.assertIn("text-green-600", self.select_tag(soup, "#bidding-total")["class"])
        self.assertFalse(self.select_tag(soup, "#end-turn").has_attr("disabled"))

    def test_no_cookie_or_a_foreign_cookie_gives_no_controls(self) -> None:
        game_id = self.store(make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        for cookie in [None, str(FOREIGN_PLAYER), "abc", "²", "-1"]:
            with self.subTest(cookie=cookie):
                soup = self.get_view(game_id=game_id, cookie=cookie)
                self.assertIsNone(soup.select_one("#end-turn"))
                self.assertIsNone(soup.select_one("#bidding-table"))
                self.assertEqual(self.select_tag(soup, "[data-controls]")["data-controls"], "waiting")
                self.assertEqual(soup.select("#player-table tr.bg-yellow-50"), [])

    def test_notices_are_shown_once_to_their_player(self) -> None:
        game_id = self.store(make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        self.broadcaster._notices[(game_id, ALICE)] = ["Not your turn <script>"]

        bob_soup = self.get_view(game_id=game_id, cookie=str(BOB))
        self.assertIsNone(bob_soup.select_one("#notice-banner"))

        alice_response_text = self.get_view_text(game_id=game_id, cookie=str(ALICE))
        self.assertNotIn("<script>", alice_response_text)
        banner = self.select_tag(BeautifulSoup(alice_response_text, "html.parser"), "#notice-banner")
        self.assertEqual(banner["hx-swap-oob"], "true")
        self.assertIn("Not your turn <script>", banner.get_text())

        self.assertIsNone(self.get_view(game_id=game_id, cookie=str(ALICE)).select_one("#notice-banner"))

    def test_hotseat_notices_wait_for_their_player_to_be_the_viewer(self) -> None:
        game_id = self.store(make_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[ALICE]))
        self.broadcaster._notices[(game_id, BOB)] = ["Bob's notice"]
        self.assertIsNone(self.get_view(game_id=game_id, cookie=None).select_one("#notice-banner"))

        self.store(make_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[BOB]))
        self.assertIn("Bob's notice", self.select_tag(self.get_view(game_id=game_id, cookie=None), "#notice-banner").get_text())

    def test_player_names_are_escaped(self) -> None:
        game_id = self.store(make_game_state(turn_type="online", phase=Phase.CONSTRUCTION, having_turn=[ALICE, BOB], alice_name="<b>Al</b>"))
        view_text = self.get_view_text(game_id=game_id, cookie=str(BOB))
        self.assertNotIn("<b>Al</b>", view_text)
        self.assertIn("&lt;b&gt;Al&lt;/b&gt;", view_text)

    def test_unknown_or_malformed_game_ids_give_the_404_page(self) -> None:
        for path in [f"/game/{UNKNOWN_GAME_ID}", f"/game/{UNKNOWN_GAME_ID}/view", "/game/abc", "/game/abc/view"]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertIn("text/html", response.headers["content-type"])
                self.assertIn("Game not found", response.text)
