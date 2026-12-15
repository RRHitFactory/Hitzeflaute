import polars as pl

from src.engine.referee import Referee
from src.ids import AssetId, BusId, PlayerId, TransmissionId
from src.models.assets import AssetInfo, AssetRepo, AssetType
from src.models.colors import Color
from src.models.game_state import GameState, Phase
from src.models.market_coupling_result import MarketCouplingResult
from src.models.message import IceCreamMeltedMessage
from src.models.player import Player, PlayerRepo
from src.models.transmission import TransmissionInfo
from tests.base_test import BaseTest
from tests.utils.game_state_maker import GameStateMaker, MarketResultMaker
from tests.utils.repo_maker import AssetRepoMaker, BusRepoMaker, PlayerRepoMaker, TransmissionRepoMaker


class TestReferee(BaseTest):
    @staticmethod
    def create_game_state_and_market_coupling_result(n_melted: int = 0) -> tuple[GameState, MarketCouplingResult]:
        game_maker = GameStateMaker()

        player_repo = PlayerRepoMaker.make_quick(n=max(3, n_melted))
        buses = BusRepoMaker.make_quick(n_buses=3, players=player_repo)
        asset_maker = AssetRepoMaker(bus_repo=buses, players=player_repo)
        transmission_maker = TransmissionRepoMaker(players=player_repo, buses=buses)

        for _ in range(6):
            asset_maker.add_asset(cat="Generator", power_std=0, is_for_sale=True)
            transmission_maker.add_transmission(is_for_sale=True)

        assets = asset_maker.make()
        game_state = game_maker.add_bus_repo(buses).add_asset_repo(assets).make()
        market_coupling_result = MarketResultMaker.make_quick(
            player_repo=game_state.players,
            bus_repo=game_state.buses,
            asset_repo=game_state.assets,
            transmission_repo=game_state.transmission,
            n_random_congested_transmissions=2,
            n_players_with_no_power_for_ice_cream=n_melted,
        )
        game_state = game_state.update(Phase.DA_AUCTION, market_coupling_result)

        return game_state, market_coupling_result

    def test_get_loser(self) -> None:
        player_repo = PlayerRepo(
            x=[
                Player(id=PlayerId.get_npc(), name="npc", trigram="NPC", money=0, color=Color("black"), is_having_turn=False),
                Player(id=PlayerId(1), name="winner", trigram="WIN", money=0, color=Color("black"), is_having_turn=False),
                Player(id=PlayerId(2), name="middle", trigram="MID", money=2000, color=Color("black"), is_having_turn=False),
                Player(id=PlayerId(3), name="loser", trigram="LOS", money=1000, color=Color("black"), is_having_turn=False),
            ]
        )

        def make_freezer(p: int, health: int) -> AssetInfo:
            return AssetInfo(id=AssetId(p), owner_player=PlayerId(p), asset_type=AssetType.LOAD, bus=BusId(p), power_expected=0.0, power_std=0.0, is_freezer=True, health=health)

        asset_repo = AssetRepo([make_freezer(p=1, health=5), make_freezer(p=2, health=4), make_freezer(p=3, health=4)])
        game_state = GameStateMaker().add_player_repo(player_repo).add_asset_repo(asset_repo).make()

        loser = Referee.get_last_place_player_id(gs=game_state)
        self.assertEqual(loser, PlayerId(3))

        game_state = game_state.update(player_repo.eliminate_players(player_repo.alive_human_player_ids))
        with self.assertRaises(AssertionError):
            Referee.get_last_place_player_id(gs=game_state)

    def test_melt_ice_creams(self) -> None:
        n_melted = 2
        game_state, market_result = self.create_game_state_and_market_coupling_result(n_melted=n_melted)
        freezers = game_state.assets.only_freezers
        game_state = game_state.update(Phase.DA_AUCTION)

        t0 = market_result.assets_dispatch.index[0]
        unpowered_freezer_ids = []
        for freezer in freezers:
            if market_result.assets_dispatch.loc[t0, freezer.id] == 0.0:  # type: ignore
                unpowered_freezer_ids.append(freezer.id)

        new_game_state, update_msgs = Referee.melt_ice_creams(game_state)
        melt_messages = [msg for msg in update_msgs if isinstance(msg, IceCreamMeltedMessage)]

        self.assertEqual(len(melt_messages), n_melted)
        self.assertEqual(len(update_msgs), len(unpowered_freezer_ids))

        for freezer_id in unpowered_freezer_ids:
            if game_state.assets[freezer_id].health > 1:
                self.assertLess(
                    new_game_state.assets[freezer_id].health,
                    game_state.assets[freezer_id].health,
                )
            else:
                self.assertFalse(new_game_state.assets[freezer_id].is_active)
                self.assertEqual(new_game_state.assets[freezer_id].health, 0)

    def test_wear_non_freezer_assets(self):
        game_state, market_result = self.create_game_state_and_market_coupling_result()
        wearable_assets = game_state.assets.not_freezers

        new_game_state, update_msgs = Referee.wear_non_freezer_assets(game_state)
        self.assertEqual(len(update_msgs), len(wearable_assets))

        for asset in wearable_assets:
            if asset.health > 1:
                self.assertLess(new_game_state.assets[asset.id].health, asset.health)
            else:
                self.assertFalse(new_game_state.assets[asset.id].is_active)
                self.assertEqual(new_game_state.assets[asset.id].health, 0)

    def test_wear_congested_transmission(self):
        game_state, market_result = self.create_game_state_and_market_coupling_result()

        new_game_state, update_msgs = Referee.wear_congested_transmission(game_state)

        n_congested_lines = 0
        congested_transmissions = []
        for transmission in game_state.transmission:
            if market_result.transmission_flows.loc[:, transmission.id].iloc[0] >= transmission.capacity:
                n_congested_lines += 1
                congested_transmissions.append(transmission)

        self.assertGreaterEqual(len(update_msgs), n_congested_lines)
        for msg in update_msgs:
            self.assertTrue(msg.message.startswith(f"Transmission line {msg.transmission_id} has worn"))

        for transmission in congested_transmissions:
            if transmission.health > 1:
                self.assertLess(
                    new_game_state.transmission[transmission.id].health,
                    transmission.health,
                )
            else:
                self.assertFalse(new_game_state.transmission[transmission.id].is_active)
                self.assertEqual(new_game_state.transmission[transmission.id].health, 0)

    def test_deactivate_loads_of_players_in_debt(self):
        game_state, market_result = self.create_game_state_and_market_coupling_result()

        # make the first player go in debt
        player = game_state.players[0]
        players = game_state.players.subtract_money(player_id=player.id, amount=player.money * 2 + 100)
        game_state = game_state.update(players)

        new_game_state, update_msgs = Referee.deactivate_loads_of_players_in_debt(game_state)
        loads_player_in_debt = new_game_state.assets.get_all_for_player(player_id=player.id).only_loads

        self.assertEqual(len(update_msgs), 1)
        for asset in loads_player_in_debt:
            self.assertFalse(new_game_state.assets[asset.id].is_active)

    def test_validate_purchase(self):
        game_state, market_result = self.create_game_state_and_market_coupling_result()
        for_sale_line = TransmissionInfo(
            id=TransmissionId(200), owner_player=PlayerId.get_npc(), bus1=BusId(1), bus2=BusId(2), reactance=2.0, capacity=100.0, is_for_sale=True, minimum_acquisition_price=100.0
        )
        game_state = game_state.update(game_state.transmission + for_sale_line)

        # make the first player go in debt
        poor_player = game_state.players[0]
        players = game_state.players.subtract_money(player_id=poor_player.id, amount=poor_player.money * 2 + 100)
        # make the second player rich
        rich_player = game_state.players[1]
        players = players.add_money(player_id=rich_player.id, amount=1e10)
        game_state = game_state.update(players)

        # get the first asset for sale
        asset = game_state.assets._filter([pl.col("is_for_sale"), pl.col("owner_player") == int(PlayerId.get_npc())]).as_objs()[0]
        # get the first transmission for sale
        transmission = game_state.transmission._filter([pl.col("is_for_sale"), pl.col("owner_player") == int(PlayerId.get_npc())]).as_objs()[0]

        self.assertTrue(len(Referee.validate_purchase(game_state, poor_player.id, asset.id)) == 1)
        self.assertTrue(len(Referee.validate_purchase(game_state, poor_player.id, transmission.id)) == 1)
        self.assertTrue(len(Referee.validate_purchase(game_state, rich_player.id, asset.id)) == 0)
        self.assertTrue(len(Referee.validate_purchase(game_state, rich_player.id, transmission.id)) == 0)
