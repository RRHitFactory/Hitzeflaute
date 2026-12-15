# PowerFlowGame
A game based on electricity market coupling

<div style="text-align: center;"><em>"Progress looks like failure from inside it"</em></div>
<div style="text-align: center;"><em>— Margot Vestiges</em></div>

## Prerequisites
- Python 3.12
- GNU Make (optional but recommended) — on macOS: `brew install make`, on Ubuntu: `sudo apt install make`, on Windows: use MSYS2/Chocolatey/Windows Subsystem for Linux.
- bash terminal (If you are on windows you should make sure you use Git Bash instead of PowerShell)

## Getting started

1. Clone the repository:
   git clone <repo-url>
2. Backend (Python)
   - Create a virtualenv in the back_end folder
3. Install requirements
   - run make install
4. Run
   - run make run, then open http://127.0.0.1:8000

## Front end

- Pages are rendered on the server from Jinja templates, and htmx swaps fragments of them in place.
- Updates reach browsers as server-sent `changed` events, and each browser then re-fetches its own view.
- `app.js` only decides what is visible (hover panels, view mode, popovers, migration arrows, the connection dot) and
  keeps what the player was looking at, scrolling or typing across each re-render. It holds no game state and no rules.
- The web front end lives in `back_end/src/app/web/`: templates in `templates/`, and in `static/` the vendored htmx
  2.0.11 and its SSE extension 2.2.4, `app.js`, `props.css` and the compiled `app.css`.
- `app.css` is committed. After changing Tailwind classes in a template or in `app.js`, run `make css`; it downloads the
  pinned Tailwind standalone CLI on first use. Running the game needs no CSS tooling.
- There is no npm and no client framework. The npm dependency tree needed constant security upgrades, and a client
  framework duplicated the Python game model in TypeScript. Adding either back reopens this decision.

## Pre-commit Hook

To automatically run code formatting and import fixes before each commit, you can set up a Git pre-commit hook:

1. Copy `scripts/pre-commit` to `.git/hooks/pre-commit` (.git is probably a hidden folder)
2. Make it executable if needed by security settings on your os

