#!/bin/sh
# Install DEVX tools on Linux: symlink launchers into ~/.local/bin.
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if ! command -v python3 >/dev/null 2>&1; then
    echo "error: DEVX needs Python 3.11+ (python3 not found on PATH)" >&2
    exit 1
fi

mkdir -p "$HOME/.local/bin"
for tool in devxc devx-build devx-pkg devx-fmt devx-test devx-lint devx-doc devx-lsp; do
    ln -sf "$DIR/$tool" "$HOME/.local/bin/$tool"
    chmod +x "$DIR/$tool"
done

echo "Installed devxc, devx-build, devx-pkg, devx-fmt, devx-test, devx-lint, devx-doc, devx-lsp -> $HOME/.local/bin"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "note: add ~/.local/bin to your PATH:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac
echo "try: devxc --version"
