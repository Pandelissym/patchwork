import patchwork


def test_package_imports():
    assert patchwork.__name__ == "patchwork"


def test_main_runs(capsys):
    patchwork.main()
    out = capsys.readouterr().out
    assert "patchwork" in out
