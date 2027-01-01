#!/bin/bash
set -euo pipefail

RELEASES="${UNREEL_RELEASES:-https://api.github.com/repos/BenEpstein/unreel/releases}"
UV_INSTALLER="https://astral.sh/uv/0.13.10/install.sh"
# uv reads no .python-version for a tool: without --python it takes whatever Python it finds.
PYTHON=3.13
NEEDED_MB=2200
NEEDED_MB_HEBREW=5200

refuse() {
	echo "install refused: $*" >&2
	exit 1
}

# bash runs a piped script as it arrives, so one cut off midway would run in part.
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
	# GitHub lists the newest release first.
	wheels=$(printf '%s\n' "$releases" | grep -Eo '"browser_download_url": *"[^"]*/unreel-[^/"]*-py3-none-any\.whl"') ||
		refuse "no release at $RELEASES holds an unreel wheel"
	wheel=$(printf '%s\n' "$wheels" | sed -n '1s/.*"\([^"]*\)"$/\1/p')
	constraints="${wheel%-py3-none-any.whl}-constraints.txt"
	case $releases in
	*"\"$constraints\""*) ;;
	*) refuse "the release of $wheel holds no ${constraints##*/}" ;;
	esac

	shell_path=$PATH
	PATH="$PATH:$HOME/.local/bin"
	if ! command -v uv >/dev/null; then
		echo "uv: installing from $UV_INSTALLER"
		curl -fsSL "$UV_INSTALLER" | UV_INSTALL_DIR="$HOME/.local/bin" sh
	fi

	bin="$HOME/.local/bin"
	echo "unreel: installing $wheel"
	UV_TOOL_BIN_DIR="$bin" uv tool install --python "$PYTHON" --managed-python -c "$constraints" "unreel @ $wheel"
	# uv leaves the shell's files alone when PATH has the folder, and fails when they have a line this shell has not read.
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
