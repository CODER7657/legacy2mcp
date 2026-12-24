"""
Resolve a `legacy2mcp init` source: either a GitHub (or any git) URL, cloned
shallowly into a temp dir, or a local path used as-is.

The GitHub token (if any) is read from an environment variable name, never
accepted as a raw CLI argument or written to disk. It reaches git as an HTTP
header through git's environment-variable config (GIT_CONFIG_COUNT), scoped
to the clone URL's own host, so it is never in the clone URL, the process
list, the cloned repo's .git/config or an error message.

Only https:// and ssh (ssh:// or user@host:path) URLs are cloned, after
`--`, so a URL can't be read as a git option (`--upload-pack=...`) and
git's local and helper transports (file://, ext::) are refused.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from legacy2mcp._url_userinfo import strip_url_userinfo


class RepoError(Exception):
    """Raised when a repo can't be resolved (clone failure, bad path, ...)."""


# user@host:path, git's scp-like ssh form (no scheme)
_SCP_LIKE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^:].*$")


def _check_url(url: str) -> None:
    """Refuse anything but an https:// or ssh URL. A URL starting with '-' would be
    read as a git option, and other transports (file://, ext::, a bare local path)
    aren't what --github-url is for; use --local-path for a checkout on disk."""
    if url != url.strip() or any(ord(c) < 32 for c in url):
        raise RepoError("The repo URL contains whitespace or control characters.")
    if url.startswith("-"):
        raise RepoError(f"'{url}' is not a repo URL.")
    if _SCP_LIKE.match(url):
        return
    parts = urlsplit(url)
    if parts.scheme in {"https", "ssh"} and parts.hostname:
        return
    raise RepoError(
        f"'{strip_url_userinfo(url)}' is not an https:// or ssh repo URL. "
        "Use --local-path for a repository already on disk."
    )


def _token_env(url: str, token: str) -> dict[str, str]:
    """Git config, through environment variables, that sends `token` as HTTP Basic
    auth to the clone URL's host only. GitHub and GitLab both accept a token as the
    password with any user name."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise RepoError("--github-token-env needs an https:// repo URL.")
    if parts.username or parts.password:
        raise RepoError("Pass the token through --github-token-env only, not inside the URL.")
    if any(c in token for c in "\r\n"):
        raise RepoError("The token contains a line break.")
    origin = f"https://{parts.netloc}/"
    credential = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{origin}.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {credential}",
    }


def clone(url: str, token_env: str | None = None) -> Path:
    """Shallow-clone `url` into a new temp dir and return its path.

    Caller is responsible for calling `cleanup()` on the returned path when
    done (it is a temp dir, never the user's working directory).
    """
    _check_url(url)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    token = None
    if token_env:
        token = os.environ.get(token_env)
        if token is None:
            raise RepoError(
                f"Environment variable '{token_env}' is not set (required for the GitHub token)."
            )
        env.update(_token_env(url, token))

    dest = Path(tempfile.mkdtemp(prefix="legacy2mcp-init-"))
    try:
        subprocess.run(
            [
                "git",
                # Only the transports this function accepts; never file://, ext:: or a helper.
                "-c", "protocol.allow=never",
                "-c", "protocol.https.allow=always",
                "-c", "protocol.ssh.allow=always",
                "clone", "--depth", "1", "--quiet", "--no-recurse-submodules",
                "--", url, str(dest),
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
    except FileNotFoundError as exc:
        cleanup(dest)
        raise RepoError("git is not installed or not on PATH -- required to clone a repo URL.") from exc
    except subprocess.CalledProcessError as exc:
        cleanup(dest)
        stderr = exc.stderr or ""
        if token:  # belt and braces: git shouldn't print the header, but never echo it
            stderr = stderr.replace(token, "***")
        shown = strip_url_userinfo(url)
        stderr = stderr.replace(url, shown)
        raise RepoError(f"Failed to clone '{shown}': {stderr.strip() or 'git exited with an error'}") from exc

    return dest


def resolve_local(path: str) -> Path:
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_dir():
        raise RepoError(f"Local path '{path}' is not a directory.")
    return resolved


def cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
