"""
Lobby models for PowerFlowGame multiplayer lobby system
"""

from dataclasses import dataclass, field
from datetime import datetime

from src.ids import GameId, PlayerId

LobbyHostId = PlayerId(1)


@dataclass
class LobbyPlayer:
    player_id: PlayerId
    name: str
    joined_at: datetime = field(default_factory=datetime.now)

    @property
    def is_host(self) -> bool:
        return self.player_id == LobbyHostId

    def to_dict(self) -> dict:
        return {
            "player_id": int(self.player_id),
            "name": self.name,
            "joined_at": self.joined_at.isoformat(),
        }


@dataclass
class Lobby:
    game_id: GameId
    players: dict[PlayerId, LobbyPlayer] = field(default_factory=dict)
    created_at: datetime = field(default_factory=datetime.now)
    max_players: int = 5
    is_started: bool = False
    next_player_int_id: int = 1

    @property
    def host_player_id(self) -> PlayerId:
        return PlayerId(1)

    def add_player(self, name: str) -> LobbyPlayer:
        """Add a player to the lobby"""
        player_id = PlayerId(self.next_player_int_id)
        self.next_player_int_id += 1
        player = LobbyPlayer(player_id=player_id, name=name)
        self.players[player_id] = player
        return player

    def get_player_list(self) -> list[dict]:
        """Get list of players in the lobby"""
        return [p.to_dict() for p in self.players.values()]

    def get_player_names(self) -> list[str]:
        """Get list of player names"""
        return [p.name for p in self.players.values()]

    def is_full(self) -> bool:
        """Check if lobby is full"""
        return len(self.players) >= self.max_players

    def to_dict(self) -> dict:
        """Convert lobby to dictionary"""
        return {
            "game_id": int(self.game_id),
            "players": self.get_player_list(),
            "created_at": self.created_at.isoformat(),
            "max_players": self.max_players,
            "is_started": self.is_started,
            "player_count": len(self.players),
        }
