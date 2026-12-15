import math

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
from src.models.geometry import Point, Shape
from tests.base_test import BaseTest


class GeometryTest(BaseTest):
    def assertPointAlmostEqual(self, actual: Point2, expected: Point2) -> None:
        self.assertAlmostEqual(actual[0], expected[0], places=6)
        self.assertAlmostEqual(actual[1], expected[1], places=6)


class TestBusDisplayXy(GeometryTest):
    def test_maps_map_area_bounds_into_padded_box(self) -> None:
        map_area = Shape(points=[Point(x=0, y=0), Point(x=100, y=50)])
        self.assertPointAlmostEqual(bus_display_xy(x=25, y=10, map_area=map_area), (110, 72))
        self.assertPointAlmostEqual(bus_display_xy(x=0, y=0, map_area=map_area), (20, 20))
        self.assertPointAlmostEqual(bus_display_xy(x=100, y=50, map_area=map_area), (380, 280))

    def test_y_axis_is_not_flipped(self) -> None:
        map_area = Shape(points=[Point(x=0, y=0), Point(x=10, y=10)])
        top = bus_display_xy(x=5, y=0, map_area=map_area)
        bottom = bus_display_xy(x=5, y=10, map_area=map_area)
        self.assertLess(top[1], bottom[1])

    def test_empty_map_area_falls_back_to_default_bounds(self) -> None:
        map_area = Shape(points=[])
        self.assertPointAlmostEqual(bus_display_xy(x=0, y=0, map_area=map_area), (200, 150))
        self.assertPointAlmostEqual(bus_display_xy(x=-30, y=15, map_area=map_area), (20, 280))

    def test_single_point_map_area_falls_back_to_default_bounds(self) -> None:
        map_area = Shape(points=[Point(x=3, y=4)])
        self.assertPointAlmostEqual(bus_display_xy(x=30, y=-15, map_area=map_area), (380, 20))

    def test_zero_width_map_area_centres_the_flat_axis(self) -> None:
        map_area = Shape(points=[Point(x=5, y=0), Point(x=5, y=10)])
        self.assertPointAlmostEqual(bus_display_xy(x=5, y=5, map_area=map_area), (200, 150))

    def test_zero_height_map_area_centres_the_flat_axis(self) -> None:
        map_area = Shape(points=[Point(x=0, y=2), Point(x=10, y=2)])
        self.assertPointAlmostEqual(bus_display_xy(x=10, y=2, map_area=map_area), (380, 150))


class TestAssetPlacement(GeometryTest):
    def test_sort_key_orders_by_birthday_then_id(self) -> None:
        self.assertEqual(asset_sort_key(birthday=3, asset_id=7), 307)
        self.assertLess(asset_sort_key(birthday=1, asset_id=99), asset_sort_key(birthday=2, asset_id=0))

    def test_first_asset_sits_to_the_right_at_radius_25(self) -> None:
        self.assertPointAlmostEqual(asset_position(bus=(100, 100), index=0), (125, 100))

    def test_later_assets_step_by_twice_a_fifth_of_a_turn(self) -> None:
        self.assertPointAlmostEqual(asset_position(bus=(100, 100), index=1), (79.774575, 114.694631))
        self.assertPointAlmostEqual(asset_position(bus=(100, 100), index=2), (107.725425, 76.223587))
        self.assertPointAlmostEqual(asset_position(bus=(100, 100), index=5), (125, 100))

    def test_control_sits_at_1_6_times_the_offset_from_the_bus(self) -> None:
        self.assertPointAlmostEqual(control_position(origin=(100, 100), item=(125, 100)), (140, 100))
        self.assertPointAlmostEqual(control_position(origin=(100, 100), item=(90, 110)), (84, 116))

    def test_control_factor_is_configurable(self) -> None:
        self.assertPointAlmostEqual(control_position(origin=(100, 100), item=(90, 110), factor=2), (80, 120))


class TestLinePath(GeometryTest):
    def test_ac_line_curves_by_a_quarter_of_its_length(self) -> None:
        path = line_path(start=(0, 0), end=(100, 0), is_dc=False)
        self.assertEqual(path.d, "M 0 0 Q 50 -25 100 0")
        self.assertPointAlmostEqual(path.control, (50, -25))
        self.assertPointAlmostEqual(path.mid, (50, -12.5))
        self.assertPointAlmostEqual(path.normal, (0, 1))

    def test_dc_line_is_straight(self) -> None:
        path = line_path(start=(0, 0), end=(100, 0), is_dc=True)
        self.assertEqual(path.d, "M 0 0 Q 50 0 100 0")
        self.assertPointAlmostEqual(path.control, (50, 0))
        self.assertPointAlmostEqual(path.mid, (50, 0))

    def test_vertical_ac_line(self) -> None:
        path = line_path(start=(0, 0), end=(0, 100), is_dc=False)
        self.assertEqual(path.d, "M 0 0 Q 25 50 0 100")
        self.assertPointAlmostEqual(path.mid, (12.5, 50))
        self.assertPointAlmostEqual(path.normal, (-1, 0))

    def test_mid_is_the_curve_point_at_half_way(self) -> None:
        start, end = (10.0, 20.0), (70.0, 100.0)
        path = line_path(start=start, end=end, is_dc=False)
        expected_x = 0.25 * start[0] + 0.5 * path.control[0] + 0.25 * end[0]
        expected_y = 0.25 * start[1] + 0.5 * path.control[1] + 0.25 * end[1]
        self.assertPointAlmostEqual(path.mid, (expected_x, expected_y))
        self.assertAlmostEqual(math.hypot(*path.normal), 1)

    def test_zero_length_line_does_not_fail(self) -> None:
        path = line_path(start=(5, 5), end=(5, 5), is_dc=False)
        self.assertPointAlmostEqual(path.mid, (5, 5))
        self.assertAlmostEqual(math.hypot(*path.normal), 1)

    def test_path_numbers_are_compact(self) -> None:
        path = line_path(start=(0, 0), end=(1 / 3, 0), is_dc=True)
        self.assertEqual(path.d, "M 0 0 Q 0.167 0 0.333 0")

    def test_controls_sit_15_units_off_the_curve_on_its_bulge_side(self) -> None:
        path = line_path(start=(0, 0), end=(100, 0), is_dc=False)
        buy_button, active_toggle = line_control_positions(path=path)
        self.assertPointAlmostEqual(buy_button, (50, -27.5))
        self.assertPointAlmostEqual(active_toggle, (50, -27.5))

    def test_open_tick_crosses_the_curve_perpendicularly(self) -> None:
        path = line_path(start=(0, 0), end=(100, 0), is_dc=False)
        self.assertEqual(open_tick_path(path=path), "M 50 -20.5 L 50 -4.5")

    def test_open_tick_on_a_given_path(self) -> None:
        path = LinePath(d="", control=(0, 0), mid=(10, 10), normal=(1, 0))
        self.assertEqual(open_tick_path(path=path), "M 2 10 L 18 10")


class TestShowFlowArrow(GeometryTest):
    def test_shown_above_a_tenth_of_max_flow(self) -> None:
        self.assertTrue(show_flow_arrow(flow=15, max_flow=100))
        self.assertTrue(show_flow_arrow(flow=-15, max_flow=100))

    def test_hidden_at_or_below_a_tenth_of_max_flow(self) -> None:
        self.assertFalse(show_flow_arrow(flow=10, max_flow=100))
        self.assertFalse(show_flow_arrow(flow=-5, max_flow=100))

    def test_hidden_when_max_flow_is_zero(self) -> None:
        self.assertFalse(show_flow_arrow(flow=5, max_flow=0))


class TestMigrationArrowPath(GeometryTest):
    def test_offsets_ends_and_curves_by_a_tenth_of_the_distance(self) -> None:
        self.assertEqual(migration_arrow_path(start=(0, 0), end=(100, 0)), "M 10 0 Q 45 10 80 0")

    def test_vertical_arrow(self) -> None:
        self.assertEqual(migration_arrow_path(start=(0, 0), end=(0, 100)), "M 0 10 Q -10 45 0 80")

    def test_coincident_points_do_not_fail(self) -> None:
        self.assertEqual(migration_arrow_path(start=(0, 0), end=(0, 0)), "M 10 0 Q -5 0 -20 0")
