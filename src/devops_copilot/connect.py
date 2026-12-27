"""Single-process loopback GitHub App authorization. No credentials in chat or SQLite."""

import base64
import hashlib
import os
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from devops_copilot import config, ghlogs

router = APIRouter(prefix="/github")
transport: httpx.BaseTransport | None = None
_pending: dict[str, tuple[float, str, str]] = {}
_sessions: dict[str, tuple[float, str]] = {}


def origin():
    return "http://127.0.0.1:" + (os.getenv("PORT") or "8000")


def enabled():
    return bool(os.getenv("GH_APP_CLIENT_ID") and os.getenv("GH_APP_CLIENT_SECRET"))


def guard(request: Request):
    if not enabled() or request.headers.get("host") != origin()[7:] or request.url.scheme != "http":
        raise HTTPException(403, "Use the configured loopback server.")
    if request.method == "POST" and request.headers.get("origin") != origin():
        raise HTTPException(403, "Invalid origin.")
    now = time.monotonic()
    for k, v in list(_sessions.items()):
        if v[0] <= now:
            _sessions.pop(k, None)
    for k, p in list(_pending.items()):
        if p[0] <= now:
            _pending.pop(k, None)


@router.get("/login")
def login(request: Request):
    guard(request)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    nonce = secrets.token_urlsafe(32)
    if len(_pending) >= 128:
        raise HTTPException(429, "Try again later.")
    _pending[nonce] = (time.monotonic() + 600, state, verifier)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode(
        {
            "client_id": os.environ["GH_APP_CLIENT_ID"],
            "redirect_uri": origin() + "/github/callback",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    response = RedirectResponse("https://github.com/login/oauth/authorize?" + query, 303)
    response.set_cookie("dc_login", nonce, httponly=True, samesite="lax", max_age=600, path="/github")
    return response


@router.get("/callback")
def callback(request: Request, state: str = "", code: str = ""):
    guard(request)
    pending = _pending.pop(request.cookies.get("dc_login", ""), None)
    if not pending or pending[1] != state or not code:
        raise HTTPException(400, "Login expired or cancelled. Start again.")
    try:
        with httpx.Client(transport=transport, trust_env=False, timeout=10) as client:
            result = client.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={
                    "client_id": os.environ["GH_APP_CLIENT_ID"],
                    "client_secret": os.environ["GH_APP_CLIENT_SECRET"],
                    "code": code,
                    "code_verifier": pending[2],
                    "redirect_uri": origin() + "/github/callback",
                },
            )
            result.raise_for_status()
            access = result.json()["access_token"]
            if not isinstance(access, str) or not access:
                raise ValueError
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "GitHub sign-in failed. Try again.") from None
    key = secrets.token_urlsafe(32)
    _sessions.pop(request.cookies.get("dc_connect", ""), None)
    _sessions[key] = (time.monotonic() + 3600, access)
    response = RedirectResponse("/#github", 303)
    response.delete_cookie("dc_login", path="/github")
    response.set_cookie("dc_connect", key, httponly=True, samesite="strict", max_age=3600, path="/github")
    return response


def token(request: Request) -> str:
    guard(request)
    entry = _sessions.get(request.cookies.get("dc_connect", ""))
    if not entry:
        raise HTTPException(401, "Sign in to GitHub first.")
    return entry[1]


@router.post("/logout")
def logout(request: Request):
    guard(request)
    _sessions.pop(request.cookies.get("dc_connect", ""), None)
    from fastapi.responses import JSONResponse

    response = JSONResponse({"connected": False})
    response.delete_cookie("dc_connect", path="/github")
    return response


def repositories(access: str) -> list[str]:
    api = ghlogs._Session(access, transport)
    names = set()
    with api.client:
        installations = api.json("/user/installations")["installations"]
        for install in installations[:10]:
            repos = api.json(f"/user/installations/{int(install['id'])}/repositories")["repositories"]
            for repo in repos:
                if repo.get("private") is False or config.ALLOW_PRIVATE_REPOS:
                    names.add(str(repo["full_name"]))
    return sorted(names)


@router.get("/repos")
def repos(request: Request):
    try:
        return repositories(token(request))
    except ghlogs.AuthorizationRejected:
        _sessions.pop(request.cookies.get("dc_connect", ""), None)
        raise HTTPException(401, "Reconnect GitHub.") from None
    except (ghlogs.LogFetchError, KeyError, TypeError, ValueError):
        raise HTTPException(502, "Cannot list repositories. Check the GitHub App installation.") from None


def latest(access: str, name: str) -> ghlogs.RunRef:
    if name not in repositories(access):
        raise HTTPException(403, "Choose an authorized repository.")
    owner, repo = name.split("/")
    api = ghlogs._Session(access, transport)
    with api.client:
        runs = api.json(f"/repos/{name}/actions/runs?status=failure&per_page=1").get("workflow_runs")
    if not runs or runs[0].get("conclusion") != "failure":
        raise HTTPException(404, "No failed runs found.")
    return ghlogs.RunRef(owner, repo, int(runs[0]["id"]))
