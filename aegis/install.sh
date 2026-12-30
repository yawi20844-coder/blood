#!/bin/sh
# Install Aegis on Linux: symlink the launcher into ~/.local/bin.
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if ! command -v python3 >/dev/null 2>&1; then
    echo "error: Aegis needs Python 3.11+ (python3 not found on PATH)" >&2
    exit 1
fi

mkdir -p "$HOME/.local/bin"
ln -sf "$DIR/aegis" "$HOME/.local/bin/aegis"
chmod +x "$DIR/aegis"

echo "Installed: $HOME/.local/bin/aegis -> $DIR/aegis"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "note: add ~/.local/bin to your PATH:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac
echo "try: aegis --version"
