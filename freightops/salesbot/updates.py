"""Updates from inside the app. deploy/updater.sh does the work on the server; this only leaves it a request and reads
how it went. The app can write to the "ask" folder and nowhere else."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

STUCK = timedelta(minutes=40)


class UpdateError(Exception):
    """Why an update cannot be asked for."""


def _dir() -> Path | None:
    folder = Path(os.environ.get("UPDATE_DIR") or "/nonexistent")
    return folder if (folder / "status.json").is_file() and (folder / "ask").is_dir() else None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def status() -> dict[str, Any]:
    folder = _dir()
    if folder is None:
        return {"available": False}
    try:
        last = json.loads(_read(folder / "status.json"))
        age = datetime.now(timezone.utc) - datetime.fromisoformat(last["at"])
    except (ValueError, KeyError):
        last, age = {}, timedelta(0)
    if last.get("state") == "updating" and age > STUCK:
        last |= {"state": "failed", "message": "The last update stopped half way. Press Update now to try again."}
    installed, latest = last.get("installed", ""), last.get("latest", "")
    return {"available": True, "auto": _read(folder / "ask" / "auto") != "0", "requested": _read(folder / "ask" / "request"),
            "installed": installed, "latest": latest, "newer": bool(latest and latest != installed),
            "state": last.get("state", ""), "message": last.get("message", ""), "at": last.get("at", "")}


def _ask(name: str, value: str) -> dict[str, Any]:
    folder = _dir()
    if folder is None:
        raise UpdateError("Run the install command on the server once more to switch on updates from here.")
    (folder / "ask" / name).write_text(value, encoding="utf-8")
    return status()


def request(kind: str) -> dict[str, Any]:
    return _ask("request", "check" if kind == "check" else "update")


def set_auto(on: bool) -> dict[str, Any]:
    return _ask("auto", "1" if on else "0")
