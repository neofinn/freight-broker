import sys
from pathlib import Path

import pytest

from freight_broker import cli

EXAMPLES = Path(__file__).parent.parent / "examples"


def run(monkeypatch, capsys, folder, *arguments, typed=None):
    monkeypatch.setattr(sys, "argv", ["broker", "--data", str(folder), *map(str, arguments)])
    monkeypatch.setattr("builtins.input", lambda prompt: typed)
    cli.main()
    return capsys.readouterr().out


def test_owner_flow(monkeypatch, capsys, tmp_path):
    go = lambda *arguments, **options: run(monkeypatch, capsys, tmp_path, *arguments, **options)
    go("init")
    with pytest.raises(SystemExit, match="already exists"):
        go("init")
    assert "customer 1" in go("customer", EXAMPLES / "customer.json")
    assert "carrier 1" in go("carrier", EXAMPLES / "carrier.json")

    from freight_broker.office import Office
    from freight_broker.store import Store, load_firm

    office = Office(Store(tmp_path / "office.db"), load_firm(tmp_path / "firm.json"))
    office.request_task("Call \x1b[2Jcarrier", "Ask for a rate")
    shown = go("approvals")
    assert "Call [2Jcarrier" in shown
    assert "Nothing was approved" in go("approve", 1, typed="no")
    assert "Approved" in go("approve", 1, typed="yes")
    assert "Nothing is waiting" in go("approvals")
    with pytest.raises(SystemExit, match="no load 9"):
        go("load", 9)
