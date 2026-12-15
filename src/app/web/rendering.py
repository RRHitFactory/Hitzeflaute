"""The one Jinja environment shared by everything in the web package that renders HTML."""

from pathlib import Path

from fastapi.templating import Jinja2Templates

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

TEMPLATES = Jinja2Templates(directory=TEMPLATES_DIR)

# Each name is both an asset technology and its drawing: the macro `prop_<name>` in `props/<name>.html`.
# A technology outside this list is drawn as the lettered circle fallback.
PROP_NAMES = ("wind", "solar", "nuclear", "lignite", "gas_turbine", "coal", "ccgt", "freezer", "industrial", "residential")


def render_partial(name: str, **context: object) -> str:
    return TEMPLATES.get_template(name).render(**context)
