"""
View models for the game page, built from the game state for one viewer.

Templates hold no game logic beyond loops and conditionals over these dataclasses.
"""

import math
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from src.app.web.geometry import (
    LinePath,
    Point2,
    asset_position,
    asset_sort_key,
    bus_display_xy,
    control_position,
    line_control_positions,
    line_path,
    migration_arrow_path,
    open_tick_path,
    show_flow_arrow,
)
from src.app.web.rendering import PROP_NAMES
from src.engine.referee import Referee
from src.ids import AssetId, BusId, GameId, PlayerId, TransmissionId
from src.models.assets import AssetInfo, AssetType
from src.models.game_state import GameState, Phase
from src.models.market_coupling_result import MarketCouplingResult
from src.models.message import GameUpdate
from src.models.transmission import TransmissionInfo


@dataclass(frozen=True)
class Viewer:
    player_id: PlayerId | None  # None: read-only spectator
    controls_enabled: bool
    waiting_for: list[str]  # names of active players other than the viewer


@dataclass(frozen=True)
class InfoPanel:
    key: str  # becomes data-info="<key>" and <template id="info-<key>">
    title: str
    rows: list[tuple[str, str]]


@dataclass(frozen=True)
class BuyButton:
    xy: Point2
    purchase_type: Literal["asset", "transmission"]
    purchase_id: int
    price: float
    affordable: bool
    enabled: bool
    confirm_text: str  # "Buy <name> for <price>?"


@dataclass(frozen=True)
class ToggleButton:
    xy: Point2
    kind: Literal["asset", "line"]
    item_id: int
    active: bool  # pending value if any, else stored
    enabled: bool


@dataclass(frozen=True)
class MarketRow:
    cells: list[str]
    at_the_money: bool
    out_of_the_money: bool


@dataclass(frozen=True)
class MarketTable:
    columns: list[str]
    rows: list[MarketRow]


@dataclass(frozen=True)
class BusPopover:
    price: str  # 2 dp
    net_position: Literal["Exporting", "Importing", "Balanced"]
    net_power: str  # 1 dp with its unit, empty when balanced
    generation: MarketTable
    load: MarketTable


@dataclass(frozen=True)
class LinePopover:
    health: str
    capacity: str
    flow: str
    direction: str | None  # None when flow == 0
    spread: str | None  # None when flow == 0
    spread_negative: bool


@dataclass(frozen=True)
class BusView:
    bus_id: BusId
    xy: Point2
    migration_target: bool  # glows yellow; its arrow is in GridView.migration_arrows
    info: InfoPanel
    popover: BusPopover | None


@dataclass(frozen=True)
class AssetView:
    asset_id: AssetId
    prop: str | None  # prop macro name, None for the G/L/F circle fallback
    fallback_letter: str
    colour: str
    dimmed: bool  # inactive or forced inactive
    xy: Point2
    buy: BuyButton | None
    toggle: ToggleButton | None
    info: InfoPanel


@dataclass(frozen=True)
class FlowArrow:
    xy: Point2
    angle_deg: float


@dataclass(frozen=True)
class LineView:
    line_id: TransmissionId
    path: LinePath
    open_tick: str | None
    colour: str
    dimmed: bool
    purchasable_glow: bool
    buy: BuyButton | None
    toggle: ToggleButton | None
    flow_arrow: FlowArrow | None  # market view only
    info: InfoPanel
    popover: LinePopover | None


@dataclass(frozen=True)
class MigrationArrow:
    bus_id: BusId
    d: str


@dataclass(frozen=True)
class GridView:
    buses: list[BusView]
    assets: list[AssetView]
    lines: list[LineView]
    migration_arrows: list[MigrationArrow]


@dataclass(frozen=True)
class PlayerRow:
    player_id: PlayerId
    name: str
    trigram: str
    colour: str
    money: float
    ice_creams: float
    is_viewer: bool


@dataclass(frozen=True)
class BiddingRow:
    asset_id: AssetId
    label: str  # "Gen 3", "Freezer 7", "Load 9"
    bus_id: BusId
    power_mw: float
    marginal_cost: float
    bid: float  # pending bid if any, else asset.bid_price
    cost: float


@dataclass(frozen=True)
class BiddingTable:
    rows: list[BiddingRow]
    total_cost: float
    budget: float  # max(0, money)
    over_budget: bool


@dataclass(frozen=True)
class GameView:
    game_id: GameId
    round: int
    phase: Phase
    is_online: bool
    viewer: Viewer
    end_turn_enabled: bool  # controls enabled and not over budget
    end_turn_clears_auction: bool  # the viewer is the last bidder
    players: list[PlayerRow]
    grid: GridView
    bidding: BiddingTable | None
    market_available: bool
    notices: list[str]


@dataclass(frozen=True)
class Announcement:
    emoji: str
    title: str
    lines: list[str]


@dataclass(frozen=True)
class PhaseInfo:
    colour_classes: str
    description: str
    display_name: str


PHASE_INFO = {
    Phase.CONSTRUCTION: PhaseInfo(colour_classes="bg-blue-200 text-black border border-blue-400", description="Build and purchase assets and transmission lines", display_name="Construction"),
    Phase.SNEAKY_TRICKS: PhaseInfo(colour_classes="bg-purple-200 text-black border border-purple-400", description="Execute special actions and strategic moves", display_name="Sneaky Tricks"),
    Phase.BIDDING: PhaseInfo(colour_classes="bg-yellow-200 text-black border border-yellow-400", description="Submit bids for the electricity market", display_name="Bidding"),
    Phase.DA_AUCTION: PhaseInfo(colour_classes="bg-green-200 text-black border border-green-400", description="Market clearing and results", display_name="Day-Ahead Auction"),
    Phase.MIGRATION: PhaseInfo(colour_classes="bg-red-200 text-black border border-red-400", description="Move your ice-cream truck", display_name="Migration"),
    Phase.GAME_OVER: PhaseInfo(colour_classes="bg-red-200 text-black border border-red-400", description="", display_name="Game over"),
}


NPC_LABEL = "NPC"
AT_THE_MONEY_TOLERANCE = 0.01


def resolve_viewer(game_state: GameState, cookie_player_id: PlayerId | None) -> Viewer:
    """
    The player the page is for, and whether they may act now.

    Online it is the cookie's player, or a read-only spectator when the cookie names no player of
    this game. In hotseat it is the first player having the turn.
    """
    human_player_ids = game_state.players.human_player_ids
    active_player_ids = active_human_player_ids(game_state=game_state)
    if game_state.is_hotseat:
        player_id = active_player_ids[0] if active_player_ids else None
    else:
        player_id = cookie_player_id if cookie_player_id in human_player_ids else None

    if player_id is None:
        controls_enabled = False
    elif not game_state.is_hotseat and game_state.phase.is_one_by_one:
        controls_enabled = player_id == active_player_ids[0] if active_player_ids else False
    else:
        controls_enabled = player_id in active_player_ids

    waiting_for = [] if controls_enabled else [game_state.players[active_id].name for active_id in active_player_ids if active_id != player_id]
    return Viewer(player_id=player_id, controls_enabled=controls_enabled, waiting_for=waiting_for)


def active_human_player_ids(game_state: GameState) -> list[PlayerId]:
    human_player_ids = game_state.players.human_player_ids
    return [player_id for player_id in game_state.current_players if player_id in human_player_ids]


def build_game_view(game_state: GameState, viewer: Viewer, notices: list[str]) -> GameView:
    bidding = build_bidding_table(game_state=game_state, player_id=viewer.player_id) if game_state.phase == Phase.BIDDING and viewer.controls_enabled else None
    return GameView(
        game_id=game_state.game_id,
        round=int(game_state.game_round),
        phase=game_state.phase,
        is_online=not game_state.is_hotseat,
        viewer=viewer,
        end_turn_enabled=viewer.controls_enabled and not (bidding is not None and bidding.over_budget),
        end_turn_clears_auction=is_last_bidder(game_state=game_state, viewer=viewer),
        players=build_player_rows(game_state=game_state, viewer_id=viewer.player_id),
        grid=build_grid(game_state=game_state, viewer=viewer),
        bidding=bidding,
        market_available=game_state.market_coupling_result is not None,
        notices=notices,
    )


def is_last_bidder(game_state: GameState, viewer: Viewer) -> bool:
    if game_state.phase != Phase.BIDDING or not viewer.controls_enabled:
        return False
    if game_state.is_hotseat:
        # Hotseat players bid one after another in player order.
        return game_state.players.alive_human_player_ids[-1:] == [viewer.player_id]
    return active_human_player_ids(game_state=game_state) == [viewer.player_id]


def build_player_rows(game_state: GameState, viewer_id: PlayerId | None) -> list[PlayerRow]:
    """Human players in id order; online, the viewer's row comes first and is marked."""
    is_online = not game_state.is_hotseat
    rows = [
        PlayerRow(
            player_id=player.id,
            name=player.name,
            trigram=player.trigram,
            colour=player.color.rgb_hex_str,
            money=player.money,
            ice_creams=sum(freezer.health for freezer in game_state.assets.get_freezer_for_player(player.id)),
            is_viewer=is_online and player.id == viewer_id,
        )
        for player in game_state.players.only_human
    ]
    return sorted(rows, key=lambda row: not row.is_viewer)


def build_bidding_table(game_state: GameState, player_id: PlayerId | None) -> BiddingTable:
    assert player_id is not None
    rows = [build_bidding_row(asset=asset, bid=game_state.pending_state.bids.get(asset.id, asset.bid_price)) for asset in game_state.assets.get_all_for_player(player_id)]
    total_cost = sum(row.cost for row in rows)
    budget = max(0.0, game_state.players[player_id].money)
    return BiddingTable(rows=rows, total_cost=total_cost, budget=budget, over_budget=total_cost > budget)


def build_bidding_row(asset: AssetInfo, bid: float) -> BiddingRow:
    """A generator pays what it bids below its marginal cost; a load pays what it bids above it."""
    if asset.asset_type == AssetType.GENERATOR:
        label = "Gen"
        cost = max(0.0, asset.power_expected * (asset.marginal_cost - bid))
    else:
        label = "Freezer" if asset.is_freezer else "Load"
        cost = max(0.0, asset.power_expected * (bid - asset.marginal_cost))
    return BiddingRow(asset_id=asset.id, label=f"{label} {asset.id}", bus_id=asset.bus, power_mw=asset.power_expected, marginal_cost=asset.marginal_cost, bid=bid, cost=cost)


def build_grid(game_state: GameState, viewer: Viewer) -> GridView:
    """The buses, assets, lines and migration arrows of the map, with the actions the viewer may take on them."""
    bus_positions = {bus.id: bus_display_xy(x=bus.x, y=bus.y, map_area=game_state.game_settings.map_area) for bus in game_state.buses}
    asset_positions = place_assets(game_state=game_state, bus_positions=bus_positions)
    viewer_money = game_state.players[viewer.player_id].money if viewer.player_id is not None else None
    coupling_result = game_state.market_coupling_result
    line_results = (
        {line_id: reduce_one_line(game_state=game_state, coupling_result=coupling_result, line_id=line_id)[""] for line_id in game_state.transmission.transmission_ids}
        if coupling_result is not None
        else {}
    )
    max_flow = max((float(result["flow"]) for result in line_results.values()), default=0.0)
    freezer_position, targets = migration_targets(game_state=game_state, viewer=viewer, asset_positions=asset_positions)

    assets = [
        build_asset_view(
            game_state=game_state, viewer=viewer, viewer_money=viewer_money, asset=game_state.assets[asset_id], bus_position=bus_positions[game_state.assets[asset_id].bus], position=position
        )
        for asset_id, position in asset_positions.items()
    ]
    lines = [
        build_line_view(game_state=game_state, viewer=viewer, viewer_money=viewer_money, line=line, bus_positions=bus_positions, line_result=line_results.get(line.id), max_flow=max_flow)
        for line in game_state.transmission
    ]
    buses = [
        BusView(
            bus_id=bus_id,
            xy=position,
            migration_target=bus_id in targets,
            info=InfoPanel(key=f"bus-{bus_id}", title=f"Migrate to Bus{bus_id}" if bus_id in targets else f"Bus{bus_id}", rows=[]),
            popover=build_bus_popover(game_state=game_state, coupling_result=coupling_result, bus_id=bus_id) if coupling_result is not None else None,
        )
        for bus_id, position in bus_positions.items()
    ]
    migration_arrows = [MigrationArrow(bus_id=bus_id, d=migration_arrow_path(start=freezer_position, end=bus_positions[bus_id])) for bus_id in targets] if freezer_position is not None else []
    return GridView(buses=buses, assets=assets, lines=lines, migration_arrows=migration_arrows)


def place_assets(game_state: GameState, bus_positions: dict[BusId, Point2]) -> dict[AssetId, Point2]:
    """Each asset's spot around its bus, in the order the assets were built."""
    positions: dict[AssetId, Point2] = {}
    for bus_id, bus_position in bus_positions.items():
        assets_at_bus = sorted(game_state.assets.get_all_assets_at_bus(bus_id=bus_id), key=lambda asset: asset_sort_key(birthday=asset.birthday, asset_id=asset.id))
        for index, asset in enumerate(assets_at_bus):
            positions[asset.id] = asset_position(bus=bus_position, index=index)
    return positions


def migration_targets(game_state: GameState, viewer: Viewer, asset_positions: dict[AssetId, Point2]) -> tuple[Point2 | None, list[BusId]]:
    """
    Where the losing player's freezer is drawn and the buses it may move to.

    Only the losing player, having the turn in MIGRATION, gets targets: buses with room other than the one the freezer is on.
    """
    if game_state.phase != Phase.MIGRATION or game_state.game_over or not viewer.controls_enabled or viewer.player_id is None:
        return None, []
    if Referee.get_last_place_player_id(gs=game_state) != viewer.player_id:
        return None, []
    freezers = game_state.assets.get_freezer_for_player(viewer.player_id).as_objs()
    if not freezers:
        return None, []
    freezer = freezers[0]
    targets = [bus_id for bus_id in game_state.buses.bus_ids if bus_id != freezer.bus and game_state.get_remaining_space_for_assets_at_bus(bus_id=bus_id) > 0]
    return asset_positions[freezer.id], targets


def is_for_sale_by_npc(owner: PlayerId, is_for_sale: bool, price: float, phase: Phase) -> bool:
    return phase == Phase.CONSTRUCTION and owner.is_npc and is_for_sale and price > 0


def build_buy_button(xy: Point2, purchase_type: Literal["asset", "transmission"], purchase_id: int, name: str, price: float, viewer: Viewer, viewer_money: float | None) -> BuyButton:
    affordable = viewer_money is not None and price <= viewer_money
    return BuyButton(
        xy=xy,
        purchase_type=purchase_type,
        purchase_id=purchase_id,
        price=price,
        affordable=affordable,
        enabled=viewer.controls_enabled and affordable,
        confirm_text=f"Buy {name} for {format_money(price)}?",
    )


def build_asset_view(game_state: GameState, viewer: Viewer, viewer_money: float | None, asset: AssetInfo, bus_position: Point2, position: Point2) -> AssetView:
    """An asset's drawing, its buy button or toggle, and its hover info; pending activations and bids show to their owner only."""
    owner = game_state.players[asset.owner_player]
    is_own = viewer.player_id is not None and asset.owner_player == viewer.player_id
    is_active = game_state.pending_state.asset_activation.get(asset.id, asset.is_active) if is_own else asset.is_active
    is_forced_inactive = asset.asset_type == AssetType.LOAD and not asset.is_freezer and owner.money < 0
    is_purchasable = is_for_sale_by_npc(owner=asset.owner_player, is_for_sale=asset.is_for_sale, price=asset.minimum_acquisition_price, phase=game_state.phase)
    control_xy = control_position(origin=bus_position, item=position)
    name = f"{'Gen' if asset.asset_type == AssetType.GENERATOR else 'Load'}{asset.id}"
    dimmed = is_forced_inactive or not is_active

    rows = [
        ("Owner", owner.trigram),
        ("Expected Power", f"{asset.power_expected:.0f} MW"),
        ("Marginal Cost", format_price(asset.marginal_cost)),
        ("Technology", asset.technology),
    ]
    if is_own:
        rows.append(("Current Bid", format_price(game_state.pending_state.bids.get(asset.id, asset.bid_price))))
    if is_purchasable:
        rows.append(("Purchase Price", format_money(asset.minimum_acquisition_price)))
    elif asset.is_for_sale:
        rows.append(("Price", format_money(asset.minimum_acquisition_price)))
    rows.append(("Ice Creams", str(asset.health)) if asset.is_freezer else ("Health", str(asset.health)))
    rows.append(("Status", "INACTIVE (Negative Money)" if is_forced_inactive else "ACTIVE" if is_active else "INACTIVE"))

    can_toggle = game_state.phase == Phase.SNEAKY_TRICKS and is_own and not asset.is_freezer and not is_forced_inactive
    return AssetView(
        asset_id=asset.id,
        prop=asset.technology if asset.technology in PROP_NAMES else None,
        fallback_letter="G" if asset.asset_type == AssetType.GENERATOR else "F" if asset.is_freezer else "L",
        colour=half_brightness(owner.color.rgb_hex_str) if dimmed else owner.color.rgb_hex_str,
        dimmed=dimmed,
        xy=position,
        buy=build_buy_button(xy=control_xy, purchase_type="asset", purchase_id=int(asset.id), name=name, price=asset.minimum_acquisition_price, viewer=viewer, viewer_money=viewer_money)
        if is_purchasable
        else None,
        toggle=ToggleButton(xy=control_xy, kind="asset", item_id=int(asset.id), active=is_active, enabled=viewer.controls_enabled) if can_toggle else None,
        info=InfoPanel(key=f"asset-{asset.id}", title=f"{name} (Freezer)" if asset.is_freezer else name, rows=rows),
    )


def build_line_view(
    game_state: GameState, viewer: Viewer, viewer_money: float | None, line: TransmissionInfo, bus_positions: dict[BusId, Point2], line_result: "pd.Series[float] | None", max_flow: float
) -> LineView:
    """
    A line's curve, its buy button or toggle, its flow arrow and popover from the market result, and its hover info.

    A line is active when closed; a pending activation shows to its owner only.
    """
    owner = game_state.players[line.owner_player]
    is_own = viewer.player_id is not None and line.owner_player == viewer.player_id
    stored_active = not line.is_open
    is_active = game_state.pending_state.line_activation.get(line.id, stored_active) if is_own else stored_active
    is_purchasable = is_for_sale_by_npc(owner=line.owner_player, is_for_sale=line.is_for_sale, price=line.minimum_acquisition_price, phase=game_state.phase)
    start, end = bus_positions[line.bus1], bus_positions[line.bus2]
    path = line_path(start=start, end=end, is_dc=line.is_link)
    buy_xy, toggle_xy = line_control_positions(path=path)

    rows = [("Owner", owner.trigram), ("Health", str(line.health))]
    if is_purchasable:
        rows.append(("Purchase Price", format_money(line.minimum_acquisition_price)))
    rows += [
        ("Supply Mode", "DC" if line.is_link else "AC"),
        ("Capacity", f"{line.capacity:.1f} MW"),
        ("Connects", f"Bus{line.bus1} - Bus{line.bus2}"),
        ("Reactance", f"{line.reactance:.1f} Ω"),
        ("Status", "CLOSED" if is_active else "OPEN"),
    ]

    flow_arrow = None
    popover = None
    if line_result is not None:
        raw_flow = float(line_result["raw_flow"])
        if show_flow_arrow(flow=raw_flow, max_flow=max_flow):
            angle = math.degrees(math.atan2(end[1] - start[1], end[0] - start[0])) + (0.0 if raw_flow >= 0 else 180.0)
            flow_arrow = FlowArrow(xy=path.mid, angle_deg=angle)
        popover = build_line_popover(line_result=line_result)

    can_toggle = game_state.phase == Phase.SNEAKY_TRICKS and is_own
    return LineView(
        line_id=line.id,
        path=path,
        open_tick=None if is_active else open_tick_path(path=path),
        colour=owner.color.rgb_hex_str if is_active else half_brightness(owner.color.rgb_hex_str),
        dimmed=not is_active,
        purchasable_glow=is_purchasable,
        buy=build_buy_button(xy=buy_xy, purchase_type="transmission", purchase_id=int(line.id), name=f"Line{line.id}", price=line.minimum_acquisition_price, viewer=viewer, viewer_money=viewer_money)
        if is_purchasable
        else None,
        toggle=ToggleButton(xy=toggle_xy, kind="line", item_id=int(line.id), active=is_active, enabled=viewer.controls_enabled) if can_toggle else None,
        flow_arrow=flow_arrow,
        info=InfoPanel(key=f"line-{line.id}", title=f"Line{line.id}", rows=rows),
        popover=popover,
    )


def build_line_popover(line_result: "pd.Series[float]") -> LinePopover:
    has_flow = float(line_result["flow"]) != 0
    spread = float(line_result["price_spread"])
    return LinePopover(
        health=str(int(line_result["health"])),
        capacity=f"{float(line_result['capacity']):.1f} MW",
        flow=f"{float(line_result['flow']):.1f} MW",
        direction=str(line_result["direction"]) if has_flow else None,
        spread=f"{spread:.2f} €/MWh" if has_flow else None,
        spread_negative=has_flow and spread < 0,
    )


def build_bus_popover(game_state: GameState, coupling_result: MarketCouplingResult, bus_id: BusId) -> BusPopover:
    price, generation, load, net_power = reduce_one_bus(game_state=game_state, coupling_result=coupling_result, bus_id=bus_id)
    trigrams = {str(player.id): player.trigram for player in game_state.players.only_human}
    net_position: Literal["Exporting", "Importing", "Balanced"] = "Exporting" if net_power > 0 else "Importing" if net_power < 0 else "Balanced"
    return BusPopover(
        price=f"{price:.2f}",
        net_position=net_position,
        net_power="" if net_position == "Balanced" else f"{abs(net_power):.1f} MW",
        generation=build_market_table(frame=generation, price=price, trigrams=trigrams, is_generator=True),
        load=build_market_table(frame=load, price=price, trigrams=trigrams, is_generator=False),
    )


def reduce_one_line(game_state: GameState, coupling_result: MarketCouplingResult, line_id: TransmissionId) -> pd.DataFrame:
    line = game_state.transmission[line_id]

    flow = float(coupling_result.transmission_flows[line_id].sum())
    b1_price = float(coupling_result.bus_prices.loc[0, line.bus1])  # type: ignore
    b2_price = float(coupling_result.bus_prices.loc[0, line.bus2])  # type: ignore
    if flow >= 0 - 1e-3:
        direction = f"{line.bus1} -> {line.bus2}"
        price_spread = b2_price - b1_price
    else:
        direction = f"{line.bus2} -> {line.bus1}"
        price_spread = b1_price - b2_price

    data = {"line_id": str(line_id), "health": line.health, "capacity": line.capacity, "raw_flow": flow, "flow": abs(flow), "direction": direction, "price_spread": price_spread}
    return pd.Series(data).to_frame(name="")


def reduce_one_bus(game_state: GameState, coupling_result: MarketCouplingResult, bus_id: BusId) -> tuple[float, pd.DataFrame, pd.DataFrame, float]:
    """
    Reduces the game state by removing unnecessary data for a single bus
    """
    bus_asset_ids = coupling_result.assets_locations.get(bus_id, [])
    assets = game_state.assets.get_multiple(bus_asset_ids)
    gens = assets.only_generators
    loads = assets.only_loads

    total_dispatch_dict: dict[int, float] = coupling_result.assets_dispatch.sum().to_dict()  # type: ignore
    dispatch_dict: dict[AssetId, float] = {AssetId(k): v for k, v in total_dispatch_dict.items()}

    def make_gen_row(asset_id: AssetId) -> dict[str, str | float]:
        asset = gens[asset_id]
        produced_power = dispatch_dict.get(asset_id, 0.0)
        return {"asset_id": str(asset_id), "owner_player": str(asset.owner_player), "produced_power": produced_power, "marginal_price": asset.marginal_cost, "bid_price": asset.bid_price}

    gen_df = pd.DataFrame([make_gen_row(asset_id) for asset_id in gens.asset_ids])

    def make_load_row(asset_id: AssetId) -> dict[str, str | float]:
        asset = loads[asset_id]
        consumed_power = dispatch_dict.get(asset_id, 0.0)
        return {
            "asset_id": str(asset_id),
            "owner_player": str(asset.owner_player),
            "consumed_power": consumed_power,
            "marginal_price": asset.marginal_cost,
            "bid_price": asset.bid_price,
        }

    load_df = pd.DataFrame([make_load_row(asset_id) for asset_id in loads.asset_ids])

    net_position: float = 0.0
    if len(gen_df) > 0:
        net_position += gen_df["produced_power"].sum()
    if len(load_df) > 0:
        net_position -= load_df["consumed_power"].sum()

    price = coupling_result.bus_prices[bus_id].mean()

    return float(price), gen_df, load_df, float(net_position)


def build_market_table(frame: pd.DataFrame, price: float, trigrams: dict[str, str], is_generator: bool) -> MarketTable:
    """
    One row per asset, cells in the frame's column order; the bid that sets the price is starred.

    A generator bidding above the price, or a load bidding below it, is out of the money.
    """
    rows = []
    for record in frame.to_dict(orient="records"):
        bid = float(record["bid_price"])
        at_the_money = abs(bid - price) < AT_THE_MONEY_TOLERANCE
        out_of_the_money = not at_the_money and (bid > price if is_generator else bid < price)
        cells = [market_cell(column=str(column), value=value, trigrams=trigrams, at_the_money=at_the_money) for column, value in record.items()]
        rows.append(MarketRow(cells=cells, at_the_money=at_the_money, out_of_the_money=out_of_the_money))
    return MarketTable(columns=[market_column_label(column=str(column)) for column in frame.columns], rows=rows)


def market_column_label(column: str) -> str:
    if "power" in column:
        return f"{column} (MW)"
    if "price" in column:
        return f"{column} (€/MWh)"
    return column


def market_cell(column: str, value: object, trigrams: dict[str, str], at_the_money: bool) -> str:
    if column == "asset_id":
        return str(value)
    if column == "owner_player":
        return trigrams.get(str(value), NPC_LABEL)
    assert isinstance(value, int | float), f"Market column {column} holds {value!r}"
    cell = f"{value:.1f}"
    return f"{cell}*" if column == "bid_price" and at_the_money else cell


def half_brightness(colour: str) -> str:
    channels = [int(colour[index : index + 2], 16) // 2 for index in (1, 3, 5)]
    return "#" + "".join(f"{channel:02X}" for channel in channels)


def format_money(amount: float) -> str:
    """Thousands separated, with up to three decimals."""
    return "$" + f"{amount:,.3f}".rstrip("0").rstrip(".")


def format_price(price: float) -> str:
    return f"${price:.2f}/MWh"


WIN_EMOJI = "🎉"
LOSS_EMOJI = "🍦"
LOSS_LINE = "The last ice cream melted!"


def announcement_name(game_state: GameState, player_id: PlayerId, viewer_id: PlayerId | None, is_online: bool) -> str:
    if is_online and player_id == viewer_id:
        return "You"
    return game_state.players[player_id].name


def build_announcement(update: GameUpdate, viewer_id: PlayerId | None, is_online: bool) -> Announcement | None:
    """
    The modal text for a game over or a death, or None when the update announces nothing.

    Online, the viewer's own name reads "You"; in hotseat every player is named.
    """
    names = {player_id: announcement_name(game_state=update.game_state, player_id=player_id, viewer_id=viewer_id, is_online=is_online) for player_id in update.game_state.players.human_player_ids}
    if update.game_over and update.winners:
        winner_names = [names[player_id] for player_id in update.winners]
        loser_names = [name for player_id, name in names.items() if player_id not in update.winners]
        return Announcement(emoji=WIN_EMOJI, title=winners_text(names=winner_names), lines=[losers_text(names=loser_names)] if loser_names else [])
    if update.game_over:
        return Announcement(emoji=LOSS_EMOJI, title="Everyone lost!", lines=[LOSS_LINE])
    if update.dead_players:
        dead_names = [names[player_id] for player_id in update.dead_players]
        return Announcement(emoji=LOSS_EMOJI, title=f"{', '.join(dead_names)} died", lines=[LOSS_LINE])
    return None


def winners_text(names: list[str]) -> str:
    if len(names) > 1:
        return f"{', '.join(names)} are the winners!"
    if names[0] == "You":
        return "You are the winner!"
    return f"{names[0]} is the winner!"


def losers_text(names: list[str]) -> str:
    if len(names) > 1:
        return f"{', '.join(names)} are the losers"
    if names[0] == "You":
        return "You are the loser"
    return f"{names[0]} is the loser"
