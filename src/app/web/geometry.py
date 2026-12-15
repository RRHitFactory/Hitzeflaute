"""Display geometry for the grid SVG: where buses, assets, lines and their controls are drawn, in a padded 400 by 300 box."""

import math
from dataclasses import dataclass

from src.models.geometry import Shape

type Point2 = tuple[float, float]

DISPLAY_WIDTH = 400.0
DISPLAY_HEIGHT = 300.0
DISPLAY_PADDING = 20.0
FALLBACK_MIN_X, FALLBACK_MAX_X = -30.0, 30.0
FALLBACK_MIN_Y, FALLBACK_MAX_Y = -15.0, 15.0

ASSET_RADIUS = 25.0
ASSET_ANGLE_STEP = 2 * (2 * math.pi / 5)

AC_CURVE_OFFSET = 0.25
LINE_CONTROL_OFFSET = -15.0
OPEN_TICK_HALF_LENGTH = 8.0
FLOW_ARROW_MIN_RATIO = 0.1

MIGRATION_START_OFFSET = 10.0
MIGRATION_END_OFFSET = 20.0
MIGRATION_CURVE_RATIO = 0.1


@dataclass(frozen=True)
class LinePath:
    d: str  # SVG path data of the quadratic curve
    control: Point2  # the curve's control point
    mid: Point2  # point on the curve at t = 0.5
    normal: Point2  # unit normal at mid, for the open tick and the control offsets


def _format_number(value: float) -> str:
    # Adding 0.0 turns a rounded -0.0 into 0.0.
    return f"{round(value, 3) + 0.0:g}"


def _format_point(point: Point2) -> str:
    return f"{_format_number(point[0])} {_format_number(point[1])}"


def _quadratic_path(start: Point2, control: Point2, end: Point2) -> str:
    return f"M {_format_point(start)} Q {_format_point(control)} {_format_point(end)}"


def _scale_into_display(value: float, minimum: float, maximum: float, display_size: float) -> float:
    available = display_size - 2 * DISPLAY_PADDING
    span = maximum - minimum
    if span == 0:
        return DISPLAY_PADDING + available / 2
    return DISPLAY_PADDING + (value - minimum) / span * available


def bus_display_xy(x: float, y: float, map_area: Shape) -> Point2:
    """Map a bus's backend coordinates into the display box; a flat map axis lands in the centre."""
    if len(map_area.points) < 2:
        min_x, max_x, min_y, max_y = FALLBACK_MIN_X, FALLBACK_MAX_X, FALLBACK_MIN_Y, FALLBACK_MAX_Y
    else:
        min_x, max_x, min_y, max_y = map_area.min_x, map_area.max_x, map_area.min_y, map_area.max_y
    return (
        _scale_into_display(value=x, minimum=min_x, maximum=max_x, display_size=DISPLAY_WIDTH),
        _scale_into_display(value=y, minimum=min_y, maximum=max_y, display_size=DISPLAY_HEIGHT),
    )


def asset_sort_key(birthday: int, asset_id: int) -> int:
    return birthday * 100 + asset_id


def asset_position(bus: Point2, index: int) -> Point2:
    """Where the index-th asset of a bus, in sort-key order, sits around it."""
    angle = index * ASSET_ANGLE_STEP
    return bus[0] + ASSET_RADIUS * math.cos(angle), bus[1] + ASSET_RADIUS * math.sin(angle)


def control_position(origin: Point2, item: Point2, factor: float = 1.6) -> Point2:
    """Push a control out past the item, along the line from the origin through it."""
    return origin[0] + (item[0] - origin[0]) * factor, origin[1] + (item[1] - origin[1]) * factor


def line_path(start: Point2, end: Point2, is_dc: bool) -> LinePath:
    """AC lines bow out by a quarter of their length; DC links are straight."""
    delta_x, delta_y = end[0] - start[0], end[1] - start[1]
    chord_mid = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
    curve_offset = 0.0 if is_dc else AC_CURVE_OFFSET
    control = (chord_mid[0] + delta_y * curve_offset, chord_mid[1] - delta_x * curve_offset)
    normal_angle = math.atan2(delta_y, delta_x) + math.pi / 2
    return LinePath(
        d=_quadratic_path(start=start, control=control, end=end),
        control=control,
        mid=((control[0] + chord_mid[0]) / 2, (control[1] + chord_mid[1]) / 2),
        normal=(math.cos(normal_angle), math.sin(normal_angle)),
    )


def line_control_positions(path: LinePath) -> tuple[Point2, Point2]:
    """The line's buy button and active toggle, on the bulge side; never both shown, so they share a spot."""
    position = (path.mid[0] + path.normal[0] * LINE_CONTROL_OFFSET, path.mid[1] + path.normal[1] * LINE_CONTROL_OFFSET)
    return position, position


def open_tick_path(path: LinePath) -> str:
    tick_x, tick_y = path.normal[0] * OPEN_TICK_HALF_LENGTH, path.normal[1] * OPEN_TICK_HALF_LENGTH
    tick_start = (path.mid[0] - tick_x, path.mid[1] - tick_y)
    tick_end = (path.mid[0] + tick_x, path.mid[1] + tick_y)
    return f"M {_format_point(tick_start)} L {_format_point(tick_end)}"


def show_flow_arrow(flow: float, max_flow: float) -> bool:
    """False when max_flow is zero."""
    if max_flow <= 0:
        return False
    return abs(flow) / max_flow > FLOW_ARROW_MIN_RATIO


def migration_arrow_path(start: Point2, end: Point2) -> str:
    """A gentle curve from start to end that stops short of both points."""
    delta_x, delta_y = end[0] - start[0], end[1] - start[1]
    angle = math.atan2(delta_y, delta_x)
    direction = (math.cos(angle), math.sin(angle))
    arrow_start = (start[0] + direction[0] * MIGRATION_START_OFFSET, start[1] + direction[1] * MIGRATION_START_OFFSET)
    arrow_end = (end[0] - direction[0] * MIGRATION_END_OFFSET, end[1] - direction[1] * MIGRATION_END_OFFSET)
    curve_offset = math.hypot(delta_x, delta_y) * MIGRATION_CURVE_RATIO
    control = (
        (arrow_start[0] + arrow_end[0]) / 2 - direction[1] * curve_offset,
        (arrow_start[1] + arrow_end[1]) / 2 + direction[0] * curve_offset,
    )
    return _quadratic_path(start=arrow_start, control=control, end=arrow_end)
