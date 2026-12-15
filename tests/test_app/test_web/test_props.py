import re
from collections import Counter

from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from src.app.web.rendering import PROP_NAMES, TEMPLATES
from tests.base_test import BaseTest

GALLERY_COLOUR = "#ff0000"
RENAMED_IDS = ["smoke-ccgt", "smoke-gas-turbine", "shadow-2d-gas-turbine", "shadow-2d-lignite", "shadow-2d-industrial", "shadow-2d-residential"]


def root_class(prop_name: str) -> str:
    return f"{prop_name.replace('_', '-')}-interactive"


def render_prop(prop_name: str, colour: str, x: float, y: float, scale: float) -> BeautifulSoup:
    template = TEMPLATES.env.from_string('{% from "props/prop.html" import prop %}{{ prop(name, colour, x, y, scale) }}')
    return BeautifulSoup(template.render(name=prop_name, colour=colour, x=x, y=y, scale=scale), "html.parser")


def render_fallback(colour: str, letter: str) -> BeautifulSoup:
    template = TEMPLATES.env.from_string('{% from "props/fallback.html" import prop_fallback %}{{ prop_fallback(colour, 50, 60, letter) }}')
    return BeautifulSoup(template.render(colour=colour, letter=letter), "html.parser")


def transform_numbers(root: Tag) -> list[float]:
    transform = root["transform"]
    assert isinstance(transform, str)
    match = re.fullmatch(r"translate\(([-\d.]+), ([-\d.]+)\) scale\(([-\d.]+)\)", transform)
    assert match is not None, transform
    return [float(number) for number in match.groups()]


class TestPropMacros(BaseTest):
    def test_each_prop_is_placed_by_its_anchor_and_scale(self) -> None:
        for prop_name in PROP_NAMES:
            with self.subTest(prop_name=prop_name):
                soup = render_prop(prop_name=prop_name, colour="#123456", x=200, y=100, scale=0.5)
                roots = soup.select(f"g.{root_class(prop_name)}")
                self.assertEqual(len(roots), 1)
                self.assertEqual(transform_numbers(roots[0]), [185.0, 80.0, 0.5])

    def test_owner_colour_is_escaped(self) -> None:
        soup = render_prop(prop_name="wind", colour='"><script>', x=0, y=0, scale=1)
        self.assertIsNone(soup.select_one("script"))

    def test_fallback_renders_its_letter_in_a_contrasting_colour(self) -> None:
        cases = [("#ffffff", "G", "#000000"), ("#000080", "L", "#FFFFFF"), ("#ffff00", "F", "#000000")]
        for colour, letter, text_colour in cases:
            with self.subTest(letter=letter):
                soup = render_fallback(colour=colour, letter=letter)
                root = soup.select_one("g.fallback-interactive")
                assert root is not None
                text = root.select_one(".prop-drawing text")
                assert text is not None
                self.assertEqual(text.get_text(strip=True), letter)
                self.assertEqual(text["fill"], text_colour)
                self.assertEqual(len(root.select(".prop-hit")), 1)
                self.assertIsNotNone(root.select_one(f'.prop-drawing circle[fill="{colour}"]'))


class TestPropsGallery(BaseTest):
    def setUp(self) -> None:
        from src.app.server import app

        self.client = TestClient(app)
        response = self.client.get("/dev/props")
        self.assertEqual(response.status_code, 200)
        self.page = response.text
        self.soup = BeautifulSoup(response.text, "html.parser")

    def test_every_prop_has_one_root_group_at_its_anchor(self) -> None:
        for prop_name in PROP_NAMES:
            with self.subTest(prop_name=prop_name):
                roots = self.soup.select(f"g.{root_class(prop_name)}")
                self.assertEqual(len(roots), 1)
                self.assertEqual(transform_numbers(roots[0]), [70.0, 60.0, 1.0])

    def test_every_prop_has_one_static_hit_shape_over_an_inert_drawing(self) -> None:
        for prop_name in PROP_NAMES:
            with self.subTest(prop_name=prop_name):
                root = self.soup.select_one(f"g.{root_class(prop_name)}")
                assert root is not None
                hit_shapes = root.select(".prop-hit")
                drawings = root.find_all("g", class_="prop-drawing", recursive=False)
                self.assertEqual(len(hit_shapes), 1)
                self.assertEqual(hit_shapes[0].parent, root)
                self.assertEqual(hit_shapes[0]["fill"], "transparent")
                self.assertEqual(len(drawings), 1)
                self.assertEqual(drawings[0]["pointer-events"], "none")
                self.assertEqual([child.name for child in root.find_all(recursive=False)], ["g", hit_shapes[0].name])

    def test_owner_colour_fills_every_prop(self) -> None:
        for prop_name in PROP_NAMES:
            with self.subTest(prop_name=prop_name):
                self.assertIsNotNone(self.soup.select_one(f'g.{root_class(prop_name)} .prop-drawing [fill="{GALLERY_COLOUR}"]'))

    def test_no_id_is_defined_twice(self) -> None:
        ids = Counter(str(element["id"]) for element in self.soup.select("[id]"))
        self.assertEqual([element_id for element_id, count in ids.items() if count > 1], [])

    def test_clashing_ids_appear_only_renamed(self) -> None:
        ids = {str(element["id"]) for element in self.soup.select("[id]")}
        self.assertTrue(set(RENAMED_IDS) <= ids)
        self.assertNotIn("smoke", ids)
        self.assertNotIn("shadow-2d", ids)
        self.assertNotIn("url(#smoke)", self.page)
        self.assertNotIn("url(#shadow-2d)", self.page)

    def test_every_referenced_definition_is_on_the_page(self) -> None:
        ids = {str(element["id"]) for element in self.soup.select("[id]")}
        self.assertEqual(set(re.findall(r"url\(#([\w-]+)\)", self.page)) - ids, set())

    def test_fallback_letters_render(self) -> None:
        letters = [text.get_text(strip=True) for text in self.soup.select("g.fallback-interactive text")]
        self.assertEqual(letters, ["G", "L", "F"])

    def test_props_stylesheet_is_linked_and_keyed_off_the_root_classes(self) -> None:
        self.assertIsNotNone(self.soup.select_one('link[rel="stylesheet"][href="/static/props.css"]'))
        stylesheet = self.client.get("/static/props.css")
        self.assertEqual(stylesheet.status_code, 200)
        for prop_name in PROP_NAMES:
            with self.subTest(prop_name=prop_name):
                self.assertIn(f".{root_class(prop_name)}:hover", stylesheet.text)
        self.assertNotIn("-plant-interactive", stylesheet.text)
