"""Update now: the app leaves a request, the server's updater does it. Docker and systemd are stand-ins here."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from .test_webapp import make_client

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
DOCKER = """#!/bin/bash
echo "$*" >> "$LOG"
case "$*" in
  "inspect freightops"|"image inspect"*|"network inspect"*) exit 0;;
  "cp freightops:/data -") [ ! -e "$FAIL/backup" ] || exit 1; echo data;;
  "compose up"*) if [ -e "$FAIL/start" ]; then rm "$FAIL/start"; exit 1; fi;;
  "ps"*) ;;
esac
"""


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server with FreightOps installed from a local repository, through the real scripts."""
    bin_, repo, state = tmp_path / "bin", tmp_path / "repo", tmp_path / "state"
    for d in (bin_, tmp_path / "fail", tmp_path / "units", repo / "freightops"):
        d.mkdir(parents=True)
    for name, text in {"docker": DOCKER, "id": "#!/bin/sh\necho 0\n", "systemctl": "#!/bin/sh\n", "curl": "#!/bin/sh\nexit 1\n",
                       "caddy": "#!/bin/sh\n"}.items():
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    shutil.copytree(DEPLOY, repo / "freightops" / "deploy")
    for name in ("openclaw.sh", "caddy.sh"):
        (repo / "freightops" / "deploy" / name).write_text("exit 0\n")
    (repo / "freightops" / "docker-compose.yml").write_text("name: freightops\n")
    env = os.environ | {
        "PATH": f"{bin_}:{os.environ['PATH']}", "LOG": str(tmp_path / "docker.log"), "FAIL": str(tmp_path / "fail"),
        "FREIGHTOPS_DIR": str(tmp_path / "opt"), "FREIGHTOPS_REPO": repo.as_uri(), "FREIGHTOPS_UPDATE_DIR": str(state),
        "FREIGHTOPS_BACKUPS": str(tmp_path / "backups"), "FREIGHTOPS_UNITS": str(tmp_path / "units"),
        "FREIGHTOPS_CRON": str(tmp_path / "cron")}
    git = ("git", "-c", "user.name=t", "-c", "user.email=t@t.example", "-c", "commit.gpgsign=false")

    class Server:
        path, updates = tmp_path, state

        def release(self, text):
            (repo / "freightops" / "news").write_text(text)
            sh("git", "add", "-A", cwd=repo)
            sh(*git, "commit", "-qm", text, cwd=repo)
            return sh("git", "rev-parse", "HEAD", cwd=repo)

        def install(self):
            return sh("bash", str(DEPLOY / "install.sh"), "ops.example.com", env=env)

        def updater(self):
            subprocess.run(["bash", str(DEPLOY / "updater.sh")], env=env, capture_output=True)
            return json.loads((state / "status.json").read_text())

        def backups(self):
            return list((tmp_path / "backups").glob("*.tar.gz"))

    sh("git", "init", "-qb", "main", cwd=repo)
    monkeypatch.setenv("UPDATE_DIR", str(state))
    return Server()


def test_update_now(server, tmp_path):
    first = server.release("one")
    assert "Sign in with this token" in server.install()
    assert (server.updates / "ask" / "request").read_text() == "check"
    client, _ = make_client(tmp_path / "app")
    with client:
        server.updater()
        now = client.get("/api/updates").json()
        assert now["available"] and now["auto"] and now["installed"] == now["latest"] == first and not now["newer"]

        second = server.release("two")
        assert client.post("/api/updates/check").json()["requested"] == "check"
        server.updater()
        now = client.get("/api/updates").json()
        assert now["newer"] and now["latest"] == second and now["requested"] == ""

        before = len(server.backups())
        client.post("/api/updates/update")
        assert server.updater()["state"] == "done"
        now = client.get("/api/updates").json()
        assert now["installed"] == second and not now["newer"]
        assert (tmp_path / "opt/freightops/news").read_text() == "two"
        assert len(server.backups()) >= max(before, 1)
        log = (server.updates / "last.log")
        assert "token" not in log.read_text() and log.stat().st_mode & 0o077 == 0
        assert client.post("/api/updates/anything").status_code == 422


def test_nightly_updates_can_be_switched_off(server, tmp_path):
    first = server.release("one")
    server.install()
    server.updater()
    second = server.release("two")
    client, _ = make_client(tmp_path / "app")
    with client:
        assert client.put("/api/updates/auto", json={"auto": False}).json()["auto"] is False
        assert server.updater()["installed"] == first  # no request: the nightly run
        client.put("/api/updates/auto", json={"auto": True})
        assert server.updater()["installed"] == second


@pytest.mark.parametrize("problem", ["start", "backup"])
def test_a_bad_update_leaves_the_old_version_running(server, problem):
    first = server.release("one")
    server.install()
    server.updater()
    server.release("two")
    (server.path / "fail" / problem).touch()
    (server.updates / "ask" / "request").write_text("update")
    result = server.updater()
    assert result["state"] == "failed" and result["installed"] == first
    calls = (server.path / "docker.log").read_text().splitlines()
    if problem == "start":
        assert calls[-2:] == ["tag freightops:previous freightops:latest", "compose up -d --no-build --wait"]
    else:
        assert calls[-1] == "start freightops"


def test_without_the_updater_it_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.delenv("UPDATE_DIR", raising=False)
    client, _ = make_client(tmp_path)
    with client:
        assert client.get("/api/updates").json() == {"available": False}
        answer = client.post("/api/updates/update")
        assert answer.status_code == 400 and "install command" in answer.json()["detail"]


def test_an_update_that_never_finished_can_be_tried_again(server, tmp_path):
    (server.updates / "ask").mkdir(parents=True)
    (server.updates / "status.json").write_text('{"state": "updating", "installed": "a", "latest": "b", "at": "2026-01-01T00:00:00Z"}')
    client, _ = make_client(tmp_path / "app")
    with client:
        now = client.get("/api/updates").json()
        assert now["state"] == "failed" and now["newer"]
