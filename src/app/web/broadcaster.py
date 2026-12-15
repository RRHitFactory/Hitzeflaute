"""Server-Sent Events fan-out: holds one queue per open browser stream and pushes game and lobby events to them."""

import asyncio
from dataclasses import dataclass
from typing import Literal

from src.app.web.rendering import render_partial
from src.app.web.views import build_announcement, build_game_view, resolve_viewer
from src.ids import GameId, PlayerId
from src.models.game_state import Phase
from src.models.message import Ack, GameToPlayerMessage, GameUpdate


@dataclass(frozen=True)
class SseEvent:
    event: Literal["changed", "clearing", "announce", "started"]
    data: str


class Broadcaster:
    """
    Holds one queue per open browser stream, for games and for lobbies, each player's queued notices, and each game's view version.

    Every method runs on the event loop and never suspends: the engine calls the two front-end
    methods while its lock is held, so they only put onto unbounded queues. The view version
    counts a game's updates; a changed event carries it, so a page whose view already shows it
    need not fetch the view again.
    """

    def __init__(self) -> None:
        self._game_streams: dict[tuple[GameId, PlayerId | None], list[asyncio.Queue[SseEvent]]] = {}
        self._lobby_streams: dict[GameId, list[asyncio.Queue[SseEvent]]] = {}
        self._notices: dict[tuple[GameId, PlayerId], list[str]] = {}
        self._view_versions: dict[GameId, int] = {}

    async def handle_player_messages(self, msgs: list[GameToPlayerMessage]) -> None:
        # A bare acknowledgement says nothing the re-rendered view does not show.
        for msg in msgs:
            if isinstance(msg, Ack):
                continue
            self._notices.setdefault((msg.game_id, msg.player_id), []).append(msg.message)

    async def broadcast_to_players(self, game_id: GameId, message: GameUpdate) -> None:
        is_online = not message.game_state.is_hotseat
        view_version = self.view_version(game_id=game_id) + 1
        self._view_versions[game_id] = view_version
        for (stream_game_id, viewer_id), queues in self._game_streams.items():
            if stream_game_id != game_id:
                continue
            events = [clearing_event(update=message, viewer_id=viewer_id) if message.game_state.phase == Phase.DA_AUCTION else SseEvent(event="changed", data=str(view_version))]
            announcement = build_announcement(update=message, viewer_id=viewer_id, is_online=is_online)
            if announcement is not None:
                events.append(SseEvent(event="announce", data=render_partial(name="_announcement.html", announcement=announcement)))
            for queue in queues:
                for event in events:
                    queue.put_nowait(event)

    def connect_game(self, game_id: GameId, viewer_id: PlayerId | None) -> asyncio.Queue[SseEvent]:
        queue: asyncio.Queue[SseEvent] = asyncio.Queue()
        self._game_streams.setdefault((game_id, viewer_id), []).append(queue)
        return queue

    def connect_lobby(self, game_id: GameId) -> asyncio.Queue[SseEvent]:
        queue: asyncio.Queue[SseEvent] = asyncio.Queue()
        self._lobby_streams.setdefault(game_id, []).append(queue)
        return queue

    def disconnect(self, queue: asyncio.Queue[SseEvent]) -> None:
        self._game_streams = without_queue(streams=self._game_streams, queue=queue)
        self._lobby_streams = without_queue(streams=self._lobby_streams, queue=queue)

    def broadcast_lobby(self, game_id: GameId, event: Literal["changed", "started"]) -> None:
        for queue in self._lobby_streams.get(game_id, []):
            queue.put_nowait(SseEvent(event=event, data=""))

    def pop_notices(self, game_id: GameId, player_id: PlayerId) -> list[str]:
        return self._notices.pop((game_id, player_id), [])

    def view_version(self, game_id: GameId) -> int:
        return self._view_versions.get(game_id, 0)


def clearing_event(update: GameUpdate, viewer_id: PlayerId | None) -> SseEvent:
    # The repo never holds the auction state, so a re-fetch of the view could not show the spinner: the controls come with the event.
    viewer = resolve_viewer(game_state=update.game_state, cookie_player_id=viewer_id)
    view = build_game_view(game_state=update.game_state, viewer=viewer, notices=[])
    return SseEvent(event="clearing", data=render_partial(name="_controls.html", view=view))


def without_queue[Key](streams: dict[Key, list[asyncio.Queue[SseEvent]]], queue: asyncio.Queue[SseEvent]) -> dict[Key, list[asyncio.Queue[SseEvent]]]:
    remaining = {key: [kept for kept in queues if kept is not queue] for key, queues in streams.items()}
    return {key: queues for key, queues in remaining.items() if queues}
