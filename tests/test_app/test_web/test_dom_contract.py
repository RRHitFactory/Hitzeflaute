import tempfile
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.routes import get_web_router
from src.engine.engine import Engine
from src.models.game_state import GameState, Phase
from tests.base_test import BaseTest
from tests.test_app.test_web.test_pages import SilentFrontEnd
from tests.test_app.test_web.test_view_grid import ALICE, BOB, make_game_state

STATIC_DIR = Path(__file__).parents[3] / "src" / "app" / "web" / "static"
APP_SCRIPT = "/static/app.js"

# Every id, attribute, class and event the templates and app.js agree on.
CONTRACT_HOOKS = [
    "game-shell",
    "game-view",
    "view-normal",
    "view-market",
    "data-view-mode",
    "view-toggle",
    "connection-dot",
    "htmx:sseOpen",
    "htmx:sseError",
    "grid-scroll",
    "info-panel",
    "data-info",
    "info-",
    "data-popover",
    "popover-",
    "data-popover-close",
    "data-migration-bus",
    "data-migration-arrow",
    "bid_price",
    "data-bid-asset",
    "data-bid-form",
    "sse:changed",
    "view-version",
    "data-version",
    "confirm-dialog",
    "data-confirm-question",
    "htmx:confirm",
]


def select_tag(soup: BeautifulSoup | Tag, selector: str) -> Tag:
    tag = soup.select_one(selector)
    assert tag is not None, f"Nothing matches {selector}"
    return tag


class TestDomContract(BaseTest):
    def setUp(self) -> None:
        self.cache_dir = tempfile.TemporaryDirectory()
        self.game_repo = FileGameStateRepo(cache_dir=Path(self.cache_dir.name))
        game_manager = GameManager(game_repo=self.game_repo, game_engine=Engine(), front_end=SilentFrontEnd())
        app = FastAPI()
        app.include_router(get_web_router(game_manager=game_manager, lobby_manager=LobbyManager(game_manager=game_manager), game_repo=self.game_repo, broadcaster=Broadcaster()))
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.cache_dir.cleanup()

    def get_page(self, game_state: GameState, path: str) -> BeautifulSoup:
        self.game_repo.delete(game_id=game_state.game_id)
        self.game_repo.create(game=game_state)
        response = self.client.get(f"/game/{game_state.game_id}{path}")
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.text, "html.parser")

    def get_shell(self) -> BeautifulSoup:
        return self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), path="")

    def test_the_view_is_swapped_inside_the_shell_on_load_and_on_change(self) -> None:
        shell = select_tag(self.get_shell(), "#game-shell")
        game_view = select_tag(shell, "#game-view")
        self.assertEqual(game_view["hx-get"], "/game/1/view")
        self.assertEqual(game_view["hx-trigger"], "load, sse:changed")
        self.assertEqual(game_view["hx-swap"], "innerHTML")
        self.assertEqual(game_view.contents, [])

    def test_the_shell_holds_the_stream_and_its_targets(self) -> None:
        shell = select_tag(self.get_shell(), "#game-shell")
        self.assertEqual(shell["hx-ext"], "sse")
        self.assertEqual(shell["sse-connect"], "/sse/game/1")
        self.assertEqual(select_tag(shell, "#announcement-slot")["sse-swap"], "announce")
        self.assertFalse(select_tag(shell, "#connection-dot").has_attr("data-state"))
        self.assertIsNotNone(shell.select_one("#game-status"))
        self.assertIsNotNone(shell.select_one("#notice-banner"))

    def test_the_shell_swaps_the_clearing_spinner_into_the_controls(self) -> None:
        clearing_slot = select_tag(select_tag(self.get_shell(), "#game-shell"), "[sse-swap=clearing]")
        self.assertIsNone(clearing_slot.find_parent(id="game-view"))
        self.assertEqual(clearing_slot["hx-target"], "#controls")
        self.assertEqual(clearing_slot["hx-swap"], "innerHTML")
        view = self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), path="/view")
        self.assertEqual(select_tag(view, "#controls > [data-controls]")["data-controls"], "your-turn")

    def test_only_the_last_bidder_end_turn_shows_the_clearing_spinner_in_flight(self) -> None:
        # Hotseat players bid in player order: (player having the turn, whether this End Turn clears the auction)
        cases = [([BOB], True), ([ALICE], False)]
        for having_turn, clears_auction in cases:
            with self.subTest(having_turn=having_turn):
                view = self.get_page(game_state=make_game_state(phase=Phase.BIDDING, having_turn=having_turn), path="/view")
                end_turn_form = select_tag(view, "form:has(#end-turn)")
                indicator = view.select_one("#controls > .clearing-indicator[data-controls=auction]")
                self.assertEqual(indicator is not None, clears_auction)
                self.assertEqual(end_turn_form.get("hx-indicator"), "#controls" if clears_auction else None)
                self.assertEqual(end_turn_form.get("hx-disabled-elt"), "#end-turn, [data-bid-asset]" if clears_auction else None)
        construction_view = self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), path="/view")
        self.assertIsNone(construction_view.select_one(".clearing-indicator"))

    def test_the_shell_starts_in_normal_view_with_a_hidden_toggle_outside_the_view(self) -> None:
        shell = select_tag(self.get_shell(), "#game-shell")
        self.assertIn("view-normal", shell["class"])
        self.assertNotIn("view-market", shell["class"])
        toggle = select_tag(shell, "#view-toggle")
        self.assertTrue(toggle.has_attr("hidden"))
        self.assertIsNone(toggle.find_parent(id="game-view"))
        self.assertIsNone(toggle.find_parent("header"))
        self.assertEqual(toggle.find_next_sibling()["id"], "game-view")
        pressed = {str(button["data-view-mode"]): button["aria-pressed"] for button in toggle.select("button[data-view-mode]")}
        self.assertEqual(pressed, {"normal": "true", "market": "false"})

    def test_the_shell_holds_the_confirm_dialog_outside_the_view(self) -> None:
        dialog = select_tag(select_tag(self.get_shell(), "#game-shell"), "dialog#confirm-dialog")
        self.assertIsNone(dialog.find_parent(id="game-view"))
        self.assertEqual(select_tag(dialog, "[data-confirm-question]").contents, [])
        form = select_tag(dialog, "form")
        self.assertEqual(form["method"], "dialog")
        self.assertEqual([str(button["value"]) for button in form.select("button[type=submit]")], ["cancel", "confirm"])

    def test_the_shell_loads_the_app_script_after_htmx(self) -> None:
        soup = self.get_shell()
        sources = [str(script["src"]) for script in soup.select("script[src]")]
        self.assertEqual(sources[-1], APP_SCRIPT)
        self.assertTrue(select_tag(soup, f'script[src="{APP_SCRIPT}"]').has_attr("defer"))

    def test_the_view_holds_the_scroll_box_and_the_empty_hidden_info_panel(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), path="/view")
        self.assertIsNotNone(view.select_one("#grid-scroll svg"))
        info_panel = select_tag(view, "#info-panel")
        self.assertTrue(info_panel.has_attr("hidden"))
        self.assertEqual(info_panel.contents, [])

    def test_every_hover_key_has_its_info_template(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), path="/view")
        keys = [str(item["data-info"]) for item in view.select("[data-info]")]
        self.assertTrue(keys)
        for key in keys:
            with self.subTest(key=key):
                self.assertEqual(select_tag(view, f'template[id="info-{key}"]').name, "template")

    def test_every_popover_trigger_has_one_hidden_market_only_popover_with_a_close_button(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), path="/view")
        popover_ids = [str(trigger["data-popover"]) for trigger in view.select("[data-popover]")]
        self.assertTrue(popover_ids)
        self.assertEqual(len(popover_ids), len(set(popover_ids)))
        for popover_id in popover_ids:
            with self.subTest(popover_id=popover_id):
                popover = select_tag(view, f'div[id="popover-{popover_id}"]')
                self.assertIn("market-only", popover["class"])
                self.assertTrue(popover.has_attr("hidden"))
                self.assertEqual(select_tag(popover, "[data-popover-close]").name, "button")
        self.assertEqual(len(view.select('div[id^="popover-"]')), len(popover_ids))

    def test_without_market_results_the_view_has_no_popover_triggers(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE], with_market_result=False), path="/view")
        self.assertEqual(view.select("[data-popover]"), [])

    def test_every_migration_target_has_its_hidden_arrow(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.MIGRATION, having_turn=[BOB]), path="/view")
        bus_ids = [str(target["data-migration-bus"]) for target in view.select("[data-migration-bus]")]
        self.assertTrue(bus_ids)
        for bus_id in bus_ids:
            with self.subTest(bus_id=bus_id):
                arrows = view.select(f'path[data-migration-arrow="{bus_id}"]')
                self.assertEqual(len(arrows), 1)
                self.assertTrue(arrows[0].has_attr("hidden"))

    def test_every_bid_input_posts_its_form_on_change(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.BIDDING, having_turn=[ALICE]), path="/view")
        bid_inputs = view.select("input[name=bid_price]")
        self.assertTrue(bid_inputs)
        for bid_input in bid_inputs:
            form = bid_input.find_parent("form")
            assert form is not None
            self.assertEqual(form["hx-post"], "/game/1/bid")
            self.assertEqual(form["hx-trigger"], "change")
            # Enter posts through the change trigger; app.js stops the native submit of these forms.
            self.assertTrue(form.has_attr("data-bid-form"))

    def test_every_bid_input_names_its_form_asset_so_focus_survives_a_swap(self) -> None:
        view = self.get_page(game_state=make_game_state(phase=Phase.BIDDING, having_turn=[ALICE]), path="/view")
        bid_inputs = view.select("input[name=bid_price]")
        self.assertTrue(bid_inputs)
        asset_ids = []
        for bid_input in bid_inputs:
            form = bid_input.find_parent("form")
            assert form is not None
            asset_id = select_tag(form, "input[name=asset_id]")["value"]
            self.assertEqual(bid_input.get("data-bid-asset"), asset_id)
            asset_ids.append(asset_id)
        self.assertEqual(len(asset_ids), len(set(asset_ids)))


class TestAppScriptServed(BaseTest):
    def setUp(self) -> None:
        from src.app.server import app

        self.client = TestClient(app)

    def test_app_script_is_served_as_javascript(self) -> None:
        response = self.client.get(APP_SCRIPT)
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])

    def test_app_script_names_every_hook_of_the_contract(self) -> None:
        script = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        for hook in CONTRACT_HOOKS:
            with self.subTest(hook=hook):
                self.assertIn(hook, script)

    def test_stylesheet_hides_by_view_mode(self) -> None:
        stylesheet = self.client.get("/static/app.css").text
        self.assertIn("#game-shell.view-market .normal-only", stylesheet)
        self.assertIn("#controls.htmx-request .clearing-indicator", stylesheet)
        self.assertIn("aria-pressed", stylesheet)
        self.assertIn("[data-toggle].htmx-request", stylesheet)
