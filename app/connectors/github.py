"""GitHub OAuth connector — inspect repos and open issues/PRs after UI approval."""

from __future__ import annotations

from typing import Any

from ..gateway import GatewayError, find_connector, gateway_request


def describe(snapshot: dict[str, Any]) -> dict[str, Any]:
    conn = find_connector(snapshot, "github")
    account = None
    if conn:
        account = conn.get("account") or conn.get("display_name") or conn.get("username")
    return {"available": bool(conn), "style": "oauth", "account": account, "connector": conn}


def _cid(snapshot: dict[str, Any]) -> str:
    conn = find_connector(snapshot, "github")
    if not conn:
        raise GatewayError("GitHub connector is not attached to this Sprite.")
    return conn["connection_id"]


async def call(snapshot: dict[str, Any], path: str, method: str = "GET", json_body: Any = None) -> Any:
    result = await gateway_request(
        "github",
        _cid(snapshot),
        path.lstrip("/"),
        method=method,
        json_body=json_body,
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    )
    return result["body"]


async def inspect_repo(snapshot: dict[str, Any], repo: str) -> dict[str, Any]:
    owner, name = _split(repo)
    repo_data = await call(snapshot, f"repos/{owner}/{name}")
    default_branch = repo_data.get("default_branch") or "main"
    try:
        languages = await call(snapshot, f"repos/{owner}/{name}/languages")
    except GatewayError:
        languages = {}
    try:
        readme = await call(snapshot, f"repos/{owner}/{name}/readme")
        readme_name = readme.get("name") if isinstance(readme, dict) else None
    except GatewayError:
        readme_name = None
    return {
        "full_name": repo_data.get("full_name") or f"{owner}/{name}",
        "description": repo_data.get("description"),
        "default_branch": default_branch,
        "html_url": repo_data.get("html_url"),
        "private": repo_data.get("private"),
        "languages": languages,
        "readme": readme_name,
        "open_issues": repo_data.get("open_issues_count"),
    }


async def create_issue(snapshot: dict[str, Any], repo: str, title: str, body: str) -> dict[str, Any]:
    owner, name = _split(repo)
    data = await call(
        snapshot,
        f"repos/{owner}/{name}/issues",
        method="POST",
        json_body={"title": title, "body": body},
    )
    return {
        "number": data.get("number"),
        "html_url": data.get("html_url"),
        "title": data.get("title"),
        "kind": "issue",
    }


async def create_pull_request(
    snapshot: dict[str, Any],
    repo: str,
    *,
    title: str,
    body: str,
    branch: str,
    file_path: str,
    file_content: str,
    commit_message: str,
) -> dict[str, Any]:
    owner, name = _split(repo)
    repo_data = await call(snapshot, f"repos/{owner}/{name}")
    default_branch = repo_data.get("default_branch") or "main"
    ref = await call(snapshot, f"repos/{owner}/{name}/git/ref/heads/{default_branch}")
    sha = (ref.get("object") or {}).get("sha")
    if not sha:
        raise GatewayError(f"Could not resolve SHA for {default_branch}")
    # Create branch
    try:
        await call(
            snapshot,
            f"repos/{owner}/{name}/git/refs",
            method="POST",
            json_body={"ref": f"refs/heads/{branch}", "sha": sha},
        )
    except GatewayError as exc:
        # Branch may already exist — keep going if so
        if exc.status not in {409, 422}:
            raise
    import base64

    encoded = base64.b64encode(file_content.encode("utf-8")).decode("ascii")
    put_body: dict[str, Any] = {
        "message": commit_message,
        "content": encoded,
        "branch": branch,
    }
    # If the file already exists on the branch, we need its sha
    try:
        existing = await call(snapshot, f"repos/{owner}/{name}/contents/{file_path}?ref={branch}")
        if isinstance(existing, dict) and existing.get("sha"):
            put_body["sha"] = existing["sha"]
    except GatewayError:
        pass
    await call(
        snapshot,
        f"repos/{owner}/{name}/contents/{file_path}",
        method="PUT",
        json_body=put_body,
    )
    pr = await call(
        snapshot,
        f"repos/{owner}/{name}/pulls",
        method="POST",
        json_body={"title": title, "head": branch, "base": default_branch, "body": body},
    )
    return {
        "number": pr.get("number"),
        "html_url": pr.get("html_url"),
        "title": pr.get("title"),
        "kind": "pull_request",
        "branch": branch,
        "base": default_branch,
    }


def _split(repo: str) -> tuple[str, str]:
    repo = repo.strip().removeprefix("https://github.com/").removeprefix("http://github.com/").strip("/")
    parts = repo.split("/")
    if len(parts) < 2:
        raise ValueError("Repository must look like owner/name")
    return parts[0], parts[1]
