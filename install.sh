#!/bin/sh
# Install bbtui for the current user on macOS or Linux.
#
#   sh install.sh        download the latest release
#   sh install.sh FILE   install a local executable, .dmg or .AppImage
#
# BBTUI_INSTALL_DIR overrides the target directory (default ~/.local/bin).
set -eu

releases=https://github.com/grietzercs/bitbucket-tui/releases/latest/download
dir=${BBTUI_INSTALL_DIR:-$HOME/.local/bin}

fail() {
    echo "bbtui install: error: $*" >&2
    exit 1
}

mkdir -p "$dir" 2>/dev/null && [ -w "$dir" ] || fail "cannot write to $dir; set BBTUI_INSTALL_DIR to a directory you own"
tmp=$(mktemp -d "$dir/.bbtui.XXXXXX") || fail "cannot create a temporary directory in $dir"
trap '[ ! -d "$tmp/dmg" ] || hdiutil detach -quiet "$tmp/dmg" || true; rm -rf "$tmp"' EXIT

if [ $# -gt 0 ]; then
    asset=$(basename "$1")
    cp "$1" "$tmp/$asset" || fail "cannot read $1"
else
    case $(uname -s) in
        Darwin) os=macos ext=dmg ;;
        Linux) os=linux ext=AppImage ;;
        *) fail "unsupported system $(uname -s); on Windows use install.ps1" ;;
    esac
    case $(uname -m) in
        arm64 | aarch64) arch=arm64 ;;
        x86_64 | amd64) arch=x86_64 ;;
        *) fail "unsupported processor $(uname -m)" ;;
    esac
    # A shell running under Rosetta reports x86_64 on Apple silicon.
    [ "$os" = macos ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] && arch=arm64
    asset=bbtui-$os-$arch.$ext

    if command -v curl >/dev/null; then
        download() { curl -fsSL -o "$2" "$1"; }
    elif command -v wget >/dev/null; then
        download() { wget -qO "$2" "$1"; }
    else
        fail "missing dependency: curl or wget"
    fi
    if command -v sha256sum >/dev/null; then
        sha256() { sha256sum "$1"; }
    elif command -v shasum >/dev/null; then
        sha256() { shasum -a 256 "$1"; }
    else
        fail "missing dependency: sha256sum or shasum"
    fi

    echo "Downloading $asset"
    download "$releases/$asset" "$tmp/$asset" || fail "download failed: $releases/$asset"
    download "$releases/SHA256SUMS" "$tmp/SHA256SUMS" || fail "download failed: $releases/SHA256SUMS"
    expected=$(awk -v name="$asset" '$2 == name { print $1 }' "$tmp/SHA256SUMS")
    actual=$(sha256 "$tmp/$asset" | cut -d ' ' -f 1)
    [ -n "$expected" ] && [ "$expected" = "$actual" ] || fail "checksum mismatch for $asset"
fi

case $asset in
    *.dmg)
        mkdir "$tmp/dmg"
        hdiutil attach -quiet -nobrowse -readonly -mountpoint "$tmp/dmg" "$tmp/$asset" || fail "cannot open $asset"
        cp "$tmp/dmg/bbtui" "$tmp/bbtui"
        ;;
    *.AppImage)
        # Installing the executable inside it means bbtui does not need FUSE to start.
        chmod 755 "$tmp/$asset"
        (cd "$tmp" && "./$asset" --appimage-extract usr/bin/bbtui >/dev/null) || fail "cannot unpack $asset"
        mv "$tmp/squashfs-root/usr/bin/bbtui" "$tmp/bbtui"
        ;;
    *) [ "$asset" = bbtui ] || mv "$tmp/$asset" "$tmp/bbtui" ;;
esac
chmod 755 "$tmp/bbtui"
version=$("$tmp/bbtui" --version) ||
    fail "the executable does not run on this system (Linux needs glibc 2.28 or later; Alpine/musl is not supported)"
mv -f "$tmp/bbtui" "$dir/bbtui"
echo "Installed $version to $dir/bbtui"

case :$PATH: in
    *":$dir:"*) ;;
    *)
        line="export PATH=\"$dir:\$PATH\""
        case ${SHELL:-} in
            */zsh) profile=${ZDOTDIR:-$HOME}/.zshrc ;;
            */bash) if [ "$(uname -s)" = Darwin ]; then profile=$HOME/.bash_profile; else profile=$HOME/.bashrc; fi ;;
            */fish)
                profile=${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d/bbtui.fish
                line="fish_add_path \"$dir\""
                mkdir -p "$(dirname "$profile")"
                ;;
            *) profile=$HOME/.profile ;;
        esac
        if grep -qsF "$line" "$profile" || echo "$line" >>"$profile"; then
            echo "Added $dir to PATH in $profile; open a new terminal to use bbtui"
        else
            echo "bbtui install: warning: add $dir to PATH to run bbtui by name" >&2
        fi
        ;;
esac

"$dir/bbtui" --check || echo "bbtui install: warning: install the programs listed above to use those features" >&2
