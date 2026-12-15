SHELL := /bin/bash

# Check if we're running FROM bash if on windows
ifeq ($(OS),Windows_NT)
BASH_TEST := $(shell where bash)
ifeq ($(BASH_TEST),)
$(error ERROR: Bash not found. This Makefile requires bash to be installed and available in PATH)
endif
endif


# Cross-platform detection of venv python (prefers POSIX venv, then Windows venv, falls back to system python)
VENV_PY := $(shell if [ -f .venv/bin/python ]; then echo .venv/bin/python; elif [ -f .venv/Scripts/python.exe ]; then echo .venv/Scripts/python.exe; else echo python; fi)

TAILWIND_VERSION := v4.3.5
TAILWIND_DIR := .tools/tailwindcss/$(TAILWIND_VERSION)
ifeq ($(OS),Windows_NT)
TAILWIND_ASSET := tailwindcss-windows-x64.exe
else
TAILWIND_OS := $(if $(filter Darwin,$(shell uname -s)),macos,linux)
TAILWIND_ARCH := $(if $(filter arm64 aarch64,$(shell uname -m)),arm64,x64)
TAILWIND_ASSET := tailwindcss-$(TAILWIND_OS)-$(TAILWIND_ARCH)
endif
TAILWIND_BIN := $(TAILWIND_DIR)/$(TAILWIND_ASSET)
WEB_DIR := src/app/web

.PHONY: help css format run install fix-imports pre-commit

help:
	@echo "make css               - rebuild the web front end stylesheet with the pinned Tailwind standalone CLI"
	@echo "make format            - lint and fix src with ruff"
	@echo "make fix-imports       - fix imports in src and tests (replace 'from backend.src' with 'from src') and lint them"
	@echo "make install           - install dependencies (uv sync into .venv)"
	@echo "make pre-commit        - run fix-imports, format, mypy and the tests (good for pre-commit hook)"
	@echo "make run               - start the server, which serves the game at http://127.0.0.1:8000"

css: $(TAILWIND_BIN)
	"./$(TAILWIND_BIN)" --input $(WEB_DIR)/tailwind.css --output $(WEB_DIR)/static/app.css --minify

$(TAILWIND_BIN):
	@echo "Downloading Tailwind standalone CLI $(TAILWIND_VERSION)..."
	mkdir -p $(TAILWIND_DIR)
	curl -sSfL -o $@ https://github.com/tailwindlabs/tailwindcss/releases/download/$(TAILWIND_VERSION)/$(TAILWIND_ASSET)
	chmod +x $@

format:
	@echo "Formatting with ruff..."
	$(VENV_PY) -m ruff check src --output-format=full --fix

pre-commit:
	@echo "Running pre-commit tasks..."
	bash -c '"$(MAKE)" fix-imports & "$(MAKE)" format'
	uv run mypy src --config-file=pyproject.toml && \
	uv run pytest tests

fix-imports:
	@echo "Fixing and linting imports in src and tests..."
	@find src tests -name "*.py" -type f -exec grep -l -E "from (backend|back_end)\.src" {} \; | while read -r file; do \
	  echo "Fixing imports in $$file"; \
	  sed -i.bak -E 's/from (backend|back_end)\.src/from src/g' "$$file" && rm -f "$$file.bak"; \
	done && echo "Import fix completed"; \
	if [ -f ".venv/Scripts/lint-imports.exe" ]; then \
	  ./.venv/Scripts/lint-imports.exe; \
	elif [ -f ".venv/bin/lint-imports" ]; then \
	  ./.venv/bin/lint-imports; \
	else \
	  echo "lint-imports not found"; \
	fi

run:
	@echo "Starting server..."
	@if [ -f ".venv/bin/python" ]; then \
		. .venv/bin/activate && python start_server.py; \
	elif [ -f ".venv/Scripts/activate" ]; then \
		. .venv/Scripts/activate && python start_server.py; \
	else \
		echo "Virtual environment not found. Run 'make install' first."; \
	fi

install:
	@command -v uv >/dev/null 2>&1 || { echo "uv not found: install it from https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }
	env -u VIRTUAL_ENV uv sync
