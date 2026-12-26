"""Optional bounded run comparison. Only the failed repository is queried."""

import re
from datetime import datetime
from pathlib import PurePosixPath
from urllib.parse import urlencode

from devops_copilot import ghlogs, redact
from devops_copilot.workflow_verification import parse_yaml

BUDGET = 10


def _previous(session: ghlogs._Session, base: str, ref: ghlogs.RunRef, run: dict) -> tuple[dict, bool]:
    attempt = ref.attempt or int(run.get("run_attempt", 1))
    # Reserve eight requests for branch lookup, comparison, workflow and runner metadata.
    for number in range(attempt - 1, max(0, attempt - 3), -1):
        prior = session.json(f"{base}/actions/runs/{ref.run_id}/attempts/{number}")
        if prior.get("conclusion") == "success":
            return prior, False
    workflow = int(run["workflow_id"])
    repo = run["repository"]
    origin = (run.get("head_repository") or {}).get("id")
    branch = run.get("head_branch")
    default = repo.get("default_branch")
    choices: list[tuple[dict, bool]] = []
    pr = run["event"] in {"pull_request", "pull_request_target"}
    for fallback in (False, True):
        if fallback and not default:
            default = session.json(base)["default_branch"]
        event = "push" if fallback else run["event"]
        name = default if fallback else branch
        identity = repo.get("id") if fallback else origin
        if not name or not identity or (fallback and name == branch and identity == origin and event == run["event"]):
            continue
        query = urlencode(
            {
                "event": event,
                "branch": name,
                "status": "success",
                "created": "<" + run["created_at"],
                "per_page": 100,
            }
        )
        rows = session.json(f"{base}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
        matches = [
            r
            for r in rows
            if r.get("workflow_id") == workflow
            and r.get("event") == event
            and r.get("conclusion") == "success"
            and r.get("head_branch") == name
            and (r.get("head_repository") or {}).get("id") == identity
            and r["created_at"] < run["created_at"]
            and r["id"] != ref.run_id
            and (r.get("updated_at") or r["created_at"]) <= run["created_at"]
        ]
        if matches:
            choices.append((max(matches, key=lambda r: (r["created_at"], r["id"])), fallback))
            if not pr:
                break
    return max(choices, key=lambda item: (item[0]["created_at"], not item[1]), default=({}, False))


def _age(seconds: int) -> str:
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        if seconds >= size or size == 1:
            count = seconds // size
            return f"{count} {unit}" + ("s" if count != 1 else "")
    raise ValueError


def compare(
    session: ghlogs._Session, base: str, ref: ghlogs.RunRef, run: dict, job: dict, workflow: str | None, text: str
) -> dict:
    previous, fallback = _previous(session, base, ref, run)
    if not previous:
        return {"notice": "No earlier successful run found for this workflow and event."}
    root = f"https://github.com/{ref.owner}/{ref.repo}"
    rid = int(previous["id"])
    attempt = int(previous.get("run_attempt", 1))
    end = run.get("run_started_at") or run["created_at"]
    start = previous.get("run_started_at") or previous["created_at"]
    age = int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())
    result: dict = {
        "event": _safe(previous["event"]),
        "age_seconds": max(0, age),
        "run_id": rid,
        "run_url": f"{root}/actions/runs/{rid}/attempts/{attempt}",
        "branch": _safe(previous["head_branch"]),
        "fallback": fallback,
    }

    old, new = previous["head_sha"], run["head_sha"]
    if not all(re.fullmatch("[a-f0-9]{40}", s) for s in (old, new)):
        raise ValueError
    if old == new:
        result.update(
            commits=0, notice="No code changed. Runner, dependency, network or flaky test differences are possible."
        )
    else:
        data = session.json(f"{base}/compare/{old}...{new}?per_page=1")
        result.update(commits=int(data["total_commits"]), compare_url=f"{root}/compare/{old}...{new}", files={})
        if data["status"] != "ahead":
            result["notice"] = "Histories diverged or moved backwards. GitHub shows changes from the merge base only."
        paths = [row["filename"] for row in data["files"]]
        for path in paths:
            result["files"].setdefault(_category(path), []).append(_safe(path))
        if len(paths) >= 300:
            result["truncated"] = True
        if workflow and (run.get("path") or "").split("@")[0] in paths:
            _, before = ghlogs._workflow(session, base, previous)
            if before:
                try:
                    result["workflow_changes"], result["failed_settings"] = _workflow_changes(before, workflow, job)
                except (TypeError, AttributeError, ValueError, RecursionError):
                    result["workflow_notice"] = "Workflow settings could not be compared."
            else:
                result["workflow_notice"] = "Previous workflow unavailable."
    current = _image(text)
    if current:
        try:
            suffix = f"/attempts/{attempt}" if rid == ref.run_id or attempt > 1 else ""
            jobs = session.json(f"{base}/actions/runs/{rid}{suffix}/jobs?per_page=100")["jobs"]
            matches = [j for j in jobs if j["name"] == job["name"] and j["conclusion"] == "success"]
            if len(matches) == 1:
                image = _image(ghlogs._job_log(session, base, int(matches[0]["id"])))
                if image and image != current:
                    result["runner_image"] = f"{image} -> {current}"
        except ghlogs.LogFetchError as exc:
            result["image_notice"] = "Runner image: " + failure(exc)
    return result


def _category(path: str) -> str:
    name = PurePosixPath(path).name
    if path.startswith(".github/workflows/"):
        return "workflow"
    if name.startswith("Dockerfile") or name.endswith(".Dockerfile"):
        return "Dockerfile"
    if (
        name.endswith((".lock", "-lock.json", ".csproj"))
        or name.startswith("requirements")
        or name
        in {
            "package.json",
            "pnpm-lock.yaml",
            "pyproject.toml",
            "go.mod",
            "go.sum",
            "Cargo.toml",
            "rust-toolchain",
            "rust-toolchain.toml",
            "npm-shrinkwrap.json",
            "pom.xml",
            "Pipfile",
            "Gemfile",
            "composer.json",
            "build.gradle",
            "build.gradle.kts",
            "gradle.lockfile",
        }
    ):
        return "dependencies"
    if (
        name
        in {"Makefile", "CMakeLists.txt", "tsconfig.json", "setup.cfg", "tox.ini", "build.xml", "gradle.properties"}
        or ".config." in name
    ):
        return "build"
    return "other"


def _settings(text: str, failed: dict) -> tuple[dict[str, str], set[str]]:
    if re.search(r"(?:^|\s)[*&]\S", text):
        raise ValueError
    jobs = parse_yaml(text).get("jobs", {})
    values = {}
    linked: set[str] = set()
    matching = [k for k, v in jobs.items() if v.get("name", k) == failed.get("name")]
    failed_steps = {step.get("name") for step in failed.get("steps", []) if step.get("conclusion") in ghlogs.FAILED}
    for name, job in jobs.items():
        if matching == [name]:
            linked.add(f"{name} runs-on")
            steps = job.get("steps", [])
            hits = [step for step in steps if (step.get("name") or "Run " + step.get("uses", "")) in failed_steps]
            if len(hits) == 1 and "uses" in hits[0]:
                linked.add(f"{name} {hits[0]['uses'].partition('@')[0]}")
        if "runs-on" in job:
            values[f"{name} runs-on"] = str(job["runs-on"])
        for step in [job, *job.get("steps", [])]:
            action, sep, version = step.get("uses", "").partition("@")
            if sep:
                key = f"{name} {action}"
                values[key] = values.get(key, "") + (", " if key in values else "") + version
    return values, linked


def _workflow_changes(before: str, after: str, job: dict) -> tuple[list[str], list[str]]:
    old, _ = _settings(before, {})
    new, linked = _settings(after, job)
    changes: list[str] = []
    relevant = []
    for key, value in new.items():
        if key not in old or value == old[key]:
            continue
        display = f"{_safe(key)}: {_safe(old[key])} -> {_safe(value)}"
        if len(changes) < 20:
            changes.append(display)
        if key in linked and "," not in value and "," not in old[key]:
            relevant.append(display)
    return changes, relevant


def _image(text: str) -> str | None:
    group = re.search(r"##\[group\]Runner Image[ \t]*\r?$", text[:16000], re.MULTILINE)
    if not group:
        return None
    header = text[group.end() : group.end() + 1000].split("##[endgroup]", 1)[0]
    match = re.search(r"\bVersion:\s*([\d.]{1,40})", header)
    return match[1] if match else None


_WORKSPACE = re.compile(r"^(?:/(?:home|Users)/runner/work|[A-Za-z]:/a|/__w)/([^/]+)/\1/", re.IGNORECASE)
_LOCATION = re.compile(
    r"""File\s+["']([^"']+)["'],\s*line\s+\d+|(?<![\w./\\-])((?:[A-Za-z]:)?[\w./\\-]+)(?::(?:\d+\b|\[\d+,\d+\])|\(\d+,\d+\):\s*error (?:TS|CS)\d+)"""
)
_VENDOR = {".venv", "site-packages", "node_modules"}


def _vendor(path: str) -> bool:
    return bool(_VENDOR.intersection(path.casefold().split("/")))


def _resolve(location: str, paths: list[str]) -> str | None:
    location = location.replace("\\", "/")
    if _vendor(location) or ".." in location.split("/"):
        return None
    windows = bool(re.match(r"^[A-Za-z]:/", location))
    location = _WORKSPACE.sub("", location).removeprefix("./")
    absolute = location.startswith("/")
    location = location.lstrip("/")
    if not location:
        return None
    key = location.casefold() if windows else location
    matches = []
    for path in paths:
        candidate = path.casefold() if windows else path
        if candidate == key or candidate.endswith("/" + key) or (absolute and key.endswith("/" + candidate)):
            matches.append(path)
    return matches[0] if len(matches) == 1 else None


def _locations(files: dict, rows: list[dict]) -> dict[str, int]:
    paths = [p for names in files.values() for p in names]
    found: dict[str, int] = {}
    for row in rows:
        locations = [row["path"]] if "path" in row else [m[1] or m[2] for m in _LOCATION.finditer(row["text"])]
        for location in locations:
            path = _resolve(location, paths)
            if path:
                found.setdefault(path, row["line"])
    return found


def suspects(comparison: dict, result: dict, nearby: list[dict] | None = None) -> list[str]:
    """Use bounded diagnostic context, never upgrade the diagnosis."""
    files = {group: [p for p in paths if not _vendor(p)] for group, paths in comparison.get("files", {}).items()}
    proof = "\n".join(e["text"] for e in result["evidence"])
    if result.get("first_error"):
        proof += "\n" + result["first_error"]["text"]
    rows = list(result["evidence"])
    if result.get("first_error"):
        rows.append(result["first_error"])
    if not rows and len(result.get("excerpt", [])) == 1:
        rows = result["excerpt"]
    locations = _locations(files, nearby if nearby is not None else rows)
    reasons = [f"Possible: {path} changed and log line {n} points there." for path, n in locations.items()]
    reasons.extend(
        f"Possible: {setting} changed in the failed job or step." for setting in comparison.get("failed_settings", [])
    )
    # A relative import or a manifest from a different ecosystem is weak evidence.
    manifests: set[str] = set()
    reason = "a module is missing"
    js = {"yarn.lock", "package-lock.json", "package.json", "pnpm-lock.yaml", "bun.lock", "npm-shrinkwrap.json"}
    if re.search(r"\bnpm (?:ERR!|error).*(?:\bERESOLVE\b|peer dep(?:endency)?)", proof):
        manifests = js
        reason = "npm reports a dependency conflict"
    elif re.search(r"\brequires rustc \d", proof):
        manifests = {"Cargo.toml", "Cargo.lock", "rust-toolchain", "rust-toolchain.toml"}
        reason = "Cargo requires a different rustc version"
    elif re.search(r"""Cannot find (?:module|package) ['"][@\w-]""", proof):
        manifests = js
    elif re.search(r"No module named|ModuleNotFoundError", proof):
        manifests = {"uv.lock", "pyproject.toml", "Pipfile", "Pipfile.lock", "poetry.lock"}
        manifests.update(
            PurePosixPath(p).name
            for p in files.get("dependencies", [])
            if PurePosixPath(p).name.startswith("requirements")
        )
    reasons.extend(
        f"Possible: {p} changed and {reason}."
        for p in files.get("dependencies", [])
        if PurePosixPath(p).name in manifests and p not in locations
    )
    if re.search(r"docker build.*fail|failed to solve:|Dockerfile:\d+", proof, re.IGNORECASE):
        reasons.extend(
            f"Possible: {p} changed and the Docker build failed."
            for p in files.get("Dockerfile", [])
            if p not in locations
        )
    return reasons[:3]


def failure(exc: ghlogs.LogFetchError) -> str:
    reason = {
        404: "run or commit missing or private (404)",
        429: "rate limit reached",
        504: "request timed out",
        413: "response too large",
        403: "insufficient permission",
    }.get(exc.status, "GitHub request failed")
    if "HTTP 429" in str(exc):
        reason = "rate limit reached"
    elif "HTTP 403" in str(exc) or "rejected" in str(exc):
        reason = "insufficient permission"
    return f"Comparison unavailable ({reason})."


def _safe(value: str) -> str:
    if len(value) > 4096:
        return "(oversized value omitted)"
    clean = redact.redact(value)[0]
    display = "".join(c if c.isprintable() else " " for c in clean)
    return re.sub(r"[^\w ./+:=-]", "·", display)[:160]


def markdown(data: dict) -> str:
    lines = ["### What changed", ""]
    if data["suspects"]:
        lines.extend(f"- `{reason}`" for reason in data["suspects"])
        lines.append("")
    if "run_id" in data:
        label = "default branch fallback" if data["fallback"] else "same branch"
        lines.append(
            f"Compared with [run {data['run_id']}]({data['run_url']}) on `{data['branch']}` ({data['event']}, {label}, {_age(data['age_seconds'])} earlier)."
        )
        if data.get("compare_url"):
            unit = "commit" if data["commits"] == 1 else "commits"
            lines.append(f"[Compare {data['commits']} {unit}]({data['compare_url']})")
    for field in ("notice", "workflow_notice", "image_notice"):
        if field in data:
            lines.extend(["", data[field]])
    for category in ("workflow", "dependencies", "Dockerfile", "build", "other"):
        names = data.get("files", {}).get(category, [])
        if names:
            lines.append(f"- {category}: " + ", ".join(f"`{name}`" for name in names[:10]))
            if len(names) > 10:
                lines[-1] += f" (+{len(names) - 10} more)"
    if data.get("truncated"):
        lines.append("- GitHub may have truncated the file list at 300.")
    lines.extend(f"- `{change}`" for change in data.get("workflow_changes", []))
    if data.get("runner_image"):
        lines.append(f"- Runner image: `{data['runner_image']}`")
    return "\n".join(lines)
