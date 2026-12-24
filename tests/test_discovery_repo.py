"""`init --github-url` clones safely: only https/ssh URLs, after `--`, with the
token sent as a header scoped to the repo's host and never in the URL."""

from __future__ import annotations

import base64
import subprocess

import pytest

from legacy2mcp.discovery import repo
from legacy2mcp.discovery.repo import RepoError


@pytest.mark.parametrize("url", [
    "https://github.com/OWASP/legacy2mcp",
    "https://github.com/OWASP/legacy2mcp.git",
    "ssh://git@github.com/OWASP/legacy2mcp.git",
    "git@github.com:OWASP/legacy2mcp.git",
])
def test_https_and_ssh_urls_are_accepted(url):
    repo._check_url(url)


@pytest.mark.parametrize("url", [
    "--upload-pack=touch /tmp/pwned",
    "-uevil",
    "ext::sh -c touch% /tmp/pwned",
    "file:///etc",
    "/etc",
    "../other-repo",
    "http://github.com/OWASP/legacy2mcp",
    "https://github.com/x\n--upload-pack=y",
    " https://github.com/OWASP/legacy2mcp",
    "fd::17/foo",
])
def test_other_urls_are_refused(url):
    with pytest.raises(RepoError):
        repo._check_url(url)


def _capture(monkeypatch, fail_with=None):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["env"] = cmd, kwargs["env"]
        if fail_with is not None:
            raise subprocess.CalledProcessError(128, cmd, stderr=fail_with)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(repo.subprocess, "run", fake_run)
    return seen


def test_clone_puts_the_url_after_double_dash_and_limits_transports(monkeypatch):
    seen = _capture(monkeypatch)
    dest = repo.clone("https://github.com/OWASP/legacy2mcp")
    try:
        cmd = seen["cmd"]
        assert cmd[cmd.index("--") + 1] == "https://github.com/OWASP/legacy2mcp"
        assert "protocol.allow=never" in cmd
        assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    finally:
        repo.cleanup(dest)


def test_token_goes_in_a_host_scoped_header_not_the_url_or_argv(monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "ghp_secret123")
    seen = _capture(monkeypatch)
    dest = repo.clone("https://github.com/OWASP/private", token_env="GH_TOKEN_TEST")
    try:
        assert not any("ghp_secret123" in part for part in seen["cmd"])
        env = seen["env"]
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
        header = env["GIT_CONFIG_VALUE_0"]
        assert header.startswith("Authorization: Basic ")
        assert base64.b64decode(header.split()[-1]).decode() == "x-access-token:ghp_secret123"
    finally:
        repo.cleanup(dest)


def test_token_needs_https_and_isnt_mixed_with_url_credentials(monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "ghp_secret123")
    _capture(monkeypatch)
    with pytest.raises(RepoError, match="https"):
        repo.clone("git@github.com:OWASP/private.git", token_env="GH_TOKEN_TEST")
    with pytest.raises(RepoError, match="not inside the URL"):
        repo.clone("https://me:pw@github.com/OWASP/private", token_env="GH_TOKEN_TEST")


def test_clone_error_never_echoes_the_token_or_url_credentials(monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "ghp_secret123")
    _capture(monkeypatch, fail_with="fatal: Authentication failed (ghp_secret123)")
    with pytest.raises(RepoError) as info:
        repo.clone("https://github.com/OWASP/private", token_env="GH_TOKEN_TEST")
    assert "ghp_secret123" not in str(info.value)

    _capture(monkeypatch, fail_with="fatal: could not read from 'https://me:pw@example.com/r'")
    with pytest.raises(RepoError) as info:
        repo.clone("https://me:pw@example.com/r")
    assert "me:pw" not in str(info.value)


def test_missing_token_variable_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("GH_TOKEN_MISSING", raising=False)
    with pytest.raises(RepoError, match="GH_TOKEN_MISSING"):
        repo.clone("https://github.com/OWASP/private", token_env="GH_TOKEN_MISSING")
