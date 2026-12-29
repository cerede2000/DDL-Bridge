"""AUD-04 : un tag de référence ne recule jamais, une image publiée n'est jamais
écrasée. ``scripts/publication.sh`` contre un registre et un dépôt factices."""

from __future__ import annotations

import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from conftest import start_server

SCRIPT = Path(__file__).parents[1] / "scripts/publication.sh"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64

pytestmark = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("jq") and shutil.which("git")),
    reason="bash, jq et git nécessaires",
)


@pytest.fixture
def registry():
    tags: dict[str, str] = {}
    status = {"code": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = b'{"token": "anonyme"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            digest = tags.get(self.path.rpartition("/")[2])
            code = status["code"] or (200 if digest else 404)
            self.send_response(code)
            if code == 200:
                self.send_header("Docker-Content-Digest", digest)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server, url = start_server(Handler)
    yield url, tags, status
    server.shutdown()
    server.server_close()


def git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "depot"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "ancien")
    old = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "-q", "--allow-empty", "-m", "courant")
    return repo, old, git(repo, "rev-parse", "HEAD")


def run(registry_url: str, remote: Path, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "REGISTRY": registry_url,
        "REMOTE": str(remote),
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_digest_of_a_tag(registry, repository):
    url, tags, _ = registry
    tags["sha-1234567"] = OLD
    assert run(url, repository[0], "digest", "sha-1234567").stdout.strip() == OLD
    absent = run(url, repository[0], "digest", "sha-0000000")
    assert (absent.returncode, absent.stdout) == (0, "")


@pytest.mark.parametrize("code", [401, 500])
def test_doubtful_registry_stops_everything(registry, repository, code):
    url, _, status = registry
    status["code"] = code
    assert run(url, repository[0], "digest", "sha-1234567").returncode == 2
    assert run(url, repository[0], "plan", repository[2], NEW, "1.2.3").returncode == 2


def test_old_branch_never_moves_test(registry, repository):
    url, tags, _ = registry
    repo, old, head = repository
    tags["test"] = NEW
    stale = run(url, repo, "plan", old, OLD, "test")
    assert (stale.returncode, stale.stdout.strip()) == (0, "")
    assert "test inchangé" in stale.stderr
    current = run(url, repo, "plan", head, NEW, "test")
    assert current.stdout.strip() == "test"


def test_published_version_is_never_overwritten(registry, repository):
    url, tags, _ = registry
    repo, _, head = repository
    tags["1.2.3"] = OLD
    assert run(url, repo, "plan", head, NEW, "1.2.3").returncode == 1
    assert run(url, repo, "plan", head, OLD, "1.2.3").stdout.strip() == "1.2.3"
    assert run(url, repo, "plan", head, NEW, "1.2.4", "test").stdout.strip() == "1.2.4 test"


def test_unreachable_repository_stops_everything(registry, tmp_path):
    url, _, _ = registry
    assert run(url, tmp_path / "absent", "plan", "0" * 40, NEW, "test").returncode == 2


def test_workflow_never_pushes_an_existing_commit_tag():
    workflow = (SCRIPT.parents[1] / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    push = workflow.index('docker push "$IMAGE:$TAG"')
    assert 'scripts/publication.sh digest "$TAG"' in workflow[:push]
    assert "scripts/publication.sh plan" in workflow
    assert ":latest" not in workflow
