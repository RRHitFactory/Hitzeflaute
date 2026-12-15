"""
FastAPI server for PowerFlowGame: serves the server-rendered pages, the player actions and the SSE streams.
"""

import logging

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.rendering import STATIC_DIR
from src.app.web.routes import get_web_router
from src.engine.engine import Engine

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="PowerFlowGame Server",
    description="Server for PowerFlowGame with server-rendered pages and SSE updates",
    version="1.0.0",
)

game_repo = FileGameStateRepo()
web_broadcaster = Broadcaster()
game_manager = GameManager(game_repo=game_repo, game_engine=Engine(), front_end=web_broadcaster)
lobby_manager = LobbyManager(game_manager=game_manager)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(get_web_router(game_manager=game_manager, lobby_manager=lobby_manager, game_repo=game_repo, broadcaster=web_broadcaster))


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "message": "PowerFlowGame server is running",
        "active_games": len(game_repo.list_games()),
    }


def run_server(host: str = "0.0.0.0", port: int = 8000, reload: bool = True):
    """Run the FastAPI server"""
    uvicorn.run("src.app.server:app", host=host, port=port, reload=reload, log_level="info")


if __name__ == "__main__":
    run_server()
