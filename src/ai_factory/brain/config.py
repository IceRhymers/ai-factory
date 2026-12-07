"""What the Brain reads when it starts and on `POST /api/reload`: the spec as
`apply` last applied it (m2-plan.md, D6), the factory's env file, and its
registration, `factory.json`.

Not the checkout's `factory.yaml`, so a branch checked out in the factory repo
doesn't change the running factory.
"""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import make_url

from ai_factory.errors import AifError
from ai_factory.provision import envfile, registration
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import Registration
from ai_factory.spec import FactorySpec, SpecReadError, load, validate

APPLY = "run aif apply from the factory repo"


@dataclass(frozen=True)
class Config:
    paths: Paths
    spec: FactorySpec
    env: dict[str, str]
    """The env file's keys and values: the App's ids and key path, the tokens."""
    registration: Registration
    store: str
    """`brain.store`, a SQLAlchemy URL, with `~` as the Unix user's home."""

    @property
    def factory(self) -> str:
        return self.paths.factory


def read(paths: Paths) -> Config:
    """The factory's Brain config. Raises AifError when `apply` hasn't written
    it, or what it wrote doesn't read."""
    spec = applied_spec(paths)
    found = registration.read(paths)
    if found is None:
        raise AifError(f"{paths.factory} isn't registered on this machine", APPLY)
    return Config(
        paths, spec, envfile.read(paths.env), found, store_url(spec.brain.store, paths.home)
    )


def applied_spec(paths: Paths) -> FactorySpec:
    """The applied spec, valid and of this factory."""
    path = paths.brain_spec
    try:
        loaded = load(path)
    except SpecReadError as error:
        raise AifError(f"can't read the applied spec: {error.message}", APPLY) from None
    issues = validate(loaded)
    if issues or loaded.spec is None:
        first = issues[0] if issues else None
        detail = f": {first.path}: {first.message}" if first else ""
        raise AifError(f"the applied spec at {path} isn't valid{detail}", APPLY)
    if loaded.spec.factory.name != paths.factory:
        raise AifError(
            f"the applied spec at {path} is {loaded.spec.factory.name}'s, not {paths.factory}'s",
            APPLY,
        )
    return loaded.spec


def store_url(url: str, home: Path) -> str:
    """The store's URL, with a SQLite path's `~` made the home."""
    parsed = make_url(url)
    database = parsed.database or ""
    if parsed.get_backend_name() == "sqlite" and (database == "~" or database.startswith("~/")):
        parsed = parsed.set(database=str(home / database.removeprefix("~").lstrip("/")))
    return parsed.render_as_string(hide_password=False)
