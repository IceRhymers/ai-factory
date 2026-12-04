from typer.testing import CliRunner

from ai_factory import __version__
from ai_factory.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"aif {__version__}"
