"""`~/.config/ai-factory/<factory>/env`: the factory's own settings and tokens,
as `KEY=value` lines with each value quoted for sh.

T4 writes the App's lines, and T7 adds the factory's tokens. Each writer sets
its own keys and keeps the others, in their order. The file is `0600`.
"""

import re
import shlex
from collections.abc import Mapping
from pathlib import Path

from ai_factory.errors import AifError
from ai_factory.provision.paths import write_private

KEY = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def read(path: Path) -> dict[str, str]:
    """The file's keys and values; empty when there is no file."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as error:
        raise AifError(f"can't read {path}: {error}", f"check {path}'s owner and mode") from None
    found: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, equals, value = line.partition("=")
        try:
            words = shlex.split(value)
        except ValueError:
            words = []
        if not equals or not KEY.match(key) or len(words) > 1 or (value and not words):
            raise AifError(
                f"{path}:{number} isn't a KEY=value line",
                f"fix that line, or delete {path} and run aif apply again",
            )
        found[key] = words[0] if words else ""
    return found


def update(path: Path, values: Mapping[str, str | None]) -> bool:
    """Set these keys, and remove those whose value is None, keeping the
    others. Returns whether the file changed."""
    for key in values:
        if not KEY.match(key):
            raise ValueError(f"{key!r} isn't an environment variable's name")
    have = read(path)
    want = dict(have)
    for key, value in values.items():
        if value is None:
            want.pop(key, None)
        else:
            want[key] = value
    if want == have:
        return False
    write_private(path, "".join(f"{k}={shlex.quote(v)}\n" for k, v in want.items()), secret=True)
    return True
