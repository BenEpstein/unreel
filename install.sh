#!/bin/bash
# curl -fsSL https://raw.githubusercontent.com/BenEpstein/unreel/main/install.sh | bash
# Hebrew too: curl -fsSL https://raw.githubusercontent.com/BenEpstein/unreel/main/install.sh | bash -s -- --with-hebrew
set -euo pipefail

# The same listing `unreel update` reads (src/unreel/update.py). UNREEL_RELEASES points it at a listing on disk, for tests.
RELEASES="${UNREEL_RELEASES:-https://api.github.com/repos/BenEpstein/unreel/releases}"
# The uv proven with this script. A uv already on PATH is used as it is.
UV_INSTALLER="https://astral.sh/uv/0.13.10/install.sh"
# uv reads no .python-version for a tool: without --python it takes whatever Python it finds.
PYTHON=3.13
# The models setup downloads (src/unreel/setup.py), and about 0.6 GB for uv, Python and unreel's packages.
NEEDED_MB=2200
NEEDED_MB_HEBREW=5200

refuse() {
	echo "install refused: $*" >&2
	exit 1
}

# All in a function, so a download cut off midway through `curl | bash` runs nothing.
main() {
	hebrew=0
	case "$#:${1:-}" in
	0:) ;;
	1:--with-hebrew) hebrew=1 ;;
	*) refuse "unknown arguments: $*. The only one is --with-hebrew" ;;
	esac

	[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] ||
		refuse "unreel runs on a Mac with Apple silicon, and this is $(uname -s) $(uname -m)"

	needed_mb=$NEEDED_MB
	[ "$hebrew" = 0 ] || needed_mb=$NEEDED_MB_HEBREW
	free_mb=$(df -Pk "$HOME" | awk 'NR == 2 { print int($4 / 1024) }')
	[ "$free_mb" -ge "$needed_mb" ] ||
		refuse "it needs $needed_mb MB free in $HOME, and that disk has $free_mb MB. Free $((needed_mb - free_mb)) MB, then run this again"
	echo "disk: $needed_mb MB needed, $free_mb MB free"

	releases=$(curl -fsSL "$RELEASES") || refuse "cannot read the releases at $RELEASES, said above"
	# GitHub lists the newest release first. Pass over releases with no wheel, like tools-1, as `unreel update` does.
	wheels=$(printf '%s\n' "$releases" | grep -Eo '"browser_download_url": *"[^"]*/unreel-[^/"]*-py3-none-any\.whl"') ||
		refuse "no release at $RELEASES holds an unreel wheel"
	wheel=$(printf '%s\n' "$wheels" | sed -n '1s/.*"\([^"]*\)"$/\1/p')
	# Beside the wheel, the release's uv.lock without yt-dlp and what only it needs, as `unreel update` takes it.
	constraints="${wheel%-py3-none-any.whl}-constraints.txt"
	case $releases in
	*"\"$constraints\""*) ;;
	*) refuse "the release of $wheel holds no ${constraints##*/}" ;;
	esac

	shell_path=$PATH
	# Where uv's installer puts uv, found on a second run before the shell has read the PATH line it added.
	PATH="$PATH:$HOME/.local/bin"
	if ! command -v uv >/dev/null; then
		echo "uv: installing from $UV_INSTALLER"
		curl -fsSL "$UV_INSTALLER" | UV_INSTALL_DIR="$HOME/.local/bin" sh
	fi

	# The plugin's MCP server and the apps' setup run ~/.local/bin/unreel, wherever uv's own settings would put it.
	bin="$HOME/.local/bin"
	echo "unreel: installing $wheel"
	UV_TOOL_BIN_DIR="$bin" uv tool install --python "$PYTHON" --managed-python -c "$constraints" "unreel @ $wheel"
	# With the shell's own PATH, or uv sees the folder added above and leaves the shell's files as they are.
	# A second run before a new terminal: the files have the line, this shell has not read it, and uv fails saying so.
	if ! said=$(PATH="$shell_path" UV_TOOL_BIN_DIR="$bin" "$(command -v uv)" tool update-shell 2>&1); then
		case $said in
		*"configuration files are already up-to-date"*) ;;
		*) refuse "uv tool update-shell could not put $bin on your shell's PATH: $said" ;;
		esac
	fi
	printf '%s\n' "$said"
	unreel="$bin/unreel"
	if [ "$hebrew" = 1 ]; then
		"$unreel" setup --with-hebrew
	else
		"$unreel" setup
	fi
	echo "Open a new terminal, and \`unreel\` works there."
}

main "$@"
