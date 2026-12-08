"""scripts/leakcheck.sh, which CI's `leakcheck` job runs with the patterns from
a secret, in a scratch repo with dummy patterns."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from ruamel.yaml import YAML

SCRIPT = Path(__file__).parent.parent / "scripts" / "leakcheck.sh"
PATTERNS = "zebra[0-9]+\nquokka\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".github").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "README.md").write_text("Nothing to see.\n")
    return root


def run(repo: Path, patterns: str | None = PATTERNS) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "LEAK_PATTERNS"}
    if patterns is not None:
        env["LEAK_PATTERNS"] = patterns
    bash = shutil.which("bash") or "bash"
    return subprocess.run(
        [bash, str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


def test_a_clean_repo_passes(repo: Path) -> None:
    (repo / "ignored.txt").write_text("quokka\n")
    (repo / "LICENSE").write_text("Copyright 2026 Quokka\n")
    found = run(repo)
    assert (found.returncode, found.stdout) == (0, "")


def test_a_hit_prints_its_file_and_line_only(repo: Path) -> None:
    (repo / "docs.md").write_text("one\nsee the ZEBRA42 host\nthree\n")
    (repo / "src.py").write_text("x = 'Quokka'\n")
    subprocess.run(["git", "add", "src.py"], cwd=repo, check=True)
    found = run(repo)
    assert found.returncode == 1
    assert sorted(found.stdout.splitlines()) == ["docs.md:2", "src.py:1"]
    for text in (found.stdout, found.stderr):
        assert "zebra" not in text.casefold() and "quokka" not in text.casefold()


def test_a_pattern_file(repo: Path, tmp_path: Path) -> None:
    (repo / "docs.md").write_text("quokka\n")
    patterns = tmp_path / "p"
    patterns.write_text(PATTERNS)
    bash = shutil.which("bash") or "bash"
    found = subprocess.run(
        [bash, str(SCRIPT), "-f", str(patterns)],
        cwd=repo,
        env={k: v for k, v in os.environ.items() if k != "LEAK_PATTERNS"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (found.returncode, found.stdout) == (1, "docs.md:1\n")


def test_the_marker_counts_only_in_a_listed_file(repo: Path) -> None:
    (repo / ".github" / "leakcheck-allow").write_text("# allowed\nlisted.md\n")
    (repo / "listed.md").write_text("quokka  <!-- leakcheck: ok -->\nquokka\n")
    (repo / "unlisted.md").write_text("quokka  <!-- leakcheck: ok -->\n")
    found = run(repo)
    assert found.returncode == 1
    assert sorted(found.stdout.splitlines()) == ["listed.md:2", "unlisted.md:1"]


@pytest.mark.parametrize("patterns", [None, "", "\n  \n"])
def test_no_patterns_fails_closed(repo: Path, patterns: str | None) -> None:
    (repo / "docs.md").write_text("quokka\n")
    found = run(repo, patterns)
    assert (found.returncode, found.stdout) == (2, "")
    assert "no patterns" in found.stderr


def test_ci_runs_it_on_every_pr_with_no_skip() -> None:
    ci = YAML(typ="safe", pure=True).load(SCRIPT.parent.parent / ".github" / "workflows" / "ci.yml")
    job = ci["jobs"]["leakcheck"]
    assert "if" not in job
    [step] = [s for s in job["steps"] if "run" in s]
    assert "if" not in step
    assert step["env"] == {"LEAK_PATTERNS": "${{ secrets.LEAK_PATTERNS }}"}
    assert "scripts/leakcheck.sh -f" in step["run"]
