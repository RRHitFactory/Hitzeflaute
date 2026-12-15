import asyncio
from collections.abc import Coroutine
from dataclasses import replace

from bs4 import BeautifulSoup

from src.app.web.broadcaster import Broadcaster, SseEvent
from src.app.web.views import Announcement, build_announcement
from src.ids import GameId, PlayerId
from src.models.colors import Color
from src.models.game_settings import GameSettings, TurnType
from src.models.game_state import GameState, Phase
from src.models.message import Ack, GameUpdate, PlayerNotInTurn
from src.models.player import Player
from tests.base_test import BaseTest
from tests.utils.game_state_maker import GameStateMaker
from tests.utils.repo_maker import PlayerRepoMaker

ALICE = PlayerId(0)
BOB = PlayerId(1)
CAROL = PlayerId(2)
ESCAPED_BOB = "&lt;b&gt;Bob&lt;/b&gt;"


def make_game_state(game_id: GameId, turn_type: TurnType) -> GameState:
    names = {ALICE: "Alice", BOB: "<b>Bob</b>", CAROL: "Carol"}
    players = [
        Player(
            id=player_id,
            name=name,
            trigram=name[:3].upper(),
            color=Color(x=(0, 200, 200), color_model="hsv"),
            money=100.0,
            is_having_turn=True,
        )
        for player_id, name in names.items()
    ]
    player_repo = (PlayerRepoMaker() + players).make()
    return GameStateMaker().add_game_id(game_id).add_game_settings(GameSettings(turn_type=turn_type)).add_player_repo(player_repo).add_phase(Phase.CONSTRUCTION).make()


def drain(queue: asyncio.Queue[SseEvent]) -> list[SseEvent]:
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def announcements(queue: asyncio.Queue[SseEvent]) -> list[str]:
    return [event.data for event in drain(queue) if event.event == "announce"]


class BroadcasterTest(BaseTest):
    online_game = make_game_state(game_id=GameId(1), turn_type="online")
    other_game = make_game_state(game_id=GameId(2), turn_type="online")
    hotseat_game = make_game_state(game_id=GameId(3), turn_type="hotseat")

    def setUp(self) -> None:
        self.broadcaster = Broadcaster()

    def run_without_suspending(self, coroutine: Coroutine[object, object, None]) -> None:
        # A coroutine that never suspends finishes on its first step, with no event loop involved.
        with self.assertRaises(StopIteration):
            coroutine.send(None)

    def broadcast(self, game_state: GameState, game_over: bool = False, dead_players: list[PlayerId] | None = None, winners: list[PlayerId] | None = None) -> None:
        update = GameUpdate(game_id=game_state.game_id, game_state=game_state, game_over=game_over, dead_players=dead_players or [], winners=winners or [])
        self.run_without_suspending(self.broadcaster.broadcast_to_players(game_id=game_state.game_id, message=update))


class TestChanged(BroadcasterTest):
    def test_an_update_reaches_only_its_own_game(self) -> None:
        own_queues = [self.broadcaster.connect_game(game_id=GameId(1), viewer_id=viewer_id) for viewer_id in (ALICE, BOB, None)]
        other_queues = [self.broadcaster.connect_game(game_id=GameId(2), viewer_id=viewer_id) for viewer_id in (ALICE, BOB)]
        lobby_queue = self.broadcaster.connect_lobby(game_id=GameId(1))

        self.broadcast(game_state=self.online_game)

        for queue in own_queues:
            self.assertEqual(drain(queue), [SseEvent(event="changed", data="1")])
        for queue in [*other_queues, lobby_queue]:
            self.assertTrue(queue.empty())

    def test_changed_carries_the_view_version_counted_per_game(self) -> None:
        queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)
        other_game = replace(self.online_game, game_id=GameId(2))

        self.broadcast(game_state=self.online_game)
        self.broadcast(game_state=other_game)
        self.broadcast(game_state=self.online_game)

        self.assertEqual([event.data for event in drain(queue)], ["1", "2"])
        self.assertEqual((self.broadcaster.view_version(game_id=GameId(1)), self.broadcaster.view_version(game_id=GameId(2))), (2, 1))
        self.assertEqual(self.broadcaster.view_version(game_id=GameId(3)), 0)

    def test_a_plain_update_sends_no_announcement(self) -> None:
        queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)
        self.broadcast(game_state=self.online_game)
        self.assertEqual(announcements(queue), [])

    def test_da_auction_update_sends_the_clearing_spinner(self) -> None:
        # The repo never holds the auction state, so a re-fetch on "changed" could not show the spinner.
        queues = [self.broadcaster.connect_game(game_id=GameId(1), viewer_id=viewer_id) for viewer_id in (ALICE, BOB, None)]
        self.broadcast(game_state=replace(self.online_game, phase=Phase.DA_AUCTION))

        for queue in queues:
            events = drain(queue)
            self.assertEqual([event.event for event in events], ["clearing"])
            controls = BeautifulSoup(events[0].data, "html.parser")
            spinner = controls.select_one("[data-controls]")
            assert spinner is not None
            self.assertEqual(spinner["data-controls"], "auction")
            self.assertIn("Clearing auction", spinner.get_text())
            self.assertEqual(controls.select("form, button, input"), [])


class TestAnnouncements(BroadcasterTest):
    def test_winners_are_named_you_only_for_the_viewer_online(self) -> None:
        alice_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)
        bob_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=BOB)
        spectator_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=None)

        self.broadcast(game_state=self.online_game, game_over=True, winners=[ALICE])

        [alice_announcement] = announcements(alice_queue)
        self.assertIn("🎉", alice_announcement)
        self.assertIn("You are the winner!", alice_announcement)
        self.assertIn(f"{ESCAPED_BOB}, Carol are the losers", alice_announcement)
        [bob_announcement] = announcements(bob_queue)
        self.assertIn("Alice is the winner!", bob_announcement)
        self.assertIn("You, Carol are the losers", bob_announcement)
        [spectator_announcement] = announcements(spectator_queue)
        self.assertIn("Alice is the winner!", spectator_announcement)
        self.assertNotIn("You", spectator_announcement)

    def test_a_single_loser_and_several_winners(self) -> None:
        carol_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=CAROL)
        bob_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=BOB)

        self.broadcast(game_state=self.online_game, game_over=True, winners=[ALICE, BOB])

        [carol_announcement] = announcements(carol_queue)
        self.assertIn(f"Alice, {ESCAPED_BOB} are the winners!", carol_announcement)
        self.assertIn("You are the loser", carol_announcement)
        [bob_announcement] = announcements(bob_queue)
        self.assertIn("Alice, You are the winners!", bob_announcement)
        self.assertIn("Carol is the loser", bob_announcement)

    def test_hotseat_never_says_you(self) -> None:
        queue = self.broadcaster.connect_game(game_id=GameId(3), viewer_id=ALICE)
        self.broadcast(game_state=self.hotseat_game, game_over=True, winners=[ALICE])
        [announcement] = announcements(queue)
        self.assertIn("Alice is the winner!", announcement)
        self.assertNotIn("You", announcement)

    def test_no_winners_means_everyone_lost(self) -> None:
        queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)
        self.broadcast(game_state=self.online_game, game_over=True, dead_players=[ALICE, BOB, CAROL])
        [announcement] = announcements(queue)
        self.assertIn("🍦", announcement)
        self.assertIn("Everyone lost!", announcement)
        self.assertIn("The last ice cream melted!", announcement)
        self.assertNotIn("died", announcement)

    def test_dead_players_are_announced_per_viewer(self) -> None:
        bob_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=BOB)
        alice_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)

        self.broadcast(game_state=self.online_game, dead_players=[BOB, CAROL])

        [bob_announcement] = announcements(bob_queue)
        self.assertIn("🍦", bob_announcement)
        self.assertIn("You, Carol died", bob_announcement)
        self.assertIn("The last ice cream melted!", bob_announcement)
        [alice_announcement] = announcements(alice_queue)
        self.assertIn(f"{ESCAPED_BOB}, Carol died", alice_announcement)
        self.assertNotIn("<b>Bob</b>", alice_announcement)

    def test_build_announcement_texts(self) -> None:
        update = GameUpdate(game_id=GameId(1), game_state=self.online_game, game_over=False, dead_players=[CAROL], winners=[])
        self.assertEqual(
            build_announcement(update=update, viewer_id=CAROL, is_online=True),
            Announcement(emoji="🍦", title="You died", lines=["The last ice cream melted!"]),
        )
        no_event = GameUpdate(game_id=GameId(1), game_state=self.online_game)
        self.assertIsNone(build_announcement(update=no_event, viewer_id=CAROL, is_online=True))


class TestNotices(BroadcasterTest):
    def test_notices_queue_per_game_and_player_and_pop_empties_them(self) -> None:
        msgs = [
            Ack(game_id=GameId(1), player_id=ALICE),
            PlayerNotInTurn(game_id=GameId(1), player_id=ALICE, message="Not your turn"),
            PlayerNotInTurn(game_id=GameId(1), player_id=BOB, message="Bob, wait"),
            PlayerNotInTurn(game_id=GameId(2), player_id=ALICE, message="Other game"),
        ]
        self.run_without_suspending(self.broadcaster.handle_player_messages(msgs=msgs))

        self.assertEqual(self.broadcaster.pop_notices(game_id=GameId(1), player_id=ALICE), ["Not your turn"])
        self.assertEqual(self.broadcaster.pop_notices(game_id=GameId(1), player_id=ALICE), [])
        self.assertEqual(self.broadcaster.pop_notices(game_id=GameId(1), player_id=BOB), ["Bob, wait"])
        self.assertEqual(self.broadcaster.pop_notices(game_id=GameId(2), player_id=ALICE), ["Other game"])
        self.assertEqual(self.broadcaster.pop_notices(game_id=GameId(2), player_id=BOB), [])

    def test_a_bare_acknowledgement_is_not_a_notice(self) -> None:
        self.run_without_suspending(self.broadcaster.handle_player_messages(msgs=[Ack(game_id=GameId(1), player_id=ALICE)]))
        self.assertEqual(self.broadcaster.pop_notices(game_id=GameId(1), player_id=ALICE), [])


class TestConnections(BroadcasterTest):
    def test_a_disconnected_queue_receives_nothing(self) -> None:
        game_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)
        lobby_queue = self.broadcaster.connect_lobby(game_id=GameId(1))
        self.broadcaster.disconnect(queue=game_queue)
        self.broadcaster.disconnect(queue=lobby_queue)

        self.broadcast(game_state=self.online_game, game_over=True, winners=[ALICE])
        self.broadcaster.broadcast_lobby(game_id=GameId(1), event="started")

        self.assertTrue(game_queue.empty())
        self.assertTrue(lobby_queue.empty())
        self.assertEqual(self.broadcaster._game_streams, {})
        self.assertEqual(self.broadcaster._lobby_streams, {})

    def test_several_connections_for_one_viewer_each_get_their_own_events(self) -> None:
        tabs = [self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE) for _ in range(3)]
        self.broadcaster.disconnect(queue=tabs[0])

        self.broadcast(game_state=self.online_game, game_over=True, winners=[ALICE])

        self.assertTrue(tabs[0].empty())
        for queue in tabs[1:]:
            events = drain(queue)
            self.assertEqual([event.event for event in events], ["changed", "announce"])
            self.assertIn("You are the winner!", events[1].data)

    def test_lobby_events_reach_only_their_lobby(self) -> None:
        own_lobby = [self.broadcaster.connect_lobby(game_id=GameId(1)) for _ in range(2)]
        other_lobby = self.broadcaster.connect_lobby(game_id=GameId(2))
        game_queue = self.broadcaster.connect_game(game_id=GameId(1), viewer_id=ALICE)

        self.broadcaster.broadcast_lobby(game_id=GameId(1), event="changed")

        for queue in own_lobby:
            self.assertEqual(drain(queue), [SseEvent(event="changed", data="")])
        self.assertTrue(other_lobby.empty())
        self.assertTrue(game_queue.empty())
