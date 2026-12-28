# runner-mcp -- build / install / release
#
#   make build     Compile for THIS machine (Python MCP, Go TUI -> bin/).
#   make install   Build, stage a local release tarball, then run install.sh
#                  against it (dogfoods the exact installer users run).
#   make release   Cross-compile all targets, bundle tarballs (zips for
#                  Windows) + SHA256SUMS, stamp install.sh and install.ps1
#                  with the version, and publish a GitHub Release (gh release
#                  create). This is the only path that touches GitHub.
#
# POSIX-friendly; works on macOS (BSD tools) and Linux (GNU tools). On
# Windows, build and test with build.ps1 instead.

SHELL := /bin/sh

TOOL        := runner-mcp
VERSION     := $(shell cat VERSION)
REPO        := gignit/runner-mcp

ROOT        := $(shell pwd)
TUI_DIR     := $(ROOT)/tui
BIN_DIR     := $(ROOT)/bin
DIST_DIR    := $(ROOT)/dist

# Cross-compile matrix for `make release`.
PLATFORMS   := darwin-amd64 darwin-arm64 linux-amd64 linux-arm64
WIN_PLATFORMS := windows-amd64 windows-arm64

# This machine's platform (for `make install`).
HOST_OS     := $(shell uname -s | tr '[:upper:]' '[:lower:]' | sed 's/darwin/darwin/;s/linux/linux/')
HOST_ARCH   := $(shell uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/;s/arm64/arm64/')
HOST_PLATFORM := $(HOST_OS)-$(HOST_ARCH)

.PHONY: all build build-mcp build-tui clean install package release stage-host help check-deps _stage _stage_win

all: build

help:
	@echo "runner-mcp targets:"
	@echo "  build     Compile for this machine (Python catalog + bin/runner-cli)"
	@echo "  check     Run unit and MCP tests, shell checks and go vet"
	@echo "  doctor    Diagnose the checkout and available agent CLIs"
	@echo "  install   Build + run install.sh locally (dogfoods the installer)"
	@echo "  package   Check and build archives for all platforms without publishing"
	@echo "  release   Publish a clean, committed snapshot to GitHub"
	@echo "  clean     Remove build artifacts"

# ---------------------------------------------------------------------------
# Build (this machine)
# ---------------------------------------------------------------------------

build: build-mcp build-tui
	@echo "+ Built $(TOOL) v$(VERSION) for $(HOST_PLATFORM)"

build-mcp:
	@python3 -c 'from core.protocol import CATALOG; assert CATALOG'
	@echo "+ Python server and command catalog loaded"

.PHONY: test check doctor
test:
	python3 -B -m unittest discover -s tests
	cd tui && go test ./...

check: test build-mcp
	sh -n install.sh
	cd tui && go vet ./...

doctor:
	python3 core/runner_core.py diagnostics

build-tui:
	@echo "> Building TUI (Go -> bin/runner-cli)"
	@mkdir -p "$(BIN_DIR)"
	@cd "$(TUI_DIR)" && go build -o "$(BIN_DIR)/runner-cli" .
	@echo "+ TUI built at $(BIN_DIR)/runner-cli"

# ---------------------------------------------------------------------------
# Payload staging -- assemble the install tree + tarball for one platform.
#   $(1) = platform (os-arch); the Go binary must already exist at
#   $(BIN_DIR)/runner-cli-$(1).
# ---------------------------------------------------------------------------

# Stage the host payload using the already-built host binary, then tarball it.
stage-host: build
	@echo "> Staging host payload for $(HOST_PLATFORM)"
	@cp "$(BIN_DIR)/runner-cli" "$(BIN_DIR)/runner-cli-$(HOST_PLATFORM)"
	@$(MAKE) --no-print-directory _stage PLATFORM=$(HOST_PLATFORM)

# Use Python tarfile to keep macOS extended attributes out of Linux archives.
_stage:
	@test -n "$(PLATFORM)" || { echo "x _stage requires PLATFORM=os-arch"; exit 1; }
	@set -e; stage="$(DIST_DIR)/stage-$(PLATFORM)/$(TOOL)"; \
	rm -rf "$(DIST_DIR)/stage-$(PLATFORM)"; \
	mkdir -p "$$stage/core" "$$stage/lib" "$$stage/docs" "$$stage/bin"; \
	cp -R "$(ROOT)/core/." "$$stage/core/"; \
	cp -R "$(ROOT)/lib/."  "$$stage/lib/"; \
	cp -R "$(ROOT)/docs/." "$$stage/docs/"; \
	cp "$(ROOT)/LICENSE" "$(ROOT)/VERSION" "$$stage/"; \
	cp "$(BIN_DIR)/runner-cli-$(PLATFORM)" "$$stage/bin/runner-cli"; \
	chmod +x "$$stage/bin/runner-cli" "$$stage/lib/runnerlog" 2>/dev/null || true; \
	find "$$stage" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true; \
	mkdir -p "$(DIST_DIR)"; \
	( cd "$(DIST_DIR)/stage-$(PLATFORM)" && python3 -m tarfile -c "$(DIST_DIR)/$(TOOL)-$(VERSION)-$(PLATFORM).tar.gz" "$(TOOL)" ); \
	rm -rf "$(DIST_DIR)/stage-$(PLATFORM)"; \
	echo "+ Staged $(DIST_DIR)/$(TOOL)-$(VERSION)-$(PLATFORM).tar.gz"

# Internal: the Windows payload -- the same tree as _stage, runner-cli.exe,
# zipped (install.ps1 extracts it with Expand-Archive). Zipped with Python's
# zipfile (python3 is a runtime requirement anyway), so no zip(1) needed.
_stage_win:
	@test -n "$(PLATFORM)" || { echo "x _stage_win requires PLATFORM=windows-arch"; exit 1; }
	@set -e; stage="$(DIST_DIR)/stage-$(PLATFORM)/$(TOOL)"; \
	rm -rf "$(DIST_DIR)/stage-$(PLATFORM)"; \
	mkdir -p "$$stage/core" "$$stage/lib" "$$stage/docs" "$$stage/bin"; \
	cp -R "$(ROOT)/core/." "$$stage/core/"; \
	cp -R "$(ROOT)/lib/."  "$$stage/lib/"; \
	cp -R "$(ROOT)/docs/." "$$stage/docs/"; \
	cp "$(ROOT)/LICENSE" "$(ROOT)/VERSION" "$$stage/"; \
	cp "$(BIN_DIR)/runner-cli-$(PLATFORM).exe" "$$stage/bin/runner-cli.exe"; \
	find "$$stage" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true; \
	mkdir -p "$(DIST_DIR)"; \
	rm -f "$(DIST_DIR)/$(TOOL)-$(VERSION)-$(PLATFORM).zip"; \
	( cd "$(DIST_DIR)/stage-$(PLATFORM)" && python3 -m zipfile -c "$(DIST_DIR)/$(TOOL)-$(VERSION)-$(PLATFORM).zip" "$(TOOL)" ); \
	rm -rf "$(DIST_DIR)/stage-$(PLATFORM)"; \
	echo "+ Staged $(DIST_DIR)/$(TOOL)-$(VERSION)-$(PLATFORM).zip"

# ---------------------------------------------------------------------------
# Install (dogfood the real installer against a locally-built artifact)
# ---------------------------------------------------------------------------

# Keep the manifest valid when a local installation follows a full build.
define checksums
	@cd "$(DIST_DIR)" && set -- $(TOOL)-$(VERSION)-*.tar.gz && \
		for zip in $(TOOL)-$(VERSION)-*.zip; do \
			if [ -f "$$zip" ]; then set -- "$$@" "$$zip"; fi; \
		done && \
		if command -v sha256sum >/dev/null 2>&1; then sha256sum "$$@"; else shasum -a 256 "$$@"; fi > SHA256SUMS
endef

install: stage-host
	$(checksums)
	@echo "> Running install.sh against local dist (RUNNER_MCP_DIST=$(DIST_DIR))"
	@RUNNER_MCP_PREFIX="$$(cat INSTALL_PREFIX)" RUNNER_MCP_DIST="$(DIST_DIR)" RUNNER_MCP_VERSION="$(VERSION)" sh "$(ROOT)/install.sh"

# ---------------------------------------------------------------------------
# Release (cross-compile everything + publish to GitHub)
# ---------------------------------------------------------------------------

package: check
	@echo "> Cross-compiling TUI for: $(PLATFORMS)"
	@mkdir -p "$(BIN_DIR)" "$(DIST_DIR)"
	@rm -f "$(DIST_DIR)"/*.tar.gz "$(DIST_DIR)"/*.zip "$(DIST_DIR)/SHA256SUMS"
	@for p in $(PLATFORMS); do \
		os="$${p%-*}"; arch="$${p#*-}"; \
		echo "  - $$p"; \
		( cd "$(TUI_DIR)" && GOOS="$$os" GOARCH="$$arch" CGO_ENABLED=0 go build -o "$(BIN_DIR)/runner-cli-$$p" . ) || exit 1; \
		$(MAKE) --no-print-directory _stage PLATFORM=$$p || exit 1; \
	done
	@for p in $(WIN_PLATFORMS); do \
		os="$${p%-*}"; arch="$${p#*-}"; \
		echo "  - $$p"; \
		( cd "$(TUI_DIR)" && GOOS="$$os" GOARCH="$$arch" CGO_ENABLED=0 go build -o "$(BIN_DIR)/runner-cli-$$p.exe" . ) || exit 1; \
		$(MAKE) --no-print-directory _stage_win PLATFORM=$$p || exit 1; \
	done
	$(checksums)
	@echo "> Stamping install.sh and install.ps1 with version $(VERSION)"
	@sed 's/^RUNNER_MCP_VERSION="$${RUNNER_MCP_VERSION:-[0-9.]*}"/RUNNER_MCP_VERSION="$${RUNNER_MCP_VERSION:-$(VERSION)}"/' install.sh > "$(DIST_DIR)/install.sh"
	@chmod +x "$(DIST_DIR)/install.sh"
	@sed 's/} else { "[0-9.]*" })/} else { "$(VERSION)" })/' install.ps1 > "$(DIST_DIR)/install.ps1"

# Only package the committed tree for publication. Ignored files in a
# developer checkout must never be included in the published archives.
release: check-deps
	@set -eu; \
	changes=$$(git status --porcelain); test -z "$$changes" || { echo "Commit or set aside local changes before release"; exit 1; }; \
	commit=$$(git rev-parse HEAD); tag="v$(VERSION)"; \
	remote=$$(git ls-remote "https://github.com/$(REPO).git" "refs/tags/$$tag" "refs/tags/$$tag^{}"); \
	if [ -n "$$remote" ] && [ "$$(printf '%s\n' "$$remote" | tail -1 | cut -f1)" != "$$commit" ]; then \
		echo "$$tag already points to a different commit"; exit 1; \
	fi; \
	tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	git archive --format=tar -o "$$tmp/src.tar" "$$commit"; \
	tar -xf "$$tmp/src.tar" -C "$$tmp"; \
	$(MAKE_COMMAND) --no-print-directory -C "$$tmp" package; \
	gh release create "$$tag" --repo "$(REPO)" --target "$$commit" \
		"$$tmp/dist/"*.tar.gz "$$tmp/dist/"*.zip "$$tmp/dist/SHA256SUMS" "$$tmp/dist/install.sh" "$$tmp/dist/install.ps1" \
		--title "$(TOOL) $$tag" --notes "Install on macOS or Linux with curl -fsSL https://github.com/$(REPO)/releases/download/$$tag/install.sh | sh. On Windows use irm https://github.com/$(REPO)/releases/download/$$tag/install.ps1 | iex"
	@echo "+ Released v$(VERSION)"

check-deps:
	@command -v go   >/dev/null 2>&1 || { echo "x go is required for release"; exit 1; }
	@command -v gh   >/dev/null 2>&1 || { echo "x gh (GitHub CLI) is required for release"; exit 1; }

clean:
	@rm -rf "$(BIN_DIR)" "$(DIST_DIR)"
	@echo "+ Cleaned build artifacts"
