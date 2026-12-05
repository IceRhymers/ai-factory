"""Running a command for real, with this test's Python: its output, one that
isn't installed, and one that runs past its timeout."""

import sys
import time

from ai_factory.clients.command import MISSING, TIMED_OUT, run


def test_a_command_and_its_output() -> None:
    script = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    result = run([sys.executable, "-c", script])
    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\n")


def test_a_command_that_isnt_installed() -> None:
    result = run(["aif-test-no-such-command"])
    assert result.returncode == MISSING
    assert result.stderr == "aif-test-no-such-command isn't installed, or isn't on PATH"


def test_a_command_that_runs_past_its_timeout() -> None:
    started = time.monotonic()
    result = run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.5)
    assert time.monotonic() - started < 4
    assert result.returncode == TIMED_OUT
    assert result.stderr == f"{sys.executable} didn't finish within 0.5 seconds"
