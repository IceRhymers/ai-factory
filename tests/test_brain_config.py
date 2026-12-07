"""The Brain's config: the applied spec, the env file and the registration,
and the store's URL; and the Brain's machine paths."""

import shutil
from pathlib import Path

import pytest

from ai_factory.brain.config import read, store_url
from ai_factory.errors import AifError
from ai_factory.provision import envfile
from ai_factory.provision.paths import Paths, write_private
from ai_factory.provision.registration import Registration
from ai_factory.spec import load

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths("acme", tmp_path / "home", "linux")


def _applied(paths: Paths, text: str | None = None) -> None:
    paths.brain_spec.parent.mkdir(parents=True, exist_ok=True)
    if text is None:
        shutil.copy(ACME, paths.brain_spec)
    else:
        paths.brain_spec.write_text(text)


def _registered(paths: Paths, repo: Path) -> None:
    spec = load(ACME).spec
    assert spec is not None
    write_private(paths.registration, Registration.of(spec, repo).text())


def test_the_brains_paths(paths: Paths) -> None:
    home = paths.home
    assert paths.brain_spec == home / ".config/ai-factory/acme/brain/spec.yaml"
    assert paths.brain_store == home / ".local/state/ai-factory/acme/brain.db"
    assert paths.brain_log == home / ".local/state/ai-factory/acme/brain.log"


def test_read(tmp_path: Path, paths: Paths) -> None:
    _applied(paths)
    _registered(paths, tmp_path / "factory")
    envfile.update(paths.env, {"AIF_GITHUB_APP_ID": "1"})
    config = read(paths)
    assert config.factory == "acme"
    assert config.spec.tracker.repo == "acme/acme-monorepo"
    assert config.env == {"AIF_GITHUB_APP_ID": "1"}
    assert config.registration.brain == "http://127.0.0.1:6790"
    assert config.store == f"sqlite:///{paths.brain_store}"


def test_what_apply_hasnt_written(tmp_path: Path, paths: Paths) -> None:
    with pytest.raises(AifError, match="applied spec"):
        read(paths)
    _applied(paths)
    with pytest.raises(AifError, match="isn't registered"):
        read(paths)


def test_an_applied_spec_that_doesnt_read(paths: Paths) -> None:
    _applied(paths, "factory: [")
    with pytest.raises(AifError, match="can't read the applied spec") as raised:
        read(paths)
    assert raised.value.fix == "run aif apply from the factory repo"
    _applied(paths, ACME.read_text() + "\nbogus: 1\n")
    with pytest.raises(AifError, match="isn't valid: bogus"):
        read(paths)


def test_another_factorys_spec(paths: Paths) -> None:
    other = Paths("other", paths.home, "linux")
    _applied(other)
    with pytest.raises(AifError, match="acme's, not other's"):
        read(other)


def test_store_url(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert store_url("sqlite:///~/.local/state/x/brain.db", home) == (
        f"sqlite:///{home}/.local/state/x/brain.db"
    )
    assert store_url("sqlite:////var/brain.db", home) == "sqlite:////var/brain.db"
    assert store_url("sqlite://", home) == "sqlite://"
    assert store_url("postgresql://db/brain", home) == "postgresql://db/brain"
