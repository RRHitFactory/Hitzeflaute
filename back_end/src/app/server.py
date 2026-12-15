"""
FastAPI server for PowerFlowGame that bridges React frontend and Python backend.
Combines REST endpoints for serving the React app and managing games,
with WebSocket connections for real-time message communication.
"""

import socket

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from src.app.game_manager import FrontEndMessageHandler, GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.game_ws_manager import GameWebSocketConnectionManager
from src.app.lobby_manager import LobbyManager
from src.app.lobby_ws_manager import LobbyWebSocketConnectionManager
from src.app.routes.game import get_game_rest_router, get_game_ws_router
from src.app.routes.lobby import get_lobby_rest_router, get_lobby_ws_router
from src.app.web.broadcaster import Broadcaster
from src.app.web.rendering import STATIC_DIR
from src.app.web.routes import get_web_router
from src.engine.engine import Engine
from src.ids import GameId
from src.models.message import GameToPlayerMessage, GameUpdate


def get_local_ip():
    """Get the local network IP address"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


class FanOutFrontEnd:
    """Passes every engine reply and game update to each front end in turn, so the websocket and the web front ends both see them."""

    def __init__(self, handlers: list[FrontEndMessageHandler]) -> None:
        self.handlers = handlers

    async def handle_player_messages(self, msgs: list[GameToPlayerMessage]) -> None:
        for handler in self.handlers:
            await handler.handle_player_messages(msgs=msgs)

    async def broadcast_to_players(self, game_id: GameId, message: GameUpdate) -> None:
        for handler in self.handlers:
            await handler.broadcast_to_players(game_id=game_id, message=message)


# Initialize FastAPI app
app = FastAPI(
    title="PowerFlowGame Server",
    description="Server for PowerFlowGame with REST API and WebSocket support",
    version="1.0.0",
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost",
        "http://127.0.0.1",
        "capacitor://localhost",
        f"http://{get_local_ip()}:8000",
        f"http://{get_local_ip()}:3000",
        "*",
    ],  # React dev server + mobile origins + local network IP
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize connection manager and components

game_repo = FileGameStateRepo()
game_ws_manager = GameWebSocketConnectionManager()
web_broadcaster = Broadcaster()
game_manager = GameManager(game_repo=game_repo, game_engine=Engine(), front_end=FanOutFrontEnd(handlers=[web_broadcaster, game_ws_manager]))

lobby_ws_manager = LobbyWebSocketConnectionManager()
lobby_manager = LobbyManager(game_manager=game_manager)

# Mount routes
lobby_rest_router = get_lobby_rest_router(
    game_manager=game_manager,
    lobby_manager=lobby_manager,
    lobby_ws_manager=lobby_ws_manager,
)
lobby_ws_router = get_lobby_ws_router(lobby_ws_manager=lobby_ws_manager)
game_ws_router = get_game_ws_router(ws_connection_manager=game_ws_manager, game_manager=game_manager)
game_rest_router = get_game_rest_router(game_repo=game_repo)

app.include_router(lobby_rest_router)
app.include_router(lobby_ws_router)
app.include_router(game_ws_router)
app.include_router(game_rest_router)


# Server-rendered web front end
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(get_web_router(game_manager=game_manager, lobby_manager=lobby_manager, game_repo=game_repo, broadcaster=web_broadcaster))


# Health check endpoint
@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "message": "PowerFlowGame server is running",
        "active_games": len(game_repo.list_games()),
        "active_connections": sum(len(players) for players in game_ws_manager.active_connections.values()),
    }


# Development server runner
def run_server(host: str = "0.0.0.0", port: int = 8000, reload: bool = True):
    """Run the FastAPI server"""
    uvicorn.run("src.app.server:app", host=host, port=port, reload=reload, log_level="info")


if __name__ == "__main__":
    run_server()
