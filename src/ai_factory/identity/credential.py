"""`aif credential github|git`: the factory's installation tokens, for the
`gh` shim and git's credential helper, not for people.

It needs only what `aif apply` wrote on this machine: the App's lines in the
factory's env file, and its key. Tokens are minted for the two repos by name,
and cached under `~/.cache/ai-factory/<factory>/` until five minutes before
they expire.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from ai_factory.clients.http import SECRETS, HttpError
from ai_factory.clients.tokens import Token, installation_token
from ai_factory.errors import AifError
from ai_factory.provision import envfile
from ai_factory.provision.paths import Paths, write_private

APP_ID = "AIF_GITHUB_APP_ID"
APP_KEY = "AIF_GITHUB_APP_KEY"
"""The path of the App's private key."""
INSTALLATION_ID = "AIF_GITHUB_INSTALLATION_ID"
REPOS = "AIF_GITHUB_REPOS"
"""The two repos, `owner/name`, separated by a comma."""
CACHE = "github-token.json"
GIT_USERNAME = "x-access-token"
GIT_HOST = "github.com"
DOCTOR = "run aif doctor, which says what to fix"


@dataclass(frozen=True)
class Installed:
    """The App's lines in the env file."""

    app_id: int
    key: Path
    installation_id: int
    repos: tuple[str, ...]

    @classmethod
    def read(cls, paths: Paths) -> "Installed":
        env = envfile.read(paths.env)
        for key in (APP_ID, APP_KEY, INSTALLATION_ID, REPOS):
            if not env.get(key):
                raise AifError(
                    f"{paths.factory}'s App isn't installed on this machine: {paths.env} "
                    f"has no {key}",
                    "run aif apply",
                )
        try:
            app_id, installation_id = int(env[APP_ID]), int(env[INSTALLATION_ID])
        except ValueError:
            raise AifError(
                f"{paths.env} has an App id or installation id that isn't a number",
                f"delete {APP_ID} and {INSTALLATION_ID} from it, and run aif apply again",
            ) from None
        repos = tuple(repo for repo in env[REPOS].split(",") if repo)
        return cls(app_id, Path(env[APP_KEY]), installation_id, repos)


def read_key(path: Path) -> str:
    """The App's private key."""
    try:
        return SECRETS.add(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AifError(f"the App's private key isn't at {path}", DOCTOR) from None
    except (OSError, UnicodeDecodeError) as error:
        raise AifError(f"can't read the App's private key at {path}: {error}", DOCTOR) from None


def token(
    paths: Paths,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Token:
    """A token for the two repos: the cached one while it is fresh, or a new one."""
    installed = Installed.read(paths)
    cached = _cached(paths, installed)
    if cached is not None and cached.fresh():
        return cached
    key = read_key(installed.key)
    try:
        minted = installation_token(
            installed.app_id,
            key,
            installed.installation_id,
            installed.repos,
            transport=transport,
            sleep=sleep,
        )
    except HttpError as error:
        raise AifError(f"can't mint the App's token: {error}", DOCTOR) from None
    _save(paths, installed, minted)
    return minted


def git(
    operation: str,
    request: str,
    paths: Paths,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """git's credential protocol: for `get` on `https://github.com`, the
    username and a token; nothing for anything else. `store` and `erase` do
    nothing: the token is the factory's own, and minted again when needed."""
    if operation != "get":
        return ""
    fields = _fields(request)
    if fields.get("protocol") != "https" or fields.get("host", "").lower() != GIT_HOST:
        return ""
    minted = token(paths, transport=transport, sleep=sleep)
    return f"username={GIT_USERNAME}\npassword={minted.value}\n"


def _fields(request: str) -> dict[str, str]:
    """git's `key=value` lines, up to the first blank one."""
    found = {}
    for line in request.splitlines():
        if not line.strip():
            break
        key, _, value = line.partition("=")
        found[key.strip()] = value.strip()
    return found


def _cached(paths: Paths, installed: Installed) -> Token | None:
    """The cached token, if it is for this installation and these repos."""
    try:
        data: Any = json.loads((paths.cache / CACHE).read_text(encoding="utf-8"))
        same = (
            data["app_id"] == installed.app_id
            and data["installation_id"] == installed.installation_id
            and data["repos"] == list(installed.repos)
        )
        if not same:
            return None
        expires = datetime.fromisoformat(data["expires_at"])
        return Token(SECRETS.add(str(data["token"])), expires)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save(paths: Paths, installed: Installed, minted: Token) -> None:
    data = {
        "app_id": installed.app_id,
        "installation_id": installed.installation_id,
        "repos": list(installed.repos),
        "token": minted.value,
        "expires_at": minted.expires_at.isoformat(),
    }
    write_private(paths.cache / CACHE, json.dumps(data, indent=2) + "\n", secret=True)
