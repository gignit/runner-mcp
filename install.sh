#!/usr/bin/env sh
# runner-mcp installer.
#
# The ONLY supported install method. Run it directly:
#
#     curl -fsSL https://github.com/gignit/runner-mcp/releases/latest/download/install.sh | sh
#
# or pin a version:
#
#     curl -fsSL https://github.com/gignit/runner-mcp/releases/download/v1.5.0/install.sh | sh
#
# What it does:
#   1. Detects OS + arch (uname) and selects the matching release tarball.
#   2. Downloads runner-mcp-<version>-<os>-<arch>.tar.gz from GitHub Releases
#      (verifying its SHA-256 against SHA256SUMS), OR uses a local artifact
#      dir when RUNNER_MCP_DIST is set (this is how `make install` dogfoods
#      the installer without going through GitHub).
#   3. Installs the payload into the XDG data dir
#      ($XDG_DATA_HOME/runner-mcp, default ~/.local/share/runner-mcp).
#   4. Symlinks the CLIs (runner-cli, runnerlog) into ~/.local/bin.
#   5. Registers the MCP server with whatever supported agents are present
#      (opencode, Claude Code, Codex, Copilot, Grok, VS Code / Cursor), repairing any
#      existing registration whose server script no longer exists (e.g. one
#      left behind by an older install layout).
#
# Environment overrides:
#   RUNNER_MCP_VERSION   version/tag to install (default: baked-in version).
#   RUNNER_MCP_DIST      local dir containing the built tarball + SHA256SUMS
#                        (skips the GitHub download; used by `make install`).
#   XDG_DATA_HOME        install location root (default ~/.local/share).
#   RUNNER_MCP_NO_REGISTER  if set, skip agent registration.
#
# POSIX sh only -- no bashisms -- so it runs the same on macOS and Linux.

set -eu

# --- Version (stamped by `make release`; default for from-checkout runs) -----
RUNNER_MCP_VERSION="${RUNNER_MCP_VERSION:-1.5.0}"

REPO="gignit/runner-mcp"
TOOL="runner-mcp"

# --- Pretty output -----------------------------------------------------------
info() { printf '  %s\n' "$*"; }
step() { printf '> %s\n' "$*"; }
ok()   { printf '+ %s\n' "$*"; }
warn() { printf '! %s\n' "$*" >&2; }
die()  { printf 'x %s\n' "$*" >&2; exit 1; }

# --- Detect OS / arch --------------------------------------------------------
detect_platform() {
  os="$(uname -s)"
  arch="$(uname -m)"
  case "$os" in
    Linux)  os="linux" ;;
    Darwin) os="darwin" ;;
    *) die "unsupported OS: $os (runner-mcp supports Linux and macOS)" ;;
  esac
  case "$arch" in
    x86_64|amd64)  arch="amd64" ;;
    arm64|aarch64) arch="arm64" ;;
    *) die "unsupported architecture: $arch (supported: amd64, arm64)" ;;
  esac
  PLATFORM="${os}-${arch}"
}

# --- Dependency checks -------------------------------------------------------
need() { command -v "$1" >/dev/null 2>&1; }

# Platform-aware "how to install <pkg>" suggestion.
install_hint() {
  pkg="$1"
  case "$(uname -s)" in
    Darwin) printf 'brew install %s' "$pkg" ;;
    Linux)
      if   need apt-get; then printf 'sudo apt-get install -y %s' "$pkg"
      elif need dnf;     then printf 'sudo dnf install -y %s' "$pkg"
      elif need pacman;  then printf 'sudo pacman -S %s' "$pkg"
      elif need apk;     then printf 'sudo apk add %s' "$pkg"
      elif need zypper;  then printf 'sudo zypper install -y %s' "$pkg"
      else printf 'install %s with your package manager' "$pkg"
      fi ;;
    *) printf 'install %s' "$pkg" ;;
  esac
}

check_deps() {
  [ -x /bin/bash ] || die "/bin/bash required"
  python3 -c 'import sqlite3,sys;sys.exit(sys.version_info < (3,10))' || die "Python 3.10+ with sqlite3 required"
  need tar || die "tar required"
  need sha256sum || need shasum || die "sha256sum or shasum required"
}

# --- Paths (XDG) -------------------------------------------------------------
data_home() {
  if [ -n "${XDG_DATA_HOME:-}" ]; then printf '%s' "$XDG_DATA_HOME"
  else printf '%s' "$HOME/.local/share"; fi
}

PREFIX=${RUNNER_MCP_PREFIX-runner}
case "$PREFIX" in
  ''|[!a-z]*|*[!a-z0-9]*) die "invalid Runner prefix" ;;
esac
[ "${#PREFIX}" -le 20 ] || die "Runner prefix too long"
INSTALL_DIR="$(data_home)/$PREFIX-mcp"
BIN_DIR="$HOME/.local/bin"

# --- Fetch + verify the payload ---------------------------------------------
fetch_payload() {
  WORKDIR="$(mktemp -d)"
  trap 'rm -rf "$WORKDIR"' EXIT

  if [ -n "${RUNNER_MCP_DIST:-}" ]; then
    # Local artifact dir (make install path).
    step "Using local artifact dir: $RUNNER_MCP_DIST"
    cp "$RUNNER_MCP_DIST/SHA256SUMS" "$WORKDIR/SHA256SUMS" || die "SHA256SUMS unavailable"
  else
    # GitHub Releases. Build a direct download URL -- a pinned version uses
    # the tag path; "latest" uses the latest-release redirect path.
    if [ "$RUNNER_MCP_VERSION" = "latest" ]; then
      base="https://github.com/$REPO/releases/latest/download"
    else
      base="https://github.com/$REPO/releases/download/v${RUNNER_MCP_VERSION}"
    fi
    download "$base/SHA256SUMS" "$WORKDIR/SHA256SUMS" || die "SHA256SUMS unavailable"
  fi
  if [ "$RUNNER_MCP_VERSION" = latest ]; then
    RUNNER_MCP_VERSION=$(sed -n "s/^.*  ${TOOL}-\([0-9.]*\)-${PLATFORM}\.tar\.gz$/\1/p" "$WORKDIR/SHA256SUMS")
  fi
  case "$RUNNER_MCP_VERSION" in ""|*[!0-9.]*) die "expected one numeric Runner version" ;; esac
  tarball="${TOOL}-${RUNNER_MCP_VERSION}-${PLATFORM}.tar.gz"
  if [ -n "${RUNNER_MCP_DIST:-}" ]; then
    cp "$RUNNER_MCP_DIST/$tarball" "$WORKDIR/$tarball" || die "artifact not found: $tarball"
  else
    step "Downloading $tarball from GitHub Releases"
    download "$base/$tarball" "$WORKDIR/$tarball" || die "failed to download $tarball"
  fi

  verify_checksum "$WORKDIR" "$tarball"

  step "Extracting payload"
  mkdir -p "$(dirname "$INSTALL_DIR")"
  staging=$(mktemp -d "$INSTALL_DIR.stage.XXXXXX")
  trap 'rm -rf "$WORKDIR" "$staging"' EXIT
  tar -xzf "$WORKDIR/$tarball" -C "$staging" --strip-components=1
  [ -f "$staging/bin/runner-cli" ] || die "incomplete payload"
  printf '%s\n' "$PREFIX" > "$staging/PREFIX"
  python3 -B "$staging/core/server.py" </dev/null || die "invalid server payload"
  python3 -c 'import sys;print(sys.executable)' > "$staging/python.path"
  # Only installations with this marker keep all mutable state outside the payload.
  touch "$staging/.runner-payload"
  previous="$INSTALL_DIR.previous.$$"
  [ ! -e "$previous" ] && [ ! -L "$previous" ] || die "backup path exists"
  if [ -d "$INSTALL_DIR" ]; then
    mv "$INSTALL_DIR" "$previous"
  fi
  if ! mv "$staging" "$INSTALL_DIR"; then
    [ ! -d "$previous" ] || mv "$previous" "$INSTALL_DIR"
    die "payload activation failed"
  fi
  if [ -f "$previous/.runner-payload" ] && [ ! -L "$previous" ]; then
    rm -rf "$previous" || warn "Could not remove previous payload at $previous"
  elif [ -d "$previous" ]; then
    info "Previous installation retained at $previous"
  fi
}

download() {
  url="$1"; out="$2"
  if need curl; then
    curl -fsSL "$url" -o "$out"
  elif need wget; then
    wget -qO "$out" "$url"
  else
    die "need curl or wget to download release artifacts"
  fi
}

verify_checksum() {
  dir="$1"; file="$2"
  [ -f "$dir/SHA256SUMS" ] || { die "no SHA256SUMS"; }
  step "Verifying checksum"
  expected="$(awk -v file="$file" '$2 == file {print $1}' "$dir/SHA256SUMS")"
  [ -n "$expected" ] || { die "no checksum entry for $file"; }
  if need sha256sum;   then actual="$(sha256sum "$dir/$file" | awk '{print $1}')"
  elif need shasum;    then actual="$(shasum -a 256 "$dir/$file" | awk '{print $1}')"
  else die "checksum verifier unavailable"; fi
  [ "$expected" = "$actual" ] || die "checksum mismatch for $file (expected $expected, got $actual)"
  ok "Checksum verified"
}

# --- Symlink CLIs onto PATH --------------------------------------------------
# `runner-cli` is the companion TUI for watching/managing runs; `runnerlog`
# is the script-instrumentation helper. (The MCP server itself is launched by
# agents directly from core/server.py and is not a PATH command.)
link_clis() {
  step "Linking CLIs into $BIN_DIR"
  mkdir -p "$BIN_DIR"
  for spec in "$PREFIX-cli:bin/runner-cli" "${PREFIX}log:lib/runnerlog"; do
    link="${spec%%:*}"
    target="$INSTALL_DIR/${spec#*:}"
    if [ -e "$target" ]; then
      chmod +x "$target" 2>/dev/null || true
      if ! links_into_install "$BIN_DIR/$link"; then
        ln -s "$target" "$BIN_DIR/$link"
      fi
      ok "Linked $BIN_DIR/$link"
    fi
  done
  case ":$PATH:" in
    *":$BIN_DIR:"*) : ;;
    *) warn "$BIN_DIR is not on your PATH; add it to your shell profile:"
       warn "    export PATH=\"$BIN_DIR:\$PATH\"" ;;
  esac
}

# --- Agent registration ------------------------------------------------------
register_agents() {
  [ -z "${RUNNER_MCP_NO_REGISTER:-}" ] || return 0
  python3 "$INSTALL_DIR/core/register.py"
}

links_into_install() {
  [ -L "$1" ] || return 1
  tgt="$(readlink "$1" 2>/dev/null || true)"
  case "${1##*/}" in
    "$PREFIX-cli") [ "$tgt" = "$INSTALL_DIR/bin/runner-cli" ] ;;
    "${PREFIX}log") [ "$tgt" = "$INSTALL_DIR/lib/runnerlog" ] ;;
    *) return 1 ;;
  esac
}

uninstall() {
  printf '\n'
  step "Uninstalling $TOOL"
  [ -n "$DO_REMOVE" ] || warn "DRY RUN -- nothing will be removed. Re-run with --yes to proceed."
  printf '\n'

  if [ -d "$INSTALL_DIR" ] && { [ ! -f "$INSTALL_DIR/.runner-payload" ] || [ -L "$INSTALL_DIR" ]; }; then
    die "Preserving unmarked or linked directory $INSTALL_DIR. Use its original uninstaller."
  fi
  if [ -n "$DO_REMOVE" ] && [ -z "${RUNNER_MCP_NO_REGISTER:-}" ] && [ -f "$INSTALL_DIR/core/register.py" ]; then
    python3 "$INSTALL_DIR/core/register.py" --remove || registration_failed=1
  fi
  # 1. install dir
  if [ -d "$INSTALL_DIR" ]; then
    if [ -n "$DO_REMOVE" ]; then rm -rf "$INSTALL_DIR" && ok "removed $INSTALL_DIR"
    else info "would remove $INSTALL_DIR (program files)"; fi
  else
    info "install dir not found: $INSTALL_DIR"
  fi

  # 2. CLI symlinks (only if they point into our install dir)
  for name in "$PREFIX-cli" "${PREFIX}log"; do
    link="$BIN_DIR/$name"
    if links_into_install "$link"; then
      if [ -n "$DO_REMOVE" ]; then rm -f "$link" && ok "removed symlink $link"
      else info "would remove symlink $link"; fi
    elif [ -e "$link" ] || [ -L "$link" ]; then
      warn "$link does not point into our install dir -- leaving it alone"
    fi
  done

  printf '\n'
  if [ -n "$DO_REMOVE" ]; then
    ok "$TOOL uninstalled."
    info "Per-project .$PREFIX/ run data was left untouched."
    if [ "$registration_failed" = 1 ]; then
      die "Some MCP registrations may remain. Check the client errors above and remove those entries manually."
    fi
  else
    warn "Dry run complete. Re-run with --yes to actually uninstall:"
    warn "    curl -fsSL <install.sh-url> | sh -s -- --uninstall --yes"
  fi
  printf '\n'
}

# --- Main --------------------------------------------------------------------
do_install() {
  printf '\n'
  step "Installing $TOOL v$RUNNER_MCP_VERSION"
  detect_platform
  info "Platform: $PLATFORM"
  check_deps
  for name in "$PREFIX-cli" "${PREFIX}log"; do
    path="$BIN_DIR/$name"
    if [ -e "$path" ] || [ -L "$path" ]; then
      links_into_install "$path" || die "$path belongs to another installation. Move it before installing Runner."
    fi
  done
  fetch_payload
  link_clis
  register_agents || registration_failed=1
  printf '\n'
  ok "$TOOL v$RUNNER_MCP_VERSION installed to $INSTALL_DIR"
  info "CLIs: $BIN_DIR/$PREFIX-cli, $BIN_DIR/${PREFIX}log"
  if [ "$registration_failed" = 1 ]; then
    die "MCP registration incomplete. Fix the client errors above and rerun, or set RUNNER_MCP_NO_REGISTER=1 for a CLI-only install."
  fi
  info "Restart your agent (opencode/claude/codex/copilot/grok/VS Code) to load the MCP server."
  printf '\n'
}

# Arg parsing: default action is install. --uninstall switches to removal;
# --yes arms the actual deletion (otherwise uninstall is a dry run).
MODE="install"
registration_failed=0
DO_REMOVE=""
for arg in "$@"; do
  case "$arg" in
    --uninstall|-u) MODE="uninstall" ;;
    --yes|-y)       DO_REMOVE="1" ;;
    --help|-h)
      printf 'Usage: install.sh [--uninstall] [--yes]\n'
      printf '  (no args)      install or upgrade runner-mcp\n'
      printf '  --uninstall    remove runner-mcp (dry run unless --yes)\n'
      printf '  --yes          confirm the uninstall removal\n'
      exit 0 ;;
    *) warn "ignoring unknown argument: $arg" ;;
  esac
done

case "$MODE" in
  uninstall) uninstall ;;
  *)         do_install ;;
esac
