from src.app.game_manager import GameManager
from src.ids import GameId, PlayerId
from src.models.server_models import Lobby, LobbyPlayer


class LobbyManager:
    def __init__(self, game_manager: GameManager) -> None:
        self._game_manager = game_manager
        self._lobbies: dict[GameId, Lobby] = {}

    def create_lobby(self) -> GameId:
        """Create a new lobby and return its game ID"""
        game_id = self._game_manager.game_repo.reserve_game_id()
        lobby = Lobby(game_id=game_id)
        self._lobbies[game_id] = lobby
        return game_id

    def get_lobby(self, game_id: GameId) -> Lobby | None:
        """Get a lobby by game ID"""
        return self._lobbies.get(game_id)

    def join_refusal(self, game_id: GameId, player_name: str) -> str | None:
        """Why a new player of this name cannot join the lobby, or None when they can."""
        lobby = self.get_lobby(game_id)
        if lobby is None:
            return f"There is no lobby {game_id}."
        if lobby.is_full():
            return f"The lobby is full: it holds {lobby.max_players} players."
        if lobby.is_started:
            return "The game has already started."
        if player_name.lower() in [player.name.lower() for player in lobby.players.values()]:
            return f"The name {player_name} is already taken."
        return None

    def join_lobby(self, game_id: GameId, player_name: str) -> LobbyPlayer | None:
        """Join an existing lobby"""
        lobby = self.get_lobby(game_id)
        if lobby is None or self.join_refusal(game_id=game_id, player_name=player_name) is not None:
            return None
        return lobby.add_player(player_name)

    def leave_lobby(self, game_id: GameId, player_id: PlayerId) -> bool:
        """Remove a player from a lobby"""
        lobby = self.get_lobby(game_id)
        if not lobby:
            return False
        if player_id not in lobby.players:
            return False

        del lobby.players[player_id]

        # If host leaves and lobby is not started, delete the lobby
        if player_id == lobby.host_player_id and not lobby.is_started:
            self.delete_lobby(game_id)

        return True

    def delete_lobby(self, game_id: GameId) -> bool:
        """Delete a lobby"""
        if game_id in self._lobbies:
            del self._lobbies[game_id]
            return True
        return False

    def start_lobby(self, game_id: GameId) -> bool:
        """Mark a lobby as started"""
        lobby = self.get_lobby(game_id)
        if not lobby:
            return False

        lobby.is_started = True
        return True

    def list_lobbies(self) -> list[dict]:
        """List all active lobbies"""
        return [lobby.to_dict() for lobby in self._lobbies.values() if not lobby.is_started]
