PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin
# Pass the project-local .env (gitignored) to the app if it exists.
ENVFILE := $(if $(wildcard .env),--env-file .env,)

# Where install.sh puts the executable.
INSTALL_DIR := $(or $(BBTUI_INSTALL_DIR),$(HOME)/.local/bin)

.PHONY: install run demo test package install-global clean
.DELETE_ON_ERROR:

$(BIN)/bbtui: pyproject.toml
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e '.[dev]'
	@touch $@

install: $(BIN)/bbtui

run: install
	$(BIN)/bbtui $(ENVFILE) $(ARGS)

demo: install
	$(BIN)/bbtui --demo $(ARGS)

test: install
	$(BIN)/python -m pytest -q $(ARGS)

package: dist/bbtui

dist/bbtui: pyproject.toml install.sh $(shell find bbtui packaging tests -type f -not -name '*.pyc')
	@command -v uv >/dev/null || { echo "missing dependency: uv (https://docs.astral.sh/uv/)" >&2; exit 1; }
	uv run --no-project packaging/build.py

install-global: $(INSTALL_DIR)/bbtui

$(INSTALL_DIR)/bbtui: dist/bbtui install.sh
	sh install.sh dist/bbtui

clean:
	rm -rf $(VENV) .pytest_cache build dist *.egg-info
