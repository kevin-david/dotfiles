#!/usr/bin/env python3
"""Read existing Entire reviews for a pinned GitHub pull request commit."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

PRESETS = {"code-review": "Code review", "slop": "Slop"}


def read_entire(*args: str) -> dict[str, Any]:
    env = os.environ.copy()
    config_dir = Path(env.get("ENTIRE_CONFIG_DIR") or Path.home() / ".config" / "entire")
    if "ENTIRE_TOKEN_STORE" not in env and (config_dir / "tokens.json").is_file():
        env["ENTIRE_TOKEN_STORE"] = "file"
    result = subprocess.run(["entire", *args], capture_output=True, text=True, timeout=20, check=False, env=env)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"Entire CLI exited {result.returncode}")
    return json.loads(result.stdout)


def fetch_review(repo: str, pr: int, branch: str, head: str, *, base: str | None = None) -> tuple[str, bool]:
    """Return the private report and whether both presets reviewed the requested diff."""
    owner, name = repo.split("/")
    project = f"gh/{owner}"
    trail = read_entire("trail", "show", "--project", project, "--repo", f"gh/{repo}", "--branch", branch, "--json")
    changes = [
        change
        for change in trail["changes"]
        if change["repository"].casefold() == name.casefold() and change["branch"] == branch
    ]
    if len(changes) != 1:
        raise ValueError("expected one matching repository change on the Entire Trail")
    endpoint = f"/api/v1/trails/{project}/{name}/{changes[0]['number']}"
    change = read_entire("api", "--to", "cell", endpoint)
    if change["gh_pr_id"] != pr or change["head_sha"] != head:
        raise ValueError("Entire change does not match the GitHub PR and head")

    sections = [f"## Entire reviews for `{head[:12]}`", f"[Entire change]({change['url']})"]
    agents = {row["agent"]["preset"]["id"]: row for row in change["agents"] if row["agent"].get("preset")}
    completed = {}
    for preset, name in PRESETS.items():
        row = agents.get(preset) or {}
        run = row.get("latest_run") or {}
        reading = row.get("reading") or {}
        if not run:
            sections.append(f"- **{name}** — no run")
        elif run["head_sha"] != head:
            sections.append(f"- **{name}** — latest run is for `{run['head_sha'][:12]}`")
        elif run["status"] != "succeeded":
            error = f" ({run['error']})" if run.get("error") else ""
            sections.append(f"- **{name}** — {run['status']}{error}")
        elif reading.get("head_sha") != head or reading.get("run_id") != run["id"]:
            sections.append(f"- **{name}** — result unavailable for the completed run")
        else:
            if base is not None:
                detail = read_entire("project", "agent", "run", "show", run["id"], "--project", project, "--json")
                reviewed = (detail.get("mode") or {}).get("reviewed") or {}
                if reviewed.get("diff_base_sha") != base:
                    sections.append(f"- **{name}** — no completed result for the requested diff base")
                    continue
            sections.append(f"- **{name}** — completed. {reading.get('summary') or 'No summary supplied.'}")
            completed[run["id"]] = name

    if completed:
        comments = read_entire("api", "--to", "cell", endpoint + "/reviews/comments")["comments"]
        for comment in comments:
            name = completed.get((comment.get("source") or {}).get("run_id"))
            if name is not None and comment["status"] == "open":
                location = comment.get("location") or {}
                path = location.get("file_path")
                anchor = f" `{path}:{location['start_line']}`" if path and location.get("start_line") else ""
                sections.append(f"\n**{name} · {comment['severity']}**{anchor}\n\n{comment['body']}")

    return "\n".join(sections), len(completed) == len(PRESETS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("pr", type=int)
    parser.add_argument("branch")
    parser.add_argument("head")
    args = parser.parse_args()
    try:
        report, complete = fetch_review(args.repo, args.pr, args.branch, args.head)
    except (ValueError, OSError, subprocess.TimeoutExpired, KeyError, TypeError) as error:
        print(f"Entire review unavailable: {error}", file=sys.stderr)
        return 2
    print(report)
    return 0 if complete else 2


if __name__ == "__main__":
    sys.exit(main())
