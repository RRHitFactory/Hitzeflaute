import itertools
from collections import Counter

from src.ids import BusId, GameId, PlayerId
from src.models.assets import AssetInfo, AssetRepo
from src.models.buses import Bus, BusRepo
from src.models.game_settings import GameSettings
from src.models.game_state import GameState
from src.models.transmission import TransmissionRepo
from src.new_game.new_game import GameInitializer, TransmissionTopologyMaker
from src.new_game.trigram_maker import make_trigrams
from tests.base_test import BaseTest
from tests.utils.repo_maker import BusRepoMaker


def get_cartesian_product_of_topologies():
    bus_topologies = ["line", "grid", "random", "regular_polygon", "layered_polygon"]
    transmission_topologies = ["sequential", "random", "grid", "spiderweb"]
    return itertools.product(bus_topologies, transmission_topologies)


def buses_reachable_from_the_first(bus_repo: BusRepo, topology: set[tuple[BusId, BusId]]) -> set[BusId]:
    reached = {bus_repo.bus_ids[0]}
    frontier = [bus_repo.bus_ids[0]]
    while frontier:
        bus_id = frontier.pop()
        neighbours = {other for line in topology if bus_id in line for other in line} - reached
        reached |= neighbours
        frontier.extend(neighbours)
    return reached


class TestGameInitializer(BaseTest):
    def setUp(self) -> None:
        self.game_id = GameId(1)
        self.player_names = ["Alice", "Bob", "Charlie"]
        self.settings = GameSettings(n_buses=10)

    def test_create_new_game(self) -> None:
        game_initializer = GameInitializer(settings=self.settings)
        game_state = game_initializer.create_new_game(game_id=self.game_id, player_names=self.player_names)

        self.assertIsInstance(game_state, GameState)
        self.assertEqual(game_state.game_id, self.game_id)
        self.assertEqual(len(game_state.players), len(self.player_names) + 1)
        for i, player_name in enumerate(self.player_names):
            player = game_state.players[PlayerId(i + 1)]
            self.assertEqual(player.name, player_name)
            self.assertEqual(player.money, 10000)  # Default money
        n_playing = len(game_state.players.get_currently_playing())
        self.assertEqual(n_playing, 1)  # Only one player should have the turn

        self.assertIsInstance(game_state.assets, AssetRepo)
        self.assertIsInstance(game_state.buses, BusRepo)
        self.assertIsInstance(game_state.transmission, TransmissionRepo)

        # check that settings are applied correctly
        self.assertEqual(len(game_state.buses), self.settings.n_buses)

        # check that every player owns a freezer
        for player_id in game_state.players.human_player_ids:
            freezer = game_state.assets.get_freezer_for_player(player_id=player_id).as_obj()
            self.assertIsInstance(freezer, AssetInfo)
            self.assertTrue(freezer.is_freezer)

        # check that all buses are connected
        for bus_id in game_state.buses.bus_ids:
            bus = game_state.buses[bus_id]
            self.assertIsInstance(bus, Bus)
            self.assertGreater(
                len(game_state.transmission.get_all_at_bus(bus_id)),
                0,
                f"Bus {bus_id} should be connected",
            )

    def _change_settings(self, **kwargs) -> GameSettings:
        settings_dict = self.settings.to_simple_dict()
        settings_dict.update(kwargs)
        return GameSettings.from_simple_dict(settings_dict)

    def test_create_new_game_with_custom_topologies(self):
        for bus_topo, transmission_topo in get_cartesian_product_of_topologies():
            custom_settings = self._change_settings(bus_topology=bus_topo, transmission_topology=transmission_topo)
            with self.subTest(bus_topology=bus_topo, transmission_topology=transmission_topo):
                game_initializer = GameInitializer(settings=custom_settings)
                gs = game_initializer.create_new_game(game_id=self.game_id, player_names=self.player_names)
                self.assertEqual(len(gs.buses), custom_settings.n_buses)

    def test_random_transmission_topology_connects_every_bus_within_the_line_limit(self) -> None:
        for max_lines_per_bus in (2, 3, 5):
            for _ in range(200):
                bus_repo = BusRepoMaker.make_quick(n_buses=10)
                topology = TransmissionTopologyMaker.make_random(bus_repo=bus_repo, n_connections=20, max_lines_per_bus=max_lines_per_bus)

                self.assertEqual(buses_reachable_from_the_first(bus_repo=bus_repo, topology=topology), set(bus_repo.bus_ids))
                lines_per_bus = Counter(bus_id for line in topology for bus_id in line)
                self.assertLessEqual(max(lines_per_bus.values()), max_lines_per_bus)

    def test_trigram(self) -> None:
        names = ["Sergio Zambrano", "Roman Cantu", "Giancarlo Marzano", "Alberte Bouso", "Robbie Muir"]
        trigrams = make_trigrams(names)
        self.assertEqual(trigrams, ["SZA", "RCA", "GMA", "ABO", "RMU"])
