"""Guard against a TMDB key ever being committed or printed."""

import os
import re
import subprocess

import pytest

from tv_checker.cli import load_env_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY_PATTERNS = [
    re.compile(r"eyJhbGciOi[A-Za-z0-9_\-]{20,}"),                       # v4 read-access token (JWT)
    re.compile(r"(?i)(tmdb[_-]?api[_-]?key|api_key)\s*[=:]\s*['\"]?[0-9a-f]{32}"),  # v3 key assigned
    re.compile(r"(?i)plex[_-]?token\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{15,}"),          # Plex token assigned
    re.compile(r"X-Plex-Token=[A-Za-z0-9_\-]{15,}"),                                 # Plex token in a URL
]


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [os.path.join(ROOT, f) for f in out.splitlines()]


def test_no_key_in_tracked_files():
    for path in tracked_files():
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
        for pattern in KEY_PATTERNS:
            assert not pattern.search(text), f"Possible TMDB key committed in {os.path.relpath(path, ROOT)}"


def test_env_file_is_ignored_by_git():
    tracked_files()  # skips outside git
    result = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=ROOT)
    assert result.returncode == 0, ".env must be listed in .gitignore"


def test_load_env_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nexport TMDB_TEST_VALUE="abc123"\nEMPTY=\n')
    monkeypatch.delenv("TMDB_TEST_VALUE", raising=False)
    load_env_file(str(env))
    assert os.environ["TMDB_TEST_VALUE"] == "abc123"
    # An existing environment variable wins over the file.
    monkeypatch.setenv("TMDB_TEST_VALUE", "from-shell")
    load_env_file(str(env))
    assert os.environ["TMDB_TEST_VALUE"] == "from-shell"


def test_errors_do_not_echo_the_key(monkeypatch):
    import urllib.request

    from tv_checker.tmdb import TMDBClient, TMDBError

    def boom(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr("time.sleep", lambda s: None)
    secret = "0123456789abcdef0123456789abcdef"
    with pytest.raises(TMDBError) as info:
        TMDBClient(secret).tv(1399)
    assert secret not in str(info.value)
