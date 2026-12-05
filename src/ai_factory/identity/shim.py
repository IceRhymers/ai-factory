"""The `gh` shim: a script named `gh`, first on the factory host's `PATH`,
that runs the real `gh` as the factory's App.

It names its factory, and the `aif` that mints the token, so it needs no
config of its own. `gh auth token` passes through unchanged; anything else
runs with `GH_TOKEN` set to a fresh installation token. Without a real `gh`
further along `PATH`, it exits 127, as the shell does for a missing command.
"""

import shlex
from pathlib import Path

from ai_factory.provision.paths import private_dir
from ai_factory.provision.state import atomic_write

MODE = 0o755

_TEMPLATE = """\
#!/bin/sh
# The factory's gh: the real gh, as the factory's GitHub App. Written by aif apply.
factory={factory}
aif={aif}
set -f
here=$(cd "$(dirname "$0")" && pwd -P)
real=
old_ifs=$IFS
IFS=:
for dir in $PATH; do
  [ -n "$dir" ] || dir=.
  [ "$(cd "$dir" 2>/dev/null && pwd -P)" = "$here" ] && continue
  if [ -x "$dir/gh" ] && [ ! -d "$dir/gh" ]; then
    real=$dir/gh
    break
  fi
done
IFS=$old_ifs
set +f
if [ -z "$real" ]; then
  echo "gh: the GitHub CLI isn't installed on this machine" >&2
  exit 127
fi
if [ "$1" = auth ] && [ "$2" = token ]; then
  exec "$real" "$@"
fi
GH_TOKEN=$("$aif" credential github --factory "$factory") || exit 1
export GH_TOKEN
exec "$real" "$@"
"""


def text(factory: str, aif: str) -> str:
    """The shim for a factory, running `aif`, a path."""
    return _TEMPLATE.format(factory=shlex.quote(factory), aif=shlex.quote(aif))


def current(path: Path, factory: str, aif: str) -> bool:
    """Whether the shim at `path` is this one, and `0755`."""
    try:
        same = path.read_text(encoding="utf-8") == text(factory, aif)
        return same and path.stat().st_mode & 0o777 == MODE
    except (OSError, UnicodeDecodeError):
        return False


def write(path: Path, factory: str, aif: str) -> bool:
    """Write the shim, `0755` in a `0700` directory. Returns whether it changed."""
    if current(path, factory, aif):
        return False
    private_dir(path.parent)
    atomic_write(path, text(factory, aif), mode=MODE)
    return True
