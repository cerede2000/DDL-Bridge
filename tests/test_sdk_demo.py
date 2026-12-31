"""L'exemple remis au mainteneur d'un plugin doit rester exécutable."""

from __future__ import annotations

import runpy
from pathlib import Path

DEMO = Path(__file__).parents[1] / "examples/sdk11_demo.py"


def test_the_sdk_example_runs(capsys):
    runpy.run_path(str(DEMO), run_name="__main__")
    out = capsys.readouterr().out
    assert "SDK 2.0" in out  # la version annoncée par le noyau
    for expected in (
        "motif=validation_failed",
        "motif=render_failed/disabled",
        "interaction=human_verification",
        "état=ok                     publiés=1",
    ):
        assert expected in out
