#!/bin/sh
set -eu

bin_dir="$HOME/.local/bin"
uninstall=false
while [ "$#" -gt 0 ]; do
    case "$1" in
        --bin-dir)
            [ "$#" -ge 2 ] && [ -n "$2" ] || { echo "--bin-dir requires a directory" >&2; exit 1; }
            bin_dir=$2
            shift 2
            ;;
        --uninstall) uninstall=true; shift ;;
        *) echo "Usage: $0 [--bin-dir DIR] [--uninstall]" >&2; exit 1 ;;
    esac
done

if [ "$uninstall" = false ]; then
    command -v python3 >/dev/null 2>&1 &&
        python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
        echo "agent-context-kit requires python3 3.11 or newer" >&2
        exit 1
    }
fi

repo_dir=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P)
source="$repo_dir/bin/agent-context-kit"
target="$bin_dir/agent-context-kit"

if [ "$uninstall" = true ]; then
    if [ -L "$target" ] && [ "$(readlink "$target")" = "$source" ]; then
        rm "$target"
        echo "Removed $target"
    else
        echo "No installer-owned symlink at $target; left untouched."
    fi
    echo "For config cleanup, run before uninstalling (or from this checkout):"
    printf '  "%s" remove --all\n' "$source"
    exit 0
fi

if [ -e "$target" ] || [ -L "$target" ]; then
    if [ ! -L "$target" ] || [ "$(readlink "$target")" != "$source" ]; then
        echo "Refusing to overwrite $target" >&2
        exit 1
    fi
else
    mkdir -p "$bin_dir"
    ln -s "$source" "$target"
fi

profile_dir="$HOME/.config/agent-context-kit"
profile="$profile_dir/profile.toml"
if [ -e "$profile" ] || [ -L "$profile" ]; then
    echo "Existing profile left untouched: $profile"
else
    mkdir -p "$profile_dir"
    cp "$repo_dir/profiles/example.toml" "$profile"
    if [ ! -e "$profile_dir/instructions.example.md" ] && [ ! -L "$profile_dir/instructions.example.md" ]; then
        cp "$repo_dir/profiles/instructions.example.md" "$profile_dir/instructions.example.md"
    fi
fi

printf 'Add "%s" to PATH if needed. Keep this checkout in place.\n' "$bin_dir"
printf 'Edit "%s", then run:\n' "$profile"
printf '  "%s" plan\n  "%s" apply\n' "$target" "$target"
