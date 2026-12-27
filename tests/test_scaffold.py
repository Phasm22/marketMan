import pytest

from desk import __version__
from desk.cli import main


def test_version():
    assert __version__ == "0.1.0"


def test_cli_without_subcommand_exits_nonzero():
    assert main([]) == 2


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert "desk 0.1.0" in capsys.readouterr().out
