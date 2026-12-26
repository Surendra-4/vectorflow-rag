"""Look at the live site and tell its owner, by an issue on GitHub, when it does not answer as it should. Stdlib only.

    python scripts/watch.py pages         the home page and the sign-in page
    python scripts/watch.py server        those and the server
    python scripts/watch.py deployment    everything, once a new version is live

`.github/workflows/watch.yml` and `smoke.yml` run it. Without GITHUB_TOKEN and GITHUB_REPOSITORY, as on one's own machine, it
looks and tells nobody. What is looked at is in scripts/smoke.py.

**One issue, not many mails.** When the site stops answering it opens one issue, given to the owner of the repository, whom
GitHub writes to. While that is open it adds a line after an hour and then every six, and closes it when all is well again. A
run is red only when it has said something: GitHub mails about a red run too, and every ten minutes would be 144 mails a day.
The issue is known by its title and by who opened it, so nobody can have it closed, or kept from being opened, with one of their own.

**Why the server is asked only four times a day.** It sleeps when nobody needs it. To start takes some 12 seconds of processor
time, of which the free plan has 4 hours a month, and wakes the database for five minutes, which has 100 compute hours. Asked
every ten minutes it could use up both by itself, and the host would stop the site. While an issue is open every run asks the
server too: else the next look at the pages would call it well again.
"""

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke  # noqa: E402

#: The titles, by which an issue is found again.
STOPPED = "The site does not answer as it should"
DEPLOYED = "The last deployment did not pass its check"
#: Who opens an issue with the token of a run.
ITSELF = "github-actions[bot]"
#: How long nothing more is said in an open issue: the first time, and after that.
FIRST_AGAIN, THEN = timedelta(hours=1), timedelta(hours=6)
#: Three looks half a minute apart. One that fails and then does not is no news.
TRIES, WAIT_S = 3, 30.0
#: The part of DEPLOYMENT.md that says what to do.
WHAT_TO_DO = "/blob/main/DEPLOYMENT.md#when-a-deployment-is-bad"


def _now() -> datetime:
    """Tests replace it."""
    return datetime.now(timezone.utc)


class Issues:
    """The issues of the repository that this run belongs to."""

    def __init__(self) -> None:
        self._at = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{os.environ['GITHUB_REPOSITORY']}/issues"
        self.repository = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}"
        self.run = f"{self.repository}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"

    def _call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        request = urllib.request.Request(self._at + path, None if body is None else json.dumps(body).encode(), {
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
        }, method=method)
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def open_with(self, title: str) -> Optional[Dict[str, Any]]:
        listed = self._call("GET", "?state=open&per_page=100&creator=github-actions%5Bbot%5D")
        return next((one for one in listed if one["title"] == title and one["user"]["login"] == ITSELF), None)

    def open(self, title: str, text: str) -> None:
        self._call("POST", "", {"title": title, "body": text, "assignees": [os.environ["GITHUB_REPOSITORY"].split("/")[0]]})

    def add(self, issue: Dict[str, Any], text: str) -> None:
        self._call("POST", f"/{issue['number']}/comments", {"body": text})

    def close(self, issue: Dict[str, Any], text: str) -> None:
        self.add(issue, text)
        self._call("PATCH", f"/{issue['number']}", {"state": "closed", "state_reason": "completed"})


def _time(said: str) -> datetime:
    return datetime.fromisoformat(said.replace("Z", "+00:00"))


def _is_due(issue: Dict[str, Any]) -> bool:
    return _now() - _time(issue["updated_at"]) >= (THEN if issue["comments"] else FIRST_AGAIN)


def _for_how_long(issue: Dict[str, Any]) -> str:
    minutes = round((_now() - _time(issue["created_at"])).total_seconds() / 60)
    return f"{minutes} minutes" if minutes < 120 else f"{round(minutes / 60)} hours"


def _warn(text: str) -> None:
    print(f"::warning::{text}" if os.environ.get("GITHUB_ACTIONS") else text)


def watch(what: str, site: str = smoke.ADDRESS, tries: int = TRIES, wait_s: float = WAIT_S) -> int:
    """What the run ends with: 0, or 1 if there is something to tell."""
    deployed = what == "deployment"
    title = DEPLOYED if deployed else STOPPED
    issues = Issues() if os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY") else None
    issue = None
    if issues is not None:
        try:
            issue = issues.open_with(title)
        except (OSError, ValueError) as error:  # GitHub is away: look all the same, and let the run itself be what is told
            _warn(f"GitHub did not say which issues are open ({error}).")
            issues = None

    def look() -> smoke.Look:
        fresh = smoke.Look(site)
        return fresh.whole() if deployed else fresh.light(server=what == "server" or issue is not None)

    verdict, seen = smoke.look_at(look, tries, wait_s)
    print(smoke.report(verdict, seen))
    table = smoke.as_markdown(verdict, seen)
    smoke.note_for_the_run(table)

    if verdict == smoke.UNKNOWN:
        _warn("The machine this ran on reaches nobody else either, so nothing can be said of the site.")
        return int(deployed)  # the watch looks again in ten minutes, and nobody looks at this deployment again
    if verdict == smoke.GOOD:
        if issues is not None and issue is not None:
            issues.close(issue, f"All is well again, about {_for_how_long(issue)} after this was opened. [The run]({issues.run})")
            print(f"Closed issue #{issue['number']}.")
        return 0
    if issues is None:
        return 1
    if issue is None:
        issues.open(title, f"{table}\n[What to do]({issues.repository}{WHAT_TO_DO}). [The run that found it]({issues.run}). "
                           "This is closed by itself once all is well again.")
        return 1
    if deployed or _is_due(issue):
        issues.add(issue, f"{'The next deployment did not pass either.' if deployed else f'Still so after {_for_how_long(issue)}.'}\n\n"
                          f"{table}\n[The run]({issues.run})")
        return 1
    _warn(f"Still so. Issue #{issue['number']} says it already.")
    return 0


def main(args: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("what", choices=["pages", "server", "deployment"])
    parser.add_argument("--site", default=smoke.ADDRESS, help="(default: %(default)s)")
    asked = parser.parse_args(args)
    return watch(asked.what, asked.site)


if __name__ == "__main__":
    sys.exit(main())
