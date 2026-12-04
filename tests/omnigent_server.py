"""A throwaway Omnigent server for the tests that need the real one (D12).

Every folder it uses is under a temp dir, with no telemetry, keyring or update
check, and it listens on a free port: never on the owner's own server's.
"""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

ORIGIN = {"Origin": "omnigent://internal"}
OWNERS_PORT = 6767
START_TIMEOUT = 90.0


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    if port == OWNERS_PORT:
        return free_port()
    return port


def executable() -> Path:
    """The `omnigent` that `uv sync` put next to this Python."""
    return Path(sys.executable).parent / "omnigent"


def environment(work: Path) -> dict[str, str]:
    home = work / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("OMNIGENT_")}
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local" / "share"),
        XDG_CACHE_HOME=str(home / ".cache"),
        XDG_STATE_HOME=str(home / ".local" / "state"),
        OMNIGENT_DATA_DIR=str(work / "data"),
        OMNIGENT_CONFIG_HOME=str(work / "config"),
        OMNIGENT_DISABLE_KEYRING="1",
        OMNIGENT_NO_UPDATE_CHECK="1",
        OMNIGENT_ANALYTICS="0",
        DO_NOT_TRACK="1",
    )
    return env


@contextmanager
def running(work: Path, port: int) -> Iterator[str]:
    """Start a server on the port, wait for /v1/info, yield its URL, then stop it."""
    if port == OWNERS_PORT:
        raise ValueError(f"port {OWNERS_PORT} is the owner's own server's")
    for folder in ("home", "data", "config"):
        (work / folder).mkdir(parents=True, exist_ok=True)
    config = work / "config" / "config.yaml"
    config.write_text("telemetry: false\n")
    url = f"http://127.0.0.1:{port}"
    log_path = work / "server.log"
    command = [
        str(executable()),
        "server",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--database-uri",
        f"sqlite:///{work / 'data' / 'chat.db'}",
        "--artifact-location",
        str(work / "data" / "artifacts"),
        "--config",
        str(config),
        "--no-open",
    ]
    with log_path.open("w") as log:
        server = subprocess.Popen(
            command, env=environment(work), stdout=log, stderr=subprocess.STDOUT, cwd=work
        )
    try:
        _wait(server, url, log_path)
        yield url
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def _wait(server: subprocess.Popen[bytes], url: str, log_path: Path) -> None:
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"omnigent server exited:\n{log_path.read_text()[-3000:]}")
        try:
            if httpx.get(f"{url}/v1/info", headers=ORIGIN, timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise RuntimeError(
        f"omnigent server didn't start in {START_TIMEOUT:.0f}s:\n{log_path.read_text()[-3000:]}"
    )
