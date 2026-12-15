import json
import tempfile
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

import pandas as pd
from bs4 import BeautifulSoup, Tag
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.app.game_manager import GameManager
from src.app.game_repo.file_game_repo import FileGameStateRepo
from src.app.lobby_manager import LobbyManager
from src.app.web.broadcaster import Broadcaster
from src.app.web.rendering import render_partial
from src.app.web.routes import get_web_router
from src.app.web.views import Viewer, build_game_view, build_grid
from src.engine.engine import Engine
from src.ids import AssetId, BusId, GameId, PlayerId, TransmissionId
from src.models.assets import AssetInfo, AssetRepo, AssetType
from src.models.buses import Bus, BusRepo
from src.models.colors import Color
from src.models.game_settings import GameSettings, TurnType
from src.models.game_state import GameState, Phase
from src.models.market_coupling_result import MarketCouplingResult
from src.models.pending_state import PendingState
from src.models.player import Player, PlayerRepo
from src.models.transmission import TransmissionInfo, TransmissionRepo
from tests.base_test import BaseTest
from tests.test_app.test_web.test_pages import SilentFrontEnd
from tests.utils.game_state_maker import GameStateMaker

ALICE = PlayerId(1)
BOB = PlayerId(2)
NPC = PlayerId.get_npc()

WEST_BUS = BusId(0)  # Alice's assets; room for more
EAST_BUS = BusId(1)  # full
MIDDLE_BUS = BusId(2)  # Bob's freezer

ALICE_GENERATOR = AssetId(10)
ALICE_LOAD = AssetId(11)  # stored inactive
ALICE_FREEZER = AssetId(12)
BOB_GENERATOR = AssetId(20)
BOB_LOAD = AssetId(21)  # forced inactive: Bob's money is negative
BOB_FREEZER = AssetId(22)
NPC_CHEAP = AssetId(30)  # for sale at 50: Alice can afford it
NPC_DEAR = AssetId(31)  # for sale at 500, no drawing for its technology
NPC_NOT_FOR_SALE = AssetId(32)
NPC_FREE = AssetId(33)  # for sale with no minimum price

ALICE_LINE = TransmissionId(1)  # closed, the largest flow
ALICE_OPEN_LINE = TransmissionId(2)  # open, flowing backwards
NPC_LINE = TransmissionId(3)  # for sale at 40, a flow under the arrow threshold
BOB_LINK = TransmissionId(4)  # DC, no flow

BUS_PRICES = {WEST_BUS: 20.0, EAST_BUS: 30.0, MIDDLE_BUS: 25.0}
LINE_FLOWS = {ALICE_LINE: 100.0, ALICE_OPEN_LINE: -50.0, NPC_LINE: 5.0, BOB_LINK: 0.0}

ALICE_COLOUR = "#3366CC"
ALICE_COLOUR_HALF = "#193366"
BUY_GREEN = "#22c55e"
BUY_GREY = "#9ca3af"


def make_asset(
    asset_id: AssetId,
    owner: PlayerId,
    bus: BusId,
    asset_type: AssetType = AssetType.GENERATOR,
    technology: str = "wind",
    bid: float = 10.0,
    is_freezer: bool = False,
    health: int = 3,
    is_active: bool = True,
    is_for_sale: bool = False,
    price: float = 0.0,
) -> AssetInfo:
    return AssetInfo(
        id=asset_id,
        owner_player=owner,
        asset_type=asset_type,
        bus=bus,
        power_expected=10.0,
        power_std=0.0,
        is_for_sale=is_for_sale,
        minimum_acquisition_price=price,
        marginal_cost=15.0,
        bid_price=bid,
        is_freezer=is_freezer,
        health=health,
        is_active=is_active,
        technology=technology,
    )


def make_assets() -> AssetRepo:
    return AssetRepo(
        [
            make_asset(asset_id=ALICE_GENERATOR, owner=ALICE, bus=WEST_BUS, bid=20.0),
            make_asset(asset_id=ALICE_LOAD, owner=ALICE, bus=WEST_BUS, asset_type=AssetType.LOAD, technology="residential", bid=15.0, is_active=False),
            make_asset(asset_id=ALICE_FREEZER, owner=ALICE, bus=WEST_BUS, asset_type=AssetType.LOAD, technology="freezer", bid=60.0, is_freezer=True, health=5),
            make_asset(asset_id=BOB_GENERATOR, owner=BOB, bus=EAST_BUS, technology="coal", bid=40.0),
            make_asset(asset_id=BOB_LOAD, owner=BOB, bus=EAST_BUS, asset_type=AssetType.LOAD, technology="industrial", bid=35.0),
            make_asset(asset_id=BOB_FREEZER, owner=BOB, bus=MIDDLE_BUS, asset_type=AssetType.LOAD, technology="freezer", bid=60.0, is_freezer=True, health=1),
            make_asset(asset_id=NPC_CHEAP, owner=NPC, bus=MIDDLE_BUS, is_for_sale=True, price=50.0),
            make_asset(asset_id=NPC_DEAR, owner=NPC, bus=EAST_BUS, technology="steam engine", is_for_sale=True, price=500.0),
            make_asset(asset_id=NPC_NOT_FOR_SALE, owner=NPC, bus=EAST_BUS, price=50.0),
            make_asset(asset_id=NPC_FREE, owner=NPC, bus=EAST_BUS, is_for_sale=True),
        ]
    )


def make_transmission() -> TransmissionRepo:
    return TransmissionRepo(
        [
            TransmissionInfo(id=ALICE_LINE, owner_player=ALICE, bus1=WEST_BUS, bus2=EAST_BUS, reactance=1.0),
            TransmissionInfo(id=ALICE_OPEN_LINE, owner_player=ALICE, bus1=WEST_BUS, bus2=MIDDLE_BUS, reactance=1.0, is_active=False),
            TransmissionInfo(id=NPC_LINE, owner_player=NPC, bus1=EAST_BUS, bus2=MIDDLE_BUS, reactance=1.0, is_for_sale=True, minimum_acquisition_price=40.0),
            TransmissionInfo(id=BOB_LINK, owner_player=BOB, bus1=EAST_BUS, bus2=MIDDLE_BUS, reactance=1.0, line_or_link="Link"),
        ]
    )


def make_market_result(assets: AssetRepo) -> MarketCouplingResult:
    time_index = pd.Index([0], name="time")
    return MarketCouplingResult(
        bus_prices=pd.DataFrame([list(BUS_PRICES.values())], index=time_index, columns=pd.Index([int(bus_id) for bus_id in BUS_PRICES], name="Bus")),
        transmission_flows=pd.DataFrame([list(LINE_FLOWS.values())], index=time_index, columns=pd.Index([int(line_id) for line_id in LINE_FLOWS], name="Line")),
        assets_dispatch=pd.DataFrame([[5.0] * len(assets)], index=time_index, columns=pd.Index([int(asset_id) for asset_id in assets.asset_ids], name="Asset")),
        asset_locations={bus_id: assets.get_all_assets_at_bus(bus_id=bus_id).asset_ids for bus_id in BUS_PRICES},
    )


def make_game_state(
    phase: Phase,
    having_turn: list[PlayerId],
    turn_type: TurnType = "hotseat",
    with_market_result: bool = True,
    pending_state: PendingState = PendingState(),
) -> GameState:
    """Alice (money 100) and Bob (money -10, the fewest ice creams, so the losing player) on three buses."""
    players = PlayerRepo(
        [
            Player(id=ALICE, name="Alice", trigram="ALI", color=Color(ALICE_COLOUR), money=100.0, is_having_turn=ALICE in having_turn),
            Player(id=BOB, name="Bob", trigram="BOB", color=Color("#CC3333"), money=-10.0, is_having_turn=BOB in having_turn),
            Player.make_npc(),
        ]
    )
    buses = BusRepo([Bus(id=WEST_BUS, x=-30.0, y=-15.0), Bus(id=EAST_BUS, x=30.0, y=15.0), Bus(id=MIDDLE_BUS, x=0.0, y=0.0)])
    assets = make_assets()
    maker = (
        GameStateMaker()
        .add_game_id(GameId(1))
        .add_game_settings(GameSettings(turn_type=turn_type))
        .add_phase(phase)
        .add_player_repo(players)
        .add_bus_repo(buses)
        .add_asset_repo(assets)
        .add_transmission_repo(make_transmission())
    )
    if with_market_result:
        maker = maker.add_market_coupling(make_market_result(assets=assets))
    game_state = replace(maker.make(), pending_state=pending_state)
    return game_state if with_market_result else replace(game_state, market_coupling_result=None)


def alice_viewer(controls_enabled: bool = True) -> Viewer:
    return Viewer(player_id=ALICE, controls_enabled=controls_enabled, waiting_for=[])


def render_grid(game_state: GameState, viewer: Viewer) -> BeautifulSoup:
    view = build_game_view(game_state=game_state, viewer=viewer, notices=[])
    return BeautifulSoup(render_partial("_grid.html", view=view), "html.parser")


def select_tag(soup: BeautifulSoup | Tag, selector: str) -> Tag:
    tag = soup.select_one(selector)
    assert tag is not None, f"Nothing matches {selector}"
    return tag


def market_row(table: Tag, label: str) -> list[str]:
    """The cells of the transposed market table row that starts with label."""
    for row in table.select("tbody tr"):
        cells = [cell.get_text(strip=True) for cell in row.select("td")]
        if cells[0] == label:
            return cells
    raise AssertionError(f"No market row {label}")


def info_contents(soup: BeautifulSoup, key: str) -> tuple[str, dict[str, str]]:
    """The title and rows of an info template; its contents are parsed afresh, as get_text skips template strings."""
    contents = BeautifulSoup(select_tag(soup, f"template#info-{key}").decode_contents(), "html.parser")
    rows = {}
    for row in contents.select("[data-row]"):
        label, value = (cell.get_text(strip=True) for cell in row.select("span"))
        rows[label] = value
    return select_tag(contents, "h4").get_text(strip=True), rows


def ids_of(tags: list[Tag], attribute: str) -> set[str]:
    return {str(tag[attribute]) for tag in tags}


class TestBuyButtons(BaseTest):
    def test_buttons_sit_exactly_on_npc_items_for_sale_with_a_price(self) -> None:
        grid = build_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        self.assertEqual({asset.asset_id for asset in grid.assets if asset.buy is not None}, {NPC_CHEAP, NPC_DEAR})
        self.assertEqual({line.line_id for line in grid.lines if line.buy is not None}, {NPC_LINE})
        self.assertEqual({line.line_id for line in grid.lines if line.purchasable_glow}, {NPC_LINE})

    def test_no_buttons_outside_construction(self) -> None:
        grid = build_grid(game_state=make_game_state(phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE]), viewer=alice_viewer())
        self.assertFalse([asset for asset in grid.assets if asset.buy is not None])
        self.assertFalse([line for line in grid.lines if line.buy is not None or line.purchasable_glow])

    def test_affordable_buttons_are_green_and_post_the_purchase_with_a_confirmation(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        cheap = select_tag(soup, f'[data-buy="asset-{NPC_CHEAP}"]')
        self.assertEqual(select_tag(cheap, "circle")["fill"], BUY_GREEN)
        self.assertEqual(cheap["hx-post"], "/game/1/buy")
        self.assertEqual(cheap["hx-target"], "#game-view")
        self.assertEqual(json.loads(str(cheap["hx-vals"])), {"purchase_type": "asset", "purchase_id": NPC_CHEAP})
        self.assertEqual(cheap["hx-confirm"], f"Buy Gen{NPC_CHEAP} for $50?")
        self.assertIn("normal-only", cheap["class"])
        line = select_tag(soup, f'[data-buy="transmission-{NPC_LINE}"]')
        self.assertEqual(json.loads(str(line["hx-vals"])), {"purchase_type": "transmission", "purchase_id": NPC_LINE})
        self.assertEqual(line["hx-confirm"], f"Buy Line{NPC_LINE} for $40?")

    def test_unaffordable_buttons_are_grey_and_inert(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        dear = select_tag(soup, f'[data-buy="asset-{NPC_DEAR}"]')
        self.assertEqual(select_tag(dear, "circle")["fill"], BUY_GREY)
        self.assertFalse(dear.has_attr("hx-post"))

    def test_buttons_are_inert_without_controls(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[BOB], turn_type="online"), viewer=alice_viewer(controls_enabled=False))
        buttons = soup.select("[data-buy]")
        self.assertEqual(ids_of(buttons, "data-buy"), {f"asset-{NPC_CHEAP}", f"asset-{NPC_DEAR}", f"transmission-{NPC_LINE}"})
        self.assertFalse([button for button in buttons if button.has_attr("hx-post")])
        self.assertEqual(select_tag(soup, f'[data-buy="asset-{NPC_CHEAP}"] circle')["fill"], BUY_GREEN)

    def test_a_spectator_cannot_afford_anything(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE], turn_type="online"), viewer=Viewer(player_id=None, controls_enabled=False, waiting_for=[]))
        self.assertEqual({str(circle["fill"]) for circle in soup.select("[data-buy] circle")}, {BUY_GREY})


class TestToggles(BaseTest):
    def test_toggles_sit_on_the_viewer_own_eligible_assets_and_lines(self) -> None:
        grid = build_grid(game_state=make_game_state(phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE]), viewer=alice_viewer())
        self.assertEqual({asset.asset_id for asset in grid.assets if asset.toggle is not None}, {ALICE_GENERATOR, ALICE_LOAD})
        self.assertEqual({line.line_id for line in grid.lines if line.toggle is not None}, {ALICE_LINE, ALICE_OPEN_LINE})

    def test_forced_inactive_loads_get_no_toggle(self) -> None:
        bob = Viewer(player_id=BOB, controls_enabled=True, waiting_for=[])
        grid = build_grid(game_state=make_game_state(phase=Phase.SNEAKY_TRICKS, having_turn=[BOB]), viewer=bob)
        self.assertEqual({asset.asset_id for asset in grid.assets if asset.toggle is not None}, {BOB_GENERATOR})
        self.assertEqual({line.line_id for line in grid.lines if line.toggle is not None}, {BOB_LINK})

    def test_no_toggles_outside_sneaky_tricks(self) -> None:
        grid = build_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        self.assertFalse([item for item in [*grid.assets, *grid.lines] if item.toggle is not None])

    def test_a_toggle_posts_the_opposite_of_what_it_shows(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE]), viewer=alice_viewer())
        active = select_tag(soup, f'[data-toggle="asset-{ALICE_GENERATOR}"]')
        self.assertEqual(active.get_text(strip=True), "✓")
        self.assertEqual(active["hx-post"], "/game/1/activation")
        self.assertEqual(json.loads(str(active["hx-vals"])), {"kind": "asset", "id": ALICE_GENERATOR, "active": False})
        self.assertIn("normal-only", active["class"])
        inactive = select_tag(soup, f'[data-toggle="line-{ALICE_OPEN_LINE}"]')
        self.assertEqual(inactive.get_text(strip=True), "✗")
        self.assertEqual(json.loads(str(inactive["hx-vals"])), {"kind": "line", "id": ALICE_OPEN_LINE, "active": True})

    def test_toggles_are_inert_without_controls(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.SNEAKY_TRICKS, having_turn=[BOB], turn_type="online"), viewer=alice_viewer(controls_enabled=False))
        toggles = soup.select("[data-toggle]")
        self.assertEqual(len(toggles), 4)
        self.assertFalse([toggle for toggle in toggles if toggle.has_attr("hx-post")])

    def test_pending_activations_are_shown_to_their_owner_only(self) -> None:
        pending = PendingState(asset_activation=MappingProxyType({ALICE_LOAD: True}), line_activation=MappingProxyType({ALICE_OPEN_LINE: True}))
        game_state = make_game_state(phase=Phase.SNEAKY_TRICKS, having_turn=[ALICE, BOB], turn_type="online", pending_state=pending)
        alice_grid = build_grid(game_state=game_state, viewer=alice_viewer())
        bob_grid = build_grid(game_state=game_state, viewer=Viewer(player_id=BOB, controls_enabled=True, waiting_for=[]))
        alice_load = next(asset for asset in alice_grid.assets if asset.asset_id == ALICE_LOAD)
        assert alice_load.toggle is not None
        self.assertTrue(alice_load.toggle.active)
        self.assertFalse(alice_load.dimmed)
        self.assertTrue(next(asset for asset in bob_grid.assets if asset.asset_id == ALICE_LOAD).dimmed)
        self.assertIsNone(next(line for line in alice_grid.lines if line.line_id == ALICE_OPEN_LINE).open_tick)
        self.assertIsNotNone(next(line for line in bob_grid.lines if line.line_id == ALICE_OPEN_LINE).open_tick)


class TestDimming(BaseTest):
    def test_inactive_and_forced_inactive_assets_are_dimmed_at_half_brightness(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        dimmed = soup.select("[data-asset].dimmed")
        self.assertEqual(ids_of(dimmed, "data-asset"), {str(ALICE_LOAD), str(BOB_LOAD)})
        grid = build_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        colours = {asset.asset_id: asset.colour for asset in grid.assets}
        self.assertEqual(colours[ALICE_LOAD], ALICE_COLOUR_HALF)
        self.assertEqual(colours[ALICE_GENERATOR], ALICE_COLOUR)

    def test_open_lines_are_dimmed_with_a_tick(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        self.assertEqual(ids_of(soup.select("[data-line].dimmed"), "data-line"), {str(ALICE_OPEN_LINE)})
        self.assertEqual(len(soup.select("[data-open-tick]")), 1)


class TestMigration(BaseTest):
    def test_targets_are_buses_with_room_other_than_the_freezer_bus(self) -> None:
        bob = Viewer(player_id=BOB, controls_enabled=True, waiting_for=[])
        game_state = make_game_state(phase=Phase.MIGRATION, having_turn=[BOB])
        soup = render_grid(game_state=game_state, viewer=bob)
        target = select_tag(soup, "[data-migration-bus]")
        self.assertEqual(ids_of(soup.select("[data-migration-bus]"), "data-migration-bus"), {str(WEST_BUS)})
        self.assertEqual(target["hx-post"], "/game/1/migrate")
        self.assertEqual(json.loads(str(target["hx-vals"])), {"bus": WEST_BUS})
        self.assertIn("normal-only", target["class"])
        arrow = select_tag(soup, f'path[data-migration-arrow="{WEST_BUS}"]')
        self.assertTrue(arrow.has_attr("hidden"))
        self.assertEqual(len(soup.select("[data-migration-arrow]")), 1)

    def test_no_targets_for_a_viewer_who_is_not_the_losing_player(self) -> None:
        grid = build_grid(game_state=make_game_state(phase=Phase.MIGRATION, having_turn=[BOB], turn_type="online"), viewer=alice_viewer(controls_enabled=False))
        self.assertFalse([bus for bus in grid.buses if bus.migration_target])
        self.assertEqual(grid.migration_arrows, [])

    def test_no_targets_outside_migration(self) -> None:
        bob = Viewer(player_id=BOB, controls_enabled=True, waiting_for=[])
        grid = build_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[BOB]), viewer=bob)
        self.assertFalse([bus for bus in grid.buses if bus.migration_target])


class TestMarketPopovers(BaseTest):
    def setUp(self) -> None:
        self.soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())

    def test_popovers_are_hidden_market_only_with_a_close_button(self) -> None:
        for bus_id in BUS_PRICES:
            popover = select_tag(self.soup, f"#popover-bus-{bus_id}")
            self.assertTrue(popover.has_attr("hidden"))
            self.assertIn("market-only", popover["class"])
            select_tag(popover, "[data-popover-close]")
            select_tag(self.soup, f'[data-popover="bus-{bus_id}"]')
        for line_id in LINE_FLOWS:
            select_tag(self.soup, f"#popover-line-{line_id}")
            select_tag(self.soup, f'[data-popover="line-{line_id}"]')

    def test_bus_popover_marks_the_price_setting_bid_and_greys_out_of_the_money_rows(self) -> None:
        popover = select_tag(self.soup, f"#popover-bus-{WEST_BUS}")
        self.assertIn("20.00", select_tag(popover, "[data-price]").get_text())
        self.assertEqual(select_tag(popover, "[data-net-position]").get_text(strip=True), "Importing 5.0 MW")
        generation = select_tag(popover, "table[data-table=generation]")
        header = [cell.get_text(strip=True) for cell in generation.select("thead th")]
        self.assertEqual(header, ["Generator", str(ALICE_GENERATOR)])
        bid_row = market_row(table=generation, label="bid_price (€/MWh)")
        self.assertEqual(bid_row, ["bid_price (€/MWh)", "20.0*"])
        owner_row = market_row(table=generation, label="owner_player")
        self.assertEqual(owner_row, ["owner_player", "ALI"])
        load = select_tag(popover, "table[data-table=load]")
        greyed = [cell.get_text(strip=True) for cell in load.select("thead th.text-gray-300")]
        self.assertEqual(greyed, [str(ALICE_LOAD)])
        self.assertIn("* Price-setting bid", popover.get_text())

    def test_out_of_the_money_generators_are_greyed_and_npc_owners_named(self) -> None:
        popover = select_tag(self.soup, f"#popover-bus-{EAST_BUS}")
        generation = select_tag(popover, "table[data-table=generation]")
        self.assertEqual([cell.get_text(strip=True) for cell in generation.select("thead th.text-gray-300")], [str(BOB_GENERATOR)])
        self.assertIn("NPC", market_row(table=generation, label="owner_player"))
        self.assertNotIn("Price-setting bid", popover.get_text())

    def test_line_popover_shows_direction_and_a_negative_spread_red(self) -> None:
        backwards = select_tag(self.soup, f"#popover-line-{ALICE_OPEN_LINE}")
        self.assertIn("50.0 MW", select_tag(backwards, "[data-field=flow]").get_text())
        self.assertIn(f"{MIDDLE_BUS} -> {WEST_BUS}", select_tag(backwards, "[data-field=direction]").get_text())
        spread = select_tag(backwards, "[data-field=price_spread] td:last-child")
        self.assertEqual(spread.get_text(strip=True), "-5.00 €/MWh")
        self.assertIn("text-red-600", spread["class"])
        forwards = select_tag(self.soup, f"#popover-line-{ALICE_LINE}")
        self.assertNotIn("text-red-600", select_tag(forwards, "[data-field=price_spread] td:last-child")["class"])

    def test_a_line_without_flow_shows_no_direction(self) -> None:
        still = select_tag(self.soup, f"#popover-line-{BOB_LINK}")
        self.assertIsNone(still.select_one("[data-field=direction]"))
        self.assertIsNone(still.select_one("[data-field=price_spread]"))

    def test_flow_arrows_only_above_a_tenth_of_the_largest_flow(self) -> None:
        arrows = self.soup.select("[data-flow-arrow]")
        self.assertEqual(ids_of(arrows, "data-flow-arrow"), {str(ALICE_LINE), str(ALICE_OPEN_LINE)})
        self.assertFalse([arrow for arrow in arrows if "market-only" not in arrow["class"]])


class TestInfoTemplates(BaseTest):
    def test_every_info_key_has_its_template(self) -> None:
        for phase, viewer_id in [(Phase.CONSTRUCTION, ALICE), (Phase.SNEAKY_TRICKS, ALICE), (Phase.MIGRATION, BOB)]:
            soup = render_grid(game_state=make_game_state(phase=phase, having_turn=[viewer_id]), viewer=Viewer(player_id=viewer_id, controls_enabled=True, waiting_for=[]))
            keys = ids_of(soup.select("[data-info]"), "data-info")
            templates = {str(template["id"]) for template in soup.select("template[id^=info-]")}
            self.assertEqual(templates, {f"info-{key}" for key in keys})
            self.assertEqual(len(keys), len(BUS_PRICES) + len(LINE_FLOWS) + len(make_assets()))

    def test_asset_info_holds_today_fields(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        title, rows = info_contents(soup=soup, key=f"asset-{NPC_CHEAP}")
        self.assertEqual(title, f"Gen{NPC_CHEAP}")
        self.assertEqual(rows["Owner:"], "NPC")
        self.assertEqual(rows["Purchase Price:"], "$50")
        self.assertEqual(rows["Status:"], "ACTIVE")
        self.assertEqual(info_contents(soup=soup, key=f"asset-{BOB_LOAD}")[1]["Status:"], "INACTIVE (Negative Money)")

    def test_line_info_holds_today_fields(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        title, rows = info_contents(soup=soup, key=f"line-{BOB_LINK}")
        self.assertEqual(title, f"Line{BOB_LINK}")
        self.assertEqual(rows["Supply Mode:"], "DC")
        self.assertEqual(rows["Connects:"], f"Bus{EAST_BUS} - Bus{MIDDLE_BUS}")
        self.assertEqual(rows["Status:"], "CLOSED")


class TestGridLayout(BaseTest):
    def test_svg_keeps_its_view_box_and_size_in_the_scroll_box(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        svg = select_tag(soup, "#grid-scroll svg")
        self.assertEqual((svg["viewbox"], svg["width"], svg["height"]), ("-50 -50 500 350", "1500", "1200"))
        self.assertIn("h-[700px]", select_tag(soup, "#grid-scroll")["class"])
        select_tag(soup, "#info-panel")

    def test_assets_are_drawn_with_their_prop_or_the_lettered_fallback(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE]), viewer=alice_viewer())
        select_tag(soup, f'[data-asset="{ALICE_GENERATOR}"] g.wind-interactive')
        fallback = select_tag(soup, f'[data-asset="{NPC_DEAR}"] g.fallback-interactive')
        self.assertEqual(fallback.get_text(strip=True), "G")

    def test_without_a_market_result_there_are_no_popovers_or_flow_arrows(self) -> None:
        soup = render_grid(game_state=make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE], with_market_result=False), viewer=alice_viewer())
        self.assertEqual(soup.select("[data-popover]"), [])
        self.assertEqual(soup.select("[id^=popover-]"), [])
        self.assertEqual(soup.select("[data-flow-arrow]"), [])


class TestGridInTheView(BaseTest):
    def test_round_one_without_a_market_result_renders_the_grid_in_the_view(self) -> None:
        with tempfile.TemporaryDirectory() as cache_dir:
            game_repo = FileGameStateRepo(cache_dir=Path(cache_dir))
            game_manager = GameManager(game_repo=game_repo, game_engine=Engine(), front_end=SilentFrontEnd())
            app = FastAPI()
            app.include_router(get_web_router(game_manager=game_manager, lobby_manager=LobbyManager(game_manager=game_manager), game_repo=game_repo, broadcaster=Broadcaster()))
            game_state = make_game_state(phase=Phase.CONSTRUCTION, having_turn=[ALICE], with_market_result=False)
            game_repo.create(game=game_state)
            response = TestClient(app).get("/game/1/view")
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.text, "html.parser")
        self.assertEqual(len(soup.select("#grid-scroll svg [data-asset]")), len(make_assets()))
        self.assertEqual(soup.select("[data-popover]"), [])
