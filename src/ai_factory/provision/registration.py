"""The registration, `~/.config/ai-factory/<factory>/factory.json`: which
factory repo a factory name on this machine belongs to, and its Brain's URL.

`apply` writes it; `--factory <name>` finds the repo by it, and `aif list`
(M2) lists them. A name registered from another repo is a clash.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_factory.errors import AifError
from ai_factory.provision.paths import Paths, write_private
from ai_factory.spec.model import SLUG_PATTERN, FactorySpec

REGISTRATION_VERSION = 1
SPEC = "factory.yaml"


@dataclass(frozen=True)
class Registration:
    factory: str
    repo: Path
    """The factory repo's checkout, absolute."""
    brain: str
    """The Brain's URL, `http://<brain.listen>`."""

    @classmethod
    def of(cls, spec: FactorySpec, root: Path) -> "Registration":
        return cls(spec.factory.name, root.resolve(), f"http://{spec.brain.listen}")

    def text(self) -> str:
        data = {
            "registration_version": REGISTRATION_VERSION,
            "factory": self.factory,
            "repo": str(self.repo),
            "brain": self.brain,
        }
        return json.dumps(data, indent=2) + "\n"


def read(paths: Paths) -> Registration | None:
    """The factory's registration on this machine, if it has one."""
    path = paths.registration
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise AifError(
            f"can't read {path}: {error}", f"delete {path}; aif apply writes it again"
        ) from None
    if (
        not isinstance(data, dict)
        or data.get("registration_version") != REGISTRATION_VERSION
        or data.get("factory") != paths.factory
        or not isinstance(data.get("repo"), str)
        or not isinstance(data.get("brain"), str)
    ):
        raise AifError(
            f"{path} isn't a registration of {paths.factory}",
            f"delete {path}; aif apply writes it again",
        )
    return Registration(paths.factory, Path(data["repo"]), data["brain"])


def check(paths: Paths, mine: Registration) -> None:
    """Refuse a factory name that another repo on this machine registered."""
    found = read(paths)
    if found is not None and found.repo != mine.repo:
        raise AifError(
            f"the factory name {mine.factory} is registered to {found.repo}",
            "rename this factory (factory.name), or retire the other one. If that repo "
            f"moved here, delete {paths.registration}",
        )


def register(paths: Paths, mine: Registration) -> bool:
    """Write the registration if it changed. Returns whether it wrote."""
    check(paths, mine)
    text = mine.text()
    try:
        if paths.registration.read_text(encoding="utf-8") == text:
            return False
    except FileNotFoundError:
        pass
    write_private(paths.registration, text)
    return True


def registrations(home: Path, platform: str) -> list[Registration | AifError]:
    """Every factory registered on this machine, by name; an AifError for a
    registration that doesn't read."""
    out: list[Registration | AifError] = []
    root = home / ".config" / "ai-factory"
    for path in sorted(root.glob(f"*/{Paths('x', home, platform).registration.name}")):
        name = path.parent.name
        if not re.match(SLUG_PATTERN, name):
            continue
        try:
            found = read(Paths(name, home, platform))
        except AifError as error:
            out.append(error)
            continue
        if found is not None:
            out.append(found)
    return out


def spec_path(factory: str, home: Path, platform: str) -> Path:
    """`--factory <name>`: the `factory.yaml` of the repo registered under that name."""
    if not re.match(SLUG_PATTERN, factory):
        raise AifError(f"{factory!r} isn't a factory name", "pass the spec's factory.name")
    paths = Paths(factory, home, platform)
    found = read(paths)
    if found is None:
        raise AifError(
            f"no factory {factory} is registered on this machine",
            "pass --spec <path to its factory.yaml>; aif apply registers it",
        )
    return found.repo / SPEC
