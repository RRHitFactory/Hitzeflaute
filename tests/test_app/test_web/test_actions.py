import tempfile
from dataclasses import replace
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.routes import get_web_router, player_cookie_name
from src.engine.engine import Engine
from src.engine.referee import Referee
from src.ids import BusId, GameId, PlayerId
from src.models.game_settings import TurnType
from src.models.game_state import GameState, Phase
from src.models.message import GameToPlayerMessage, GameUpdate
from src.models.pending_state import PendingState
from tests.base_test import BaseTest
from tests.test_app.test_web.test_view_page import ALICE, ALICE_GENERATOR, BOB, BOB_GENERATOR, NPC_GENERATOR, UNKNOWN_GAME_ID, make_game_state

ACTION_ROUTES = ["buy", "activation", "bid", "end_turn", "migrate"]


class PhaseRecordingFrontEnd:
    """Hands every engine reply and game update to the broadcaster, keeping the phase of each update."""

    def __init__(self, broadcaster: Broadcaster) -> None:
        self.broadcaster = broadcaster
        self.update_phases: list[Phase] = []

    async def handle_player_messages(self, msgs: list[GameToPlayerMessage]) -> None:
        await self.broadcaster.handle_player_messages(msgs=msgs)

    async def broadcast_to_players(self, game_id: GameId, message: GameUpdate) -> None:
        self.update_phases.append(message.game_state.phase)
        await self.broadcaster.broadcast_to_players(game_id=game_id, message=message)


def make_action_game_state(turn_type: TurnType, phase: Phase, having_turn: list[PlayerId]) -> GameState:
    """The view tests' three-player game, with the NPC generator and the first line for sale at 100."""
    game_state = make_game_state(turn_type=turn_type, phase=phase, having_turn=having_turn)
    first_line_id = game_state.transmission.transmission_ids[0]
    for_sale = {"is_for_sale": True, "minimum_acquisition_price": 100.0}
    return game_state.update(
        game_state.assets.update_key_values(id=NPC_GENERATOR, key_values=for_sale),
        game_state.transmission.update_key_values(id=first_line_id, key_values=for_sale),
    )


def free_bus_away_from_freezer(game_state: GameState, player_id: PlayerId) -> BusId:
    freezer_bus = game_state.assets.get_freezer_for_player(player_id).as_obj().bus
    max_assets = game_state.game_settings.max_assets_per_bus
    return next(bus_id for bus_id in game_state.buses.bus_ids if bus_id != freezer_bus and len(game_state.assets.get_all_assets_at_bus(bus_id)) < max_assets)


class TestActionRoutes(BaseTest):
    def setUp(self) -> None:
        self.cache_dir = tempfile.TemporaryDirectory()
        self.game_repo = FileGameStateRepo(cache_dir=Path(self.cache_dir.name))
        broadcaster = Broadcaster()
        self.broadcaster = broadcaster
        self.front_end = PhaseRecordingFrontEnd(broadcaster=broadcaster)
        game_manager = GameManager(game_repo=self.game_repo, game_engine=Engine(), front_end=self.front_end)
        app = FastAPI()
        app.include_router(get_web_router(game_manager=game_manager, lobby_manager=LobbyManager(game_manager=game_manager), game_repo=self.game_repo, broadcaster=broadcaster))
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.cache_dir.cleanup()

    def store(self, game_state: GameState) -> GameId:
        self.game_repo.delete(game_id=game_state.game_id)
        self.game_repo.create(game=game_state)
        return game_state.game_id

    def stored(self, game_id: GameId) -> GameState:
        return self.game_repo.read(game_id)

    def post(self, game_id: GameId, action: str, form: dict[str, str], cookie: PlayerId | None) -> BeautifulSoup:
        headers = {} if cookie is None else {"cookie": f"{player_cookie_name(game_id=game_id)}={cookie}"}
        response = self.client.post(f"/game/{game_id}/{action}", data=form, headers=headers)
        self.assertEqual(response.status_code, 200, msg=response.text)
        return BeautifulSoup(response.text, "html.parser")

    def banner_text(self, soup: BeautifulSoup) -> str:
        banner = soup.select_one("#notice-banner")
        return "" if banner is None else banner.get_text()

    def test_buy_asset_moves_it_to_the_buyer_and_takes_the_price(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[ALICE]))
        soup = self.post(game_id=game_id, action="buy", form={"purchase_type": "asset", "purchase_id": str(NPC_GENERATOR)}, cookie=None)

        game_state = self.stored(game_id=game_id)
        self.assertEqual(game_state.assets[NPC_GENERATOR].owner_player, ALICE)
        self.assertEqual(game_state.players[ALICE].money, 900.0)
        self.assertIn("successfully bought asset", self.banner_text(soup=soup))

    def test_buy_transmission_moves_the_line_to_the_buyer(self) -> None:
        game_state = make_action_game_state(turn_type="online", phase=Phase.CONSTRUCTION, having_turn=[ALICE])
        line_id = game_state.transmission.transmission_ids[0]
        game_id = self.store(game_state)
        self.post(game_id=game_id, action="buy", form={"purchase_type": "transmission", "purchase_id": str(line_id)}, cookie=ALICE)

        self.assertEqual(self.stored(game_id=game_id).transmission[line_id].owner_player, ALICE)

    def test_refused_buy_shows_the_engine_reason_and_changes_nothing(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="hotseat", phase=Phase.CONSTRUCTION, having_turn=[ALICE]))
        soup = self.post(game_id=game_id, action="buy", form={"purchase_type": "asset", "purchase_id": str(BOB_GENERATOR)}, cookie=None)

        game_state = self.stored(game_id=game_id)
        self.assertEqual(game_state.assets[BOB_GENERATOR].owner_player, BOB)
        self.assertEqual(game_state.players[ALICE].money, 1000.0)
        self.assertIn(f"asset {BOB_GENERATOR} is not for sale", self.banner_text(soup=soup))

    def test_activation_stores_one_pending_activation(self) -> None:
        game_state = make_action_game_state(turn_type="online", phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE, BOB])
        line_id = game_state.transmission.transmission_ids[1]
        game_id = self.store(game_state)
        self.post(game_id=game_id, action="activation", form={"kind": "asset", "id": str(ALICE_GENERATOR), "active": "false"}, cookie=ALICE)
        self.post(game_id=game_id, action="activation", form={"kind": "line", "id": str(line_id), "active": "true"}, cookie=ALICE)

        pending_state = self.stored(game_id=game_id).pending_state
        self.assertEqual(dict(pending_state.asset_activation), {ALICE_GENERATOR: False})
        self.assertEqual(dict(pending_state.line_activation), {line_id: True})

    def test_bid_stores_one_pending_bid(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        self.post(game_id=game_id, action="bid", form={"asset_id": str(ALICE_GENERATOR), "bid_price": "12.5"}, cookie=ALICE)

        self.assertEqual(dict(self.stored(game_id=game_id).pending_state.bids), {ALICE_GENERATOR: 12.5})

    def test_bid_that_is_not_a_finite_non_negative_number_is_refused(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        for case_id, bid_price in [("negative", "-1"), ("nan", "nan"), ("infinite", "inf"), ("text", "cheap"), ("empty", "")]:
            with self.subTest(case_id):
                soup = self.post(game_id=game_id, action="bid", form={"asset_id": str(ALICE_GENERATOR), "bid_price": bid_price}, cookie=ALICE)
                self.assertIn("A bid must be a number of at least 0.", self.banner_text(soup=soup))
                self.assertEqual(dict(self.stored(game_id=game_id).pending_state.bids), {})

    def test_malformed_form_fields_are_refused_before_the_engine(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE, BOB]))
        cases = [
            ("buy_id_not_a_number", "buy", {"purchase_type": "asset", "purchase_id": "ten"}),
            ("buy_id_not_an_integer", "buy", {"purchase_type": "asset", "purchase_id": f"{NPC_GENERATOR}.0"}),
            ("buy_type_unknown", "buy", {"purchase_type": "bus", "purchase_id": "1"}),
            ("buy_fields_missing", "buy", {}),
            ("activation_id_not_a_number", "activation", {"kind": "asset", "id": "-1", "active": "true"}),
            ("activation_kind_unknown", "activation", {"kind": "bus", "id": "1", "active": "true"}),
            ("activation_state_unknown", "activation", {"kind": "asset", "id": str(ALICE_GENERATOR), "active": "maybe"}),
            ("bid_asset_not_a_number", "bid", {"asset_id": "x", "bid_price": "3"}),
            ("migrate_bus_not_a_number", "migrate", {"bus": "north"}),
        ]
        for case_id, action, form in cases:
            with self.subTest(case_id):
                soup = self.post(game_id=game_id, action=action, form=form, cookie=ALICE)
                self.assertIn("could not be read", self.banner_text(soup=soup))
                game_state = self.stored(game_id=game_id)
                self.assertEqual(game_state.pending_state, PendingState())
                self.assertEqual(game_state.assets[NPC_GENERATOR].owner_player, PlayerId.get_npc())

    def test_end_turn_ends_only_the_actor_turn_online(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        self.post(game_id=game_id, action="end_turn", form={}, cookie=ALICE)

        players = self.stored(game_id=game_id).players
        self.assertFalse(players[ALICE].is_having_turn)
        self.assertTrue(players[BOB].is_having_turn)

    def test_end_turn_over_budget_is_refused_and_keeps_the_turn(self) -> None:
        # Alice's bids cost 150 against no money.
        game_id = self.store(make_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB], alice_money=-10.0))
        soup = self.post(game_id=game_id, action="end_turn", form={}, cookie=ALICE)

        self.assertIn("exceeds your available money", self.banner_text(soup=soup))
        self.assertTrue(self.stored(game_id=game_id).players[ALICE].is_having_turn)

    def test_the_view_after_an_action_carries_the_game_view_version(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        soup = self.post(game_id=game_id, action="bid", form={"asset_id": str(ALICE_GENERATOR), "bid_price": "5"}, cookie=ALICE)

        version = soup.select_one("#view-version")
        assert version is not None
        self.assertEqual(version["data-version"], str(self.broadcaster.view_version(game_id=game_id)))
        self.assertEqual(version["data-version"], "1")

    def test_player_out_of_turn_sees_the_engine_refusal(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[BOB]))
        soup = self.post(game_id=game_id, action="bid", form={"asset_id": str(ALICE_GENERATOR), "bid_price": "5"}, cookie=ALICE)

        self.assertIn("cannot play when it is not their turn", self.banner_text(soup=soup))
        self.assertEqual(dict(self.stored(game_id=game_id).pending_state.bids), {})

    def test_migration_moves_the_loser_freezer_and_returns_to_construction(self) -> None:
        game_id = GameManager.new_game(game_repo=self.game_repo, player_names=["Ann", "Ben"], turn_type="hotseat")
        game_state = self.stored(game_id=game_id)
        loser_id = Referee.get_last_place_player_id(gs=game_state)
        players = game_state.players
        for player_id in players.human_player_ids:
            players = players.update_key_values(id=player_id, key_values={"is_having_turn": player_id == loser_id})
        self.store(replace(game_state.update(players), phase=Phase.MIGRATION))
        freezer_id = game_state.assets.get_freezer_for_player(loser_id).as_obj().id
        target_bus = free_bus_away_from_freezer(game_state=game_state, player_id=loser_id)
        self.post(game_id=game_id, action="migrate", form={"bus": str(target_bus)}, cookie=None)

        game_state = self.stored(game_id=game_id)
        self.assertEqual(game_state.assets[freezer_id].bus, target_bus)
        self.assertEqual(game_state.phase, Phase.CONSTRUCTION)

    def test_post_after_game_over_shows_the_error_in_the_banner(self) -> None:
        game_state = make_action_game_state(turn_type="online", phase=Phase.CONSTRUCTION, having_turn=[ALICE])
        game_id = self.store(replace(game_state, game_over=True))
        with self.assertLogs(level="ERROR"):
            soup = self.post(game_id=game_id, action="end_turn", form={}, cookie=ALICE)

        self.assertIn("Game is over", self.banner_text(soup=soup))

    def test_spectator_post_is_refused_with_a_notice(self) -> None:
        game_id = self.store(make_action_game_state(turn_type="online", phase=Phase.BIDDING, having_turn=[ALICE, BOB]))
        soup = self.post(game_id=game_id, action="end_turn", form={}, cookie=None)

        self.assertIn("Only a player of this game can act", self.banner_text(soup=soup))
        self.assertTrue(self.stored(game_id=game_id).players[ALICE].is_having_turn)

    def test_unknown_game_gives_404_on_every_action(self) -> None:
        for action in ACTION_ROUTES:
            for game_id in [str(UNKNOWN_GAME_ID), "abc"]:
                with self.subTest(f"{action}_{game_id}"):
                    response = self.client.post(f"/game/{game_id}/{action}", data={})
                    self.assertEqual(response.status_code, 404)

    def test_hotseat_round_through_the_routes_alone(self) -> None:
        game_id = GameManager.new_game(game_repo=self.game_repo, player_names=["Ann", "Ben"], turn_type="hotseat")
        phases_ended = []
        for _ in range(20):
            game_state = self.stored(game_id=game_id)
            if game_state.game_round == 2:
                break
            phases_ended.append(game_state.phase)
            if game_state.phase is Phase.MIGRATION:
                # The auction sends the round through migration only when the last-placed player's ice cream melted.
                loser_id = Referee.get_last_place_player_id(gs=game_state)
                self.post(game_id=game_id, action="migrate", form={"bus": str(free_bus_away_from_freezer(game_state=game_state, player_id=loser_id))}, cookie=None)
            else:
                self.post(game_id=game_id, action="end_turn", form={}, cookie=None)

        game_state = self.stored(game_id=game_id)
        self.assertEqual(game_state.game_round, 2)
        self.assertEqual(game_state.phase, Phase.CONSTRUCTION)
        self.assertEqual(sorted(set(phases_ended) - {Phase.MIGRATION}), [Phase.CONSTRUCTION, Phase.SNEAKY_TRICKS, Phase.BIDDING])
        self.assertIn(Phase.DA_AUCTION, self.front_end.update_phases)
