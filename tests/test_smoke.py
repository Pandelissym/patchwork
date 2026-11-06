import pytest

import patchwork
from patchwork.cli import main


def test_package_imports():
    assert patchwork.__name__ == "patchwork"


def test_cli_help(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "patchwork" in capsys.readouterr().out
