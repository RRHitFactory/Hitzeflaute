import asyncio
import math
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse

from src.app.game_manager import GameManager
from src.app.game_repo.base import BaseGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.routes.logging import log_exception_with_traceback
from src.app.web.broadcaster import Broadcaster, SseEvent
from src.app.web.rendering import PROP_NAMES, TEMPLATES
from src.app.web.views import PHASE_INFO, build_bidding_table, build_game_view, resolve_viewer
from src.ids import AssetId, BusId, GameId, PlayerId, TransmissionId
from src.models.game_state import GameState, Phase
from src.models.message import ActivationUpdateRequest, BuyRequest, EndTurn, FreezerMigrationRequest, PlayerToGameMessage, UpdateBatchBidsRequest
from src.models.server_models import Lobby, LobbyHostId

SETUP_PLAYER_COUNTS = [2, 3, 4, 5]
MIN_LOBBY_PLAYERS = 2
GALLERY_COLOUR = "#ff0000"


@dataclass(frozen=True)
class SavedGame:
    game_id: GameId
    player_names: list[str]


def player_cookie_name(game_id: GameId) -> str:
    return f"pfg_player_{game_id}"


def default_player_names() -> list[str]:
    return [f"Player {i}" for i in range(1, max(SETUP_PLAYER_COUNTS) + 1)]


def list_saved_games(game_repo: BaseGameStateRepo) -> list[SavedGame]:
    saved_games = []
    for game_id in sorted(game_repo.list_games()):
        try:
            player_names = game_repo.read(game_id).players.human_player_names
        except Exception:
            # A save from an older version may not load; it is still listed, by id alone.
            player_names = []
        saved_games.append(SavedGame(game_id=game_id, player_names=player_names))
    return saved_games


def parse_id(value: str | None) -> int | None:
    """The integer an id from a cookie or a path holds, or None when it holds anything else."""
    if value is None or not (value.isascii() and value.isdigit()):
        return None
    return int(value)


def cookie_player_id(request: Request, game_id: GameId) -> PlayerId | None:
    player_id = parse_id(value=request.cookies.get(player_cookie_name(game_id=game_id)))
    return None if player_id is None else PlayerId(player_id)


class UnreadableForm(ValueError):
    """An action form whose fields do not make a message for the engine."""


class RefusedAction(ValueError):
    """An action the page refuses before it reaches the engine."""


def read_id(value: str) -> int:
    parsed_id = parse_id(value=value)
    if parsed_id is None:
        raise UnreadableForm(f"Your action could not be read: {value!r} is not an id.")
    return parsed_id


def read_choice[Choice](value: str, choices: dict[str, Choice]) -> Choice:
    if value not in choices:
        raise UnreadableForm(f"Your action could not be read: {value!r} is not one of {', '.join(choices)}.")
    return choices[value]


def read_bid_price(value: str) -> float:
    try:
        bid_price = float(value)
    except ValueError:
        bid_price = math.nan
    if not (math.isfinite(bid_price) and bid_price >= 0):
        raise UnreadableForm("A bid must be a number of at least 0.")
    return bid_price


def sse_frame(event: SseEvent) -> str:
    # Each line of the payload needs its own data: line, and an empty payload still needs one to dispatch.
    data_lines = "".join(f"data: {line}\n" for line in event.data.splitlines() or [""])
    return f"event: {event.event}\n{data_lines}\n"


async def stream_events(broadcaster: Broadcaster, connect: Callable[[], asyncio.Queue[SseEvent]]) -> AsyncIterator[str]:
    """Yields the frames of one connection's events; the queue leaves the registry when the client goes, even by cancellation."""
    queue = connect()
    try:
        while True:
            yield sse_frame(event=await queue.get())
    finally:
        broadcaster.disconnect(queue=queue)


def event_stream_response(broadcaster: Broadcaster, connect: Callable[[], asyncio.Queue[SseEvent]]) -> StreamingResponse:
    return StreamingResponse(
        content=stream_events(broadcaster=broadcaster, connect=connect),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


def get_web_router(game_manager: GameManager, lobby_manager: LobbyManager, game_repo: BaseGameStateRepo, broadcaster: Broadcaster) -> APIRouter:
    router = APIRouter()

    def render_setup(request: Request, action: str, player_count: int, player_names: list[str], error: str | None) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="setup.html",
            context={
                "action": action,
                "error": error,
                "player_count": player_count,
                "player_counts": SETUP_PLAYER_COUNTS,
                "player_names": player_names,
                "saved_games": list_saved_games(game_repo=game_repo),
            },
            status_code=200 if error is None else 400,
        )

    @router.get("/", response_class=HTMLResponse)
    def landing(request: Request) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request=request, name="landing.html")

    # Async, like every route that reads the repo: a read on a worker thread can meet the engine's write on the event loop.
    @router.get("/setup", response_class=HTMLResponse)
    async def setup(request: Request) -> HTMLResponse:
        return render_setup(request=request, action="create", player_count=min(SETUP_PLAYER_COUNTS), player_names=default_player_names(), error=None)

    @router.get("/dev/props", response_class=HTMLResponse)
    def props_gallery(request: Request) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request=request, name="dev_props.html", context={"colour": GALLERY_COLOUR, "prop_names": PROP_NAMES})

    @router.post("/setup")
    async def start_setup_game(
        request: Request,
        action: Annotated[Literal["create", "load"], Form()],
        player_count: Annotated[int, Form()] = min(SETUP_PLAYER_COUNTS),
        player_names: Annotated[list[str] | None, Form()] = None,
        game_id: Annotated[str, Form()] = "",
    ) -> Response:
        posted_names = player_names or []
        # The form is re-rendered with what was typed, padded with the defaults.
        submitted_names = (posted_names + default_player_names()[len(posted_names) :])[: max(SETUP_PLAYER_COUNTS)]
        if action == "load":
            saved_game_ids = game_repo.list_games()
            if not game_id.isdigit() or GameId(int(game_id)) not in saved_game_ids:
                return render_setup(request=request, action=action, player_count=player_count, player_names=submitted_names, error="Choose a saved game to load.")
            return RedirectResponse(url=f"/game/{int(game_id)}", status_code=303)

        if player_count not in SETUP_PLAYER_COUNTS:
            return render_setup(
                request=request,
                action=action,
                player_count=min(SETUP_PLAYER_COUNTS),
                player_names=submitted_names,
                error=f"Choose between {min(SETUP_PLAYER_COUNTS)} and {max(SETUP_PLAYER_COUNTS)} players.",
            )
        names = [name.strip() for name in posted_names[:player_count]]
        if len(names) < player_count or not all(names):
            return render_setup(request=request, action=action, player_count=player_count, player_names=submitted_names, error="Every player needs a name.")
        new_game_id = GameManager.new_game(game_repo=game_repo, player_names=names, turn_type="hotseat")
        return RedirectResponse(url=f"/game/{new_game_id}", status_code=303)

    def read_game(game_id: str) -> GameState | None:
        known_game_id = parse_id(value=game_id)
        if known_game_id is None or GameId(known_game_id) not in game_repo.list_games():
            return None
        return game_repo.read(GameId(known_game_id))

    def not_found(request: Request) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request=request, name="not_found.html", status_code=status.HTTP_404_NOT_FOUND)

    def view_response(request: Request, game_state: GameState, refusals: list[str]) -> HTMLResponse:
        """The view for the request's viewer, carrying the refusals of this request and the notices queued for the viewer, which are shown once."""
        viewer = resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id(request=request, game_id=game_state.game_id))
        queued_notices = [] if viewer.player_id is None else broadcaster.pop_notices(game_id=game_state.game_id, player_id=viewer.player_id)
        notices = refusals + queued_notices
        view = build_game_view(game_state=game_state, viewer=viewer, notices=notices)
        context = {"phase_info": PHASE_INFO[view.phase], "view": view, "view_version": broadcaster.view_version(game_id=game_state.game_id)}
        return TEMPLATES.TemplateResponse(request=request, name="_view.html", context=context)

    @router.get("/game/{game_id}", response_class=HTMLResponse)
    async def game_page(request: Request, game_id: str) -> HTMLResponse:
        game_state = read_game(game_id=game_id)
        if game_state is None:
            return not_found(request=request)
        return TEMPLATES.TemplateResponse(request=request, name="game.html", context={"game_id": game_state.game_id})

    @router.get("/game/{game_id}/view", response_class=HTMLResponse)
    async def game_view(request: Request, game_id: str) -> HTMLResponse:
        game_state = read_game(game_id=game_id)
        if game_state is None:
            return not_found(request=request)
        return view_response(request=request, game_state=game_state, refusals=[])

    async def act(request: Request, game_id: str, build_message: Callable[[GameState, PlayerId], PlayerToGameMessage]) -> HTMLResponse:
        """Sends the actor's message to the engine and answers with the view after it, refusals and errors in the banner."""
        game_state = read_game(game_id=game_id)
        if game_state is None:
            return not_found(request=request)
        actor_id = resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id(request=request, game_id=game_state.game_id)).player_id
        if actor_id is None:
            return view_response(request=request, game_state=game_state, refusals=["Only a player of this game can act in it."])
        try:
            message = build_message(game_state, actor_id)
        except (UnreadableForm, RefusedAction) as error:
            return view_response(request=request, game_state=game_state, refusals=[str(error)])

        try:
            await game_manager.handle_player_message(game_id=game_state.game_id, msg=message)
        except Exception as error:
            log_exception_with_traceback(error_message=f"{type(message).__name__} from player {actor_id} failed in game {game_state.game_id}", exception=error)
            refusals = [f"Your action failed: {error}"]
        else:
            refusals = []
        return view_response(request=request, game_state=game_repo.read(game_state.game_id), refusals=refusals)

    @router.post("/game/{game_id}/buy", response_class=HTMLResponse)
    async def buy(request: Request, game_id: str, purchase_type: Annotated[str, Form()] = "", purchase_id: Annotated[str, Form()] = "") -> HTMLResponse:
        def build_message(game_state: GameState, player_id: PlayerId) -> BuyRequest[AssetId | TransmissionId]:
            id_type = read_choice(value=purchase_type, choices={"asset": AssetId, "transmission": TransmissionId})
            return BuyRequest(game_id=game_state.game_id, player_id=player_id, purchase_id=id_type(read_id(value=purchase_id)))

        return await act(request=request, game_id=game_id, build_message=build_message)

    @router.post("/game/{game_id}/activation", response_class=HTMLResponse)
    async def activation(request: Request, game_id: str, kind: Annotated[str, Form()] = "", id: Annotated[str, Form()] = "", active: Annotated[str, Form()] = "") -> HTMLResponse:
        def build_message(game_state: GameState, player_id: PlayerId) -> ActivationUpdateRequest:
            item_kind = read_choice(value=kind, choices={"asset": "asset", "line": "line"})
            item_id = read_id(value=id)
            is_active = read_choice(value=active, choices={"true": True, "false": False})
            asset_activation = {AssetId(item_id): is_active} if item_kind == "asset" else {}
            line_activation = {TransmissionId(item_id): is_active} if item_kind == "line" else {}
            return ActivationUpdateRequest(
                game_id=game_state.game_id,
                player_id=player_id,
                line_activation=MappingProxyType(line_activation),
                asset_activation=MappingProxyType(asset_activation),
            )

        return await act(request=request, game_id=game_id, build_message=build_message)

    @router.post("/game/{game_id}/bid", response_class=HTMLResponse)
    async def bid(request: Request, game_id: str, asset_id: Annotated[str, Form()] = "", bid_price: Annotated[str, Form()] = "") -> HTMLResponse:
        def build_message(game_state: GameState, player_id: PlayerId) -> UpdateBatchBidsRequest:
            bids = {AssetId(read_id(value=asset_id)): read_bid_price(value=bid_price)}
            return UpdateBatchBidsRequest(game_id=game_state.game_id, player_id=player_id, bids=MappingProxyType(bids))

        return await act(request=request, game_id=game_id, build_message=build_message)

    @router.post("/game/{game_id}/end_turn", response_class=HTMLResponse)
    async def end_turn(request: Request, game_id: str) -> HTMLResponse:
        def build_message(game_state: GameState, player_id: PlayerId) -> EndTurn:
            # Bids are checked against the player's money only when they end their turn, so the warning never shows while bids change.
            if game_state.phase == Phase.BIDDING and build_bidding_table(game_state=game_state, player_id=player_id).over_budget:
                raise RefusedAction("Your total bid cost exceeds your available money. Lower your bids before you end your turn.")
            return EndTurn(game_id=game_state.game_id, player_id=player_id)

        return await act(request=request, game_id=game_id, build_message=build_message)

    @router.post("/game/{game_id}/migrate", response_class=HTMLResponse)
    async def migrate(request: Request, game_id: str, bus: Annotated[str, Form()] = "") -> HTMLResponse:
        def build_message(game_state: GameState, player_id: PlayerId) -> FreezerMigrationRequest:
            return FreezerMigrationRequest(game_id=game_state.game_id, player_id=player_id, asset_id=None, bus=BusId(read_id(value=bus)))

        return await act(request=request, game_id=game_id, build_message=build_message)

    def read_lobby(game_id: str) -> Lobby | None:
        known_game_id = parse_id(value=game_id)
        return None if known_game_id is None else lobby_manager.get_lobby(game_id=GameId(known_game_id))

    def lobby_member_id(request: Request, lobby: Lobby) -> PlayerId | None:
        player_id = cookie_player_id(request=request, game_id=lobby.game_id)
        return player_id if player_id in lobby.players else None

    def lobby_players_context(request: Request, lobby: Lobby) -> dict[str, object]:
        viewer_id = lobby_member_id(request=request, lobby=lobby)
        return {"can_start": viewer_id == LobbyHostId and len(lobby.players) >= MIN_LOBBY_PLAYERS, "lobby": lobby, "viewer_id": viewer_id}

    def render_lobby(request: Request, lobby: Lobby, error: str | None) -> HTMLResponse:
        context = lobby_players_context(request=request, lobby=lobby)
        share_link = f"{str(request.base_url).rstrip('/')}/lobby/{lobby.game_id}"
        return TEMPLATES.TemplateResponse(
            request=request,
            name="lobby.html",
            context={**context, "error": error, "host_id": LobbyHostId, "share_link": share_link},
            status_code=200 if error is None else 400,
        )

    def started_game_id(game_id: str) -> GameId | None:
        """The game a lobby that no longer exists started, if there is one."""
        known_game_id = parse_id(value=game_id)
        if known_game_id is None or GameId(known_game_id) not in game_repo.list_games():
            return None
        return GameId(known_game_id)

    @router.post("/lobby")
    async def create_lobby() -> RedirectResponse:
        return RedirectResponse(url=f"/lobby/{lobby_manager.create_lobby()}", status_code=303)

    @router.get("/lobby/{game_id}", response_class=HTMLResponse)
    async def lobby_page(request: Request, game_id: str) -> Response:
        lobby = read_lobby(game_id=game_id)
        if lobby is not None:
            return render_lobby(request=request, lobby=lobby, error=None)
        game_started = started_game_id(game_id=game_id)
        if game_started is None:
            return not_found(request=request)
        return RedirectResponse(url=f"/game/{game_started}", status_code=303)

    @router.get("/lobby/{game_id}/players", response_class=HTMLResponse)
    async def lobby_players(request: Request, game_id: str) -> Response:
        lobby = read_lobby(game_id=game_id)
        if lobby is not None:
            return TEMPLATES.TemplateResponse(request=request, name="_lobby_players.html", context=lobby_players_context(request=request, lobby=lobby))
        game_started = started_game_id(game_id=game_id)
        if game_started is None:
            return not_found(request=request)
        # htmx fetches this fragment, and follows HX-Redirect with a full page load.
        return Response(headers={"HX-Redirect": f"/game/{game_started}"})

    # Async, like every route that broadcasts: the lobby queues belong to the event loop.
    @router.post("/lobby/{game_id}/join", response_class=HTMLResponse)
    async def join_lobby(request: Request, game_id: str, player_name: Annotated[str, Form()] = "") -> Response:
        lobby = read_lobby(game_id=game_id)
        if lobby is None:
            return not_found(request=request)
        name = player_name.strip()
        player = next((returning_player for returning_player in lobby.players.values() if returning_player.name == name), None)
        if player is None and name:
            player = lobby_manager.join_lobby(game_id=lobby.game_id, player_name=name)
        if player is None:
            refusal = lobby_manager.join_refusal(game_id=lobby.game_id, player_name=name) if name else "Enter a name to join."
            return render_lobby(request=request, lobby=lobby, error=refusal or "You could not join the lobby.")
        broadcaster.broadcast_lobby(game_id=lobby.game_id, event="changed")
        response = RedirectResponse(url=f"/lobby/{lobby.game_id}", status_code=303)
        response.set_cookie(key=player_cookie_name(game_id=lobby.game_id), value=str(player.player_id), httponly=True, samesite="lax")
        return response

    @router.post("/lobby/{game_id}/start", response_class=HTMLResponse)
    async def start_lobby(request: Request, game_id: str) -> Response:
        lobby = read_lobby(game_id=game_id)
        if lobby is None:
            game_started = started_game_id(game_id=game_id)
            return not_found(request=request) if game_started is None else RedirectResponse(url=f"/game/{game_started}", status_code=303)
        if lobby_member_id(request=request, lobby=lobby) != LobbyHostId:
            return render_lobby(request=request, lobby=lobby, error="Only the host can start the game.")
        if len(lobby.players) < MIN_LOBBY_PLAYERS:
            return render_lobby(request=request, lobby=lobby, error=f"Need at least {MIN_LOBBY_PLAYERS} players to start.")
        lobby_manager.start_lobby(game_id=lobby.game_id)
        GameManager.new_game(game_repo=game_repo, player_names=lobby.get_player_names(), turn_type="online", game_id=lobby.game_id)
        broadcaster.broadcast_lobby(game_id=lobby.game_id, event="started")
        lobby_manager.delete_lobby(game_id=lobby.game_id)
        return RedirectResponse(url=f"/game/{lobby.game_id}", status_code=303)

    @router.get("/sse/game/{game_id}")
    async def game_stream(request: Request, game_id: int) -> StreamingResponse:
        known_game_id = GameId(game_id)
        if known_game_id not in game_repo.list_games():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No game {game_id}")
        game_state = game_repo.read(known_game_id)
        viewer_id = resolve_viewer(game_state=game_state, cookie_player_id=cookie_player_id(request=request, game_id=known_game_id)).player_id
        return event_stream_response(broadcaster=broadcaster, connect=lambda: broadcaster.connect_game(game_id=known_game_id, viewer_id=viewer_id))

    @router.get("/sse/lobby/{game_id}")
    async def lobby_stream(game_id: int) -> StreamingResponse:
        known_game_id = GameId(game_id)
        if lobby_manager.get_lobby(game_id=known_game_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No lobby {game_id}")
        return event_stream_response(broadcaster=broadcaster, connect=lambda: broadcaster.connect_lobby(game_id=known_game_id))

    return router
