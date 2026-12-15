SHELL := /bin/bash

# Check if we're running FROM bash if on windows
ifeq ($(OS),Windows_NT)
BASH_TEST := $(shell where bash)
ifeq ($(BASH_TEST),)
$(error ERROR: Bash not found. This Makefile requires bash to be installed and available in PATH)
endif
endif


# Cross-platform detection of venv python (prefers POSIX venv, then Windows venv, falls back to system python)
VENV_PY := $(shell if [ -f back_end/.venv/bin/python ]; then echo back_end/.venv/bin/python; elif [ -f back_end/.venv/Scripts/python.exe ]; then echo back_end/.venv/Scripts/python.exe; else echo python; fi)
VENV_PY := $(shell if [ -f back_end/.venv/bin/python ]; then echo back_end/.venv/bin/python; elif [ -f back_end/.venv/Scripts/python.exe ]; then echo back_end/.venv/Scripts/python.exe; else echo python; fi)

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
WEB_DIR := back_end/src/app/web

.PHONY: help css format format-backend run run-backend install install-backend fix-imports pre-commit

help:
	@echo "make css               - rebuild the web front end stylesheet with the pinned Tailwind standalone CLI"
	@echo "make format            - format the backend"
	@echo "make format-backend    - format backend with ruff"
	@echo "make fix-imports       - fix imports in back_end/src (replace 'from backend.src' with 'from src')"
	@echo "make install           - install backend dependencies"
	@echo "make install-backend   - install backend dependencies (creates back_end/.venv, prefers uv sync)"
	@echo "make pre-commit        - run fix-imports and format (good for pre-commit hook)"
	@echo "make run               - start the server, which serves the game at http://127.0.0.1:8000"
	@echo "make run-backend       - start backend (tries common scripts/commands)"

css: $(TAILWIND_BIN)
	"./$(TAILWIND_BIN)" --input $(WEB_DIR)/tailwind.css --output $(WEB_DIR)/static/app.css --minify

$(TAILWIND_BIN):
	@echo "Downloading Tailwind standalone CLI $(TAILWIND_VERSION)..."
	mkdir -p $(TAILWIND_DIR)
	curl -sSfL -o $@ https://github.com/tailwindlabs/tailwindcss/releases/download/$(TAILWIND_VERSION)/$(TAILWIND_ASSET)
	chmod +x $@

format: format-backend

format-backend:
	@echo "Formatting backend with ruff..."
	$(VENV_PY) -m ruff check back_end/src --output-format=full --fix

pre-commit:
	@echo "Running pre-commit tasks..."
	bash -c '"$(MAKE)" fix-imports & "$(MAKE)" format'
	cd back_end && \
	uv run mypy src --config-file=pyproject.toml && \
	uv run pytest tests

fix-imports:
	@echo "Fixing and linting imports in back_end/src and back_end/tests..."
	@cd back_end && \
	if [ -d "src" ]; then \
	  find src tests -name "*.py" -type f -exec grep -l -E "from (backend|back_end)\.src" {} \; | while read -r file; do \
	    echo "Fixing imports in $$file"; \
	    sed -i.bak -E 's/from (backend|back_end)\.src/from src/g' "$$file" && rm -f "$$file.bak"; \
	  done && echo "Import fix completed" || echo "No files found with backend/back_end.src imports"; \
	else \
	  echo "Error: src directory not found in back_end/"; \
	fi && \
	if [ -f ".venv/Scripts/lint-imports.exe" ]; then \
	  ./.venv/Scripts/lint-imports.exe; \
	elif [ -f ".venv/bin/lint-imports" ]; then \
	  ./.venv/bin/lint-imports; \
	else \
	  echo "lint-imports not found"; \
	fi

# Run targets
run: run-backend

run-backend:
	@echo "Starting backend..."
	@cd back_end && \
	if [ -f ".venv/bin/python" ]; then \
		. .venv/bin/activate && python start_server.py; \
	elif [ -f ".venv/Scripts/activate" ]; then \
		. .venv/Scripts/activate && python start_server.py; \
	else \
		echo "Virtual environment not found. Run 'make install-backend' first."; \
	fi

install: install-backend

install-backend:
	@echo "Installing backend dependencies (installing uv and running uv sync)..."
	@cd back_end && \
	if [ -f ".venv/bin/python" ]; then PY=".venv/bin/python"; elif [ -f ".venv/Scripts/python.exe" ]; then PY=".venv/Scripts/python.exe"; else python -m venv .venv && PY=".venv/bin/python"; fi; \
	$${PY} -m pip install uv || echo "pip install uv failed"; \
	$${PY} -m uv sync || echo "uv sync failed"
