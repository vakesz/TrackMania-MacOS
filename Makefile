.DEFAULT_GOAL := help
SHELL_SOURCES := $(shell find src/shell -type f \( -name '*.sh' -o -path 'src/shell/cli/trackmania-mac' \) -print)
EXTRA_SHELL_SOURCES := tests/test-cli.sh .github/scripts/ci-areas.sh .github/scripts/already-checked.sh

ifneq ($(RUNTIME),)
ifneq ($(words $(RUNTIME)),1)
$(error RUNTIME must be exactly one of: auto download build)
endif
ifeq ($(filter auto download build,$(RUNTIME)),)
$(error RUNTIME must be one of: auto download build)
endif
endif

.PHONY: help build package appbundle zip install play diag report configure doctor stop app setup check check-scripts check-lint check-python check-cli check-swift smoke

help:
	@echo 'make build       Build the pinned Wine runtime from source'
	@echo 'make package     Write runtime and source release archives'
	@echo 'make appbundle   Build and sign the native TrackMania Mac hub'
	@echo 'make zip         Create the distributable native hub .app.zip'
	@echo 'make install     Install the runtime, game and Applications launcher (RUNTIME=auto|download|build);'
	@echo '                  the app keeps the Python of a hub-installed launcher, or cannot start'
	@echo 'make play        Play with Competition Patch and all runtime fixes'
	@echo 'make diag        Play with session diagnostics, then report frame rate by game state'
	@echo '                  (diag and report follow TRACKMANIA_MAC_TITLE)'
	@echo 'make report      Report the last diagnostic session again'
	@echo 'make configure   Open the original graphics/settings launcher'
	@echo 'make doctor      Check the installed game and runtime'
	@echo 'make stop        Stop Wine processes in the selected prefix'
	@echo 'make app         Install the game app in Applications (it needs a bundled'
	@echo '                  Python, kept from a hub-installed launcher)'
	@echo 'make setup       Install runtime, prefix and DirectX without the game (RUNTIME=...)'
	@echo 'make check       Validate scripts and run offline regression tests'
	@echo '                  (check-scripts and check-swift run each half)'
	@echo 'make smoke       Run runtime regression probes in the selected prefix'

build:
	./src/shell/tools/build-runtime.sh

package:
	./src/shell/tools/build-runtime.sh --only package

appbundle:
	./src/shell/tools/package-app.sh appbundle

zip:
	./src/shell/tools/package-app.sh zip

install:
	$(if $(RUNTIME),TRACKMANIA_MAC_RUNTIME_SOURCE='$(RUNTIME)' )./src/shell/cli/install.sh

setup:
	$(if $(RUNTIME),TRACKMANIA_MAC_RUNTIME_SOURCE='$(RUNTIME)' )./src/shell/cli/trackmania-mac $@

play configure doctor stop app:
	./src/shell/cli/trackmania-mac $@

# The session log is the title's play log, written directly to the file.
diag report:
	@./src/shell/tools/diag.sh $@

check: check-scripts check-swift

# pytest-xdist workers. CI sets more than its core count: the tests mostly wait
# on subprocesses, so extra workers keep the runner busy.
PYTEST_WORKERS ?= auto
PYTEST_FLAGS ?=

# ShellCheck reads every file on its own, following the libraries it sources
# (-x), so the files are spread over a few processes. xargs fails if any fails.
SHELLCHECK_JOBS ?= 4

# CI runs each half as its own job, only when its files change
# (.github/scripts/ci-areas.sh decides). The three parts do not depend on each
# other, and CI runs them two at a time (make -j2).
check-scripts: check-lint check-python check-cli

check-lint:
	@command -v shellcheck >/dev/null 2>&1 || (echo 'error: shellcheck is required (brew install shellcheck on macOS)' >&2; exit 1)
	@echo 'shellcheck -x (all shell sources)'
	@printf '%s\n' $(SHELL_SOURCES) $(EXTRA_SHELL_SOURCES) | xargs -n 1 -P $(SHELLCHECK_JOBS) shellcheck -x
	@command -v uv >/dev/null 2>&1 || (echo 'error: uv is required (https://docs.astral.sh/uv/)' >&2; exit 1)
	uv run --frozen --group lint ruff check src tests
	uv run --frozen --group lint ruff format --check src tests
	uv run --frozen --group typecheck mypy

check-python:
	@command -v uv >/dev/null 2>&1 || (echo 'error: uv is required (https://docs.astral.sh/uv/)' >&2; exit 1)
	uv run --frozen --group test pytest -q -n $(PYTEST_WORKERS) --dist worksteal $(PYTEST_FLAGS)

check-cli:
	./tests/test-cli.sh

check-swift:
	@command -v swiftlint >/dev/null 2>&1 || (echo 'error: swiftlint is required (brew install swiftlint on macOS)' >&2; exit 1)
	cd src/swift && swiftlint lint --strict --quiet
	swift test --package-path src/swift

smoke:
	@status=0; for probe in sync shaders x87 x87sidecar audio network tls10 connect msl-version app-bundles parallel-compile fonts display; do ./src/shell/tools/probes/smoke-$$probe.sh || status=1; done; exit $$status
