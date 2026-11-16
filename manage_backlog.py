#!/usr/bin/env python3
"""
Create GitHub issues and a GitHub Project from a backlog file.

The backlog file describes one epic, its phases and their tasks. This script
turns it into issues linked as sub-issues (epic -> phase -> task) and, if
asked, a Project that holds them all.

It uses the GitHub CLI, so it runs under your own login:

    gh auth status                      # must be logged in
    gh auth refresh -s project          # only needed for --project

Usage:

    python manage_backlog.py                         # dry run: show what would be created
    python manage_backlog.py --apply                 # create the issues and link them
    python manage_backlog.py --apply --project "movePaser watchlist"
    python manage_backlog.py --apply --only fix-light-check --only phase-0

Nothing is created without --apply. Every created issue is recorded in a
state file beside the backlog file, so a second run creates only what is
missing and never duplicates an issue. Keep the state file with the backlog.
"""
import argparse
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_BACKLOG = Path(__file__).parent / "docs" / "backlog" / "watchlist_backlog.json"

log = logging.getLogger("backlog")


class GhError(RuntimeError):
    """A gh command failed."""


def gh(*args: str, stdin: str | None = None) -> str:
    """Run one gh command and return its standard output."""
    try:
        result = subprocess.run(
            ["gh", *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except FileNotFoundError as e:
        raise GhError("The GitHub CLI (gh) is not installed or not on PATH. See https://cli.github.com") from e
    if result.returncode != 0:
        raise GhError(f"gh {' '.join(args[:3])} ... failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def gh_retry(*args: str, attempts: int = 4) -> str:
    """Run a gh command that is safe to repeat, retrying when GitHub itself fails."""
    for attempt in range(1, attempts + 1):
        try:
            return gh(*args)
        except GhError as e:
            if attempt == attempts:
                raise
            wait = 5 * attempt
            log.warning("GitHub call failed (%s). Trying again in %d seconds.", str(e).splitlines()[0][:120], wait)
            time.sleep(wait)
    raise AssertionError("unreachable")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


# ---------------------------------------------------------------------------
# Turning the backlog into a flat, ordered list of issues
# ---------------------------------------------------------------------------

def refs_lines(item: dict) -> list[str]:
    lines = []
    if item.get("covers"):
        lines.append(f"**Covers:** {', '.join(item['covers'])}")
    if item.get("accept"):
        lines.append(f"**Acceptance tests:** {', '.join(item['accept'])}")
    return lines


def epic_body(backlog: dict) -> str:
    epic = backlog["epic"]
    parts = [epic["summary"], "", "**Goals**", ""]
    parts += [f"- {goal}" for goal in epic.get("goals", [])]
    parts += ["", "The phases are sub-issues of this issue, in the order they are built.", "", backlog.get("note", "")]
    return "\n".join(parts).strip() + "\n"


def feature_body(backlog: dict, feature: dict) -> str:
    parts = [feature["summary"], ""]
    if feature.get("optional"):
        parts += ["_Optional: not needed for the first working version._", ""]
    parts += refs_lines(feature)
    if feature.get("done_when"):
        parts += ["", f"**Done when:** {feature['done_when']}"]
    parts += ["", "The tasks are sub-issues of this issue.", "", backlog.get("note", "")]
    return "\n".join(parts).strip() + "\n"


def task_body(backlog: dict, task: dict) -> str:
    parts = [task["summary"], ""]
    if task.get("optional"):
        parts += ["_Optional: not needed for the first working version._", ""]
    parts += refs_lines(task)
    parts += ["", backlog.get("note", "")]
    return "\n".join(parts).strip() + "\n"


def plan(backlog: dict, only: list[str]) -> list[dict]:
    """Every issue to create, parents before children."""
    known = {f["key"] for f in backlog["features"]}
    unknown = [key for key in only if key not in known]
    if unknown:
        raise SystemExit(f"Unknown phase key(s): {', '.join(unknown)}. Known keys: {', '.join(sorted(known))}")

    items = [{
        "key": backlog["epic"]["key"],
        "parent": None,
        "title": backlog["epic"]["title"],
        "body": epic_body(backlog),
        "labels": ["epic"],
    }]
    for feature in backlog["features"]:
        if only and feature["key"] not in only:
            continue
        labels = ["phase"] + (["optional"] if feature.get("optional") else [])
        items.append({
            "key": feature["key"],
            "parent": backlog["epic"]["key"],
            "title": feature["title"],
            "body": feature_body(backlog, feature),
            "labels": labels,
        })
        for task in feature["tasks"]:
            labels = ["task"] + (["optional"] if task.get("optional") or feature.get("optional") else [])
            items.append({
                "key": f"{feature['key']}/{slug(task['title'])}",
                "parent": feature["key"],
                "title": f"[{feature['short']}] {task['title']}",
                "body": task_body(backlog, task),
                "labels": labels,
            })
    keys = [item["key"] for item in items]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise SystemExit(f"Two tasks in one phase have the same title: {', '.join(duplicates)}")
    return items


# ---------------------------------------------------------------------------
# State: which issues already exist
# ---------------------------------------------------------------------------

def load_state(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"repo": None, "issues": {}, "project": None}


def save_state(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def show_plan(items: list[dict], state: dict, project: str | None) -> None:
    existing = state["issues"]
    for item in items:
        depth = 0 if item["parent"] is None else (1 if "/" not in item["key"] else 2)
        mark = f"#{existing[item['key']]['number']}" if item["key"] in existing else "new"
        log.info("%s%s  (%s; %s)", "    " * depth, item["title"], ", ".join(item["labels"]), mark)
    new = sum(1 for item in items if item["key"] not in existing)
    log.info("")
    log.info("%d issues in the plan: %d to create, %d already exist.", len(items), new, len(items) - new)
    if project:
        log.info("Project %r would hold all of them.", project)
    log.info("This was a dry run. Add --apply to create them.")


def ensure_labels(repo: str, labels: dict) -> None:
    for name, spec in labels.items():
        gh("label", "create", name, "--repo", repo, "--color", spec["color"],
           "--description", spec["description"], "--force")
    log.info("Labels ready: %s", ", ".join(labels))


def create_issues(repo: str, items: list[dict], state: dict, state_path: Path, pause: float) -> None:
    for item in items:
        if item["key"] in state["issues"]:
            continue
        args = ["issue", "create", "--repo", repo, "--title", item["title"], "--body-file", "-"]
        for label in item["labels"]:
            args += ["--label", label]
        url = gh(*args, stdin=item["body"]).splitlines()[-1].strip()
        number = int(url.rstrip("/").rsplit("/", 1)[1])
        issue_id = int(gh("api", f"repos/{repo}/issues/{number}", "--jq", ".id"))
        state["issues"][item["key"]] = {"number": number, "id": issue_id, "url": url,
                                        "linked": False, "in_project": False}
        save_state(state_path, state)  # after every issue, so an interrupted run can resume
        log.info("Created #%d  %s", number, item["title"])
        time.sleep(pause)


def link_sub_issues(repo: str, items: list[dict], state: dict, state_path: Path, pause: float) -> None:
    for item in items:
        record = state["issues"][item["key"]]
        if item["parent"] is None or record["linked"]:
            continue
        parent = state["issues"][item["parent"]]
        try:
            gh("api", "--method", "POST", f"repos/{repo}/issues/{parent['number']}/sub_issues",
               "-F", f"sub_issue_id={record['id']}")
        except GhError as e:
            # A sub-issue that is already attached is reported as a validation error.
            if "already" not in str(e).lower() and "duplicate" not in str(e).lower():
                raise
        record["linked"] = True
        save_state(state_path, state)
        log.info("Linked #%d under #%d", record["number"], parent["number"])
        time.sleep(pause)


def fill_project(repo: str, title: str, items: list[dict], state: dict, state_path: Path, pause: float) -> None:
    owner = repo.split("/")[0]
    if not state.get("project"):
        try:
            created = json.loads(gh("project", "create", "--owner", owner, "--title", title, "--format", "json"))
        except GhError as e:
            raise GhError(f"{e}\nIf this is a permissions error, run: gh auth refresh -s project") from e
        state["project"] = {"number": created["number"], "url": created.get("url"), "title": title}
        save_state(state_path, state)
        log.info("Created project %r: %s", title, created.get("url"))
        try:
            gh("project", "link", str(created["number"]), "--owner", owner, "--repo", repo)
        except GhError as e:
            log.warning("Could not link the project to the repository (it still works): %s", e)
    number = str(state["project"]["number"])
    for item in items:
        record = state["issues"][item["key"]]
        if record["in_project"]:
            continue
        gh_retry("project", "item-add", number, "--owner", owner, "--url", record["url"])
        record["in_project"] = True
        save_state(state_path, state)
        time.sleep(pause)
    log.info("Project holds %d issues: %s", len(items), state["project"].get("url"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backlog", type=Path, default=DEFAULT_BACKLOG, help="backlog JSON file")
    parser.add_argument("--repo", help="owner/name; default is the repository of the current folder")
    parser.add_argument("--apply", action="store_true", help="create the issues (default is a dry run)")
    parser.add_argument("--project", metavar="TITLE", help="also create a Project with this title and add the issues")
    parser.add_argument("--only", action="append", default=[], metavar="KEY",
                        help="create only this phase (repeatable); the epic is always included")
    parser.add_argument("--pause", type=float, default=1.0, help="seconds between GitHub calls (default 1.0)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    backlog = json.loads(args.backlog.read_text(encoding="utf-8"))
    state_path = args.backlog.with_suffix(".state.json")
    state = load_state(state_path)
    items = plan(backlog, args.only)

    if not args.apply:
        show_plan(items, state, args.project)
        return 0

    try:
        gh("auth", "status")
        repo = args.repo or gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
        if state["repo"] and state["repo"] != repo:
            log.error("The state file belongs to %s, not %s. Use another backlog file or delete %s.",
                      state["repo"], repo, state_path.name)
            return 1
        state["repo"] = repo
        log.info("Repository: %s", repo)
        ensure_labels(repo, backlog["labels"])
        create_issues(repo, items, state, state_path, args.pause)
        link_sub_issues(repo, items, state, state_path, args.pause)
        if args.project:
            fill_project(repo, args.project, items, state, state_path, args.pause)
    except GhError as e:
        log.error("%s", e)
        log.error("Stopped. What was created is recorded in %s; run the same command again to continue.",
                  state_path.name)
        return 1

    log.info("Done. Epic: %s", state["issues"][backlog["epic"]["key"]]["url"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
