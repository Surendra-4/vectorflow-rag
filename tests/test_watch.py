"""The watch tells the owner once, now and then again, and when it is over. One stand-in for the site and one for GitHub, both on this machine."""

import json
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests.test_smoke import ROOT, Site, nobody, script

watch = script("watch")
smoke = watch.smoke
BEGAN = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


class GitHub:
    """Keeps issues as GitHub does, as far as the watch uses it."""

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                sent = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
                outer.calls.append((self.command, self.path))
                status, said = (503, {}) if outer.away else (200, outer.do(self.command, self.path, sent))
                body = json.dumps(said).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PATCH = answer

            def log_message(self, *_):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.now, self.away, self.calls, self.issues, self.comments = BEGAN, False, [], [], []
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def do(self, method, path, sent):
        assert path.startswith("/repos/someone/site/issues")
        rest = path[len("/repos/someone/site/issues"):]
        at = self.now.isoformat().replace("+00:00", "Z")
        if method == "GET":
            assert rest == "?state=open&per_page=100&creator=github-actions%5Bbot%5D"
            return [issue for issue in self.issues if issue["state"] == "open"]
        if not rest:
            self.issues.append({**sent, "number": len(self.issues) + 1, "state": "open", "user": {"login": watch.ITSELF},
                                "comments": 0, "created_at": at, "updated_at": at})
            return self.issues[-1]
        issue = self.issues[int(rest.split("/")[1]) - 1]
        issue["updated_at"] = at
        if rest.endswith("/comments"):
            issue["comments"] += 1
            self.comments.append(sent["body"])
        else:
            issue.update(sent)
        return issue


@pytest.fixture
def github(monkeypatch):
    stand_in = GitHub()
    monkeypatch.setenv("GITHUB_API_URL", f"http://127.0.0.1:{stand_in.server.server_port}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/site")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.example")
    monkeypatch.setenv("GITHUB_RUN_ID", "7")
    monkeypatch.setenv("GITHUB_TOKEN", secrets.token_hex(8))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(watch, "_now", lambda: stand_in.now)
    yield stand_in
    stand_in.server.shutdown()
    stand_in.server.server_close()


@pytest.fixture
def site():
    stand_in = Site()
    yield stand_in
    stand_in.close()


def run(site, what="pages", minutes_later=0, github=None):
    if github:
        github.now += timedelta(minutes=minutes_later)
    return watch.watch(what, site.at, tries=1)


def test_says_nothing_while_all_is_well(site, github):
    assert [run(site, what) for what in ("pages", "server", "deployment")] == [0, 0, 0]
    assert github.issues == []


def test_tells_the_owner_once_then_after_an_hour_then_every_six_and_when_it_is_over(site, github):
    good = site.pages["/"]
    site.pages["/"] = site.page(status=500)
    # Red, and so a mail, only when there is something new to say.
    said = [run(site, minutes_later=10, github=github) for _ in range(6 * 14)]
    [issue] = github.issues
    assert issue["title"] == watch.STOPPED and issue["assignees"] == ["someone"]
    assert "| **wrong** | `/` | 500" in issue["body"]
    assert "(https://github.example/someone/site/blob/main/DEPLOYMENT.md#when-a-deployment-is-bad)" in issue["body"]
    assert "(https://github.example/someone/site/actions/runs/7)" in issue["body"]
    assert [n * 10 for n, red in enumerate(said) if red] == [0, 60, 60 + 360, 60 + 720]
    assert [text.split("\n")[0] for text in github.comments] == [f"Still so after {what}." for what in ("60 minutes", "7 hours", "13 hours")]

    site.pages["/"] = good
    assert run(site, minutes_later=10, github=github) == 0
    assert issue["state"] == "closed" and "All is well again, about 14 hours after" in github.comments[-1]
    assert run(site, minutes_later=10, github=github) == 0
    assert len(github.issues) == 1 and len(github.comments) == 4


def test_an_issue_about_the_server_is_not_closed_by_a_look_at_the_pages(site, github):
    site.pages["/health"] = 500, "application/json", "{}"
    assert run(site, "server") == 1
    assert run(site, "pages") == 0  # nothing new: but it asked the server as well
    assert github.issues[0]["state"] == "open"


def test_nobody_else_can_open_or_close_it(site, github):
    """The repository is public, and so is the title."""
    github.issues.append({"title": watch.STOPPED, "number": 1, "state": "open", "user": {"login": "someone-else"}, "comments": 0})
    assert run(site) == 0
    assert github.issues[0]["state"] == "open"
    site.pages["/"] = site.page(status=500)
    assert run(site) == 1
    assert [issue["user"]["login"] for issue in github.issues] == ["someone-else", watch.ITSELF]


def test_every_deployment_that_fails_is_told_and_the_next_good_one_closes_it(site, github):
    good = site.pages["/about"]
    site.pages["/about"] = site.page(status=404)
    assert [run(site, "deployment"), run(site, "deployment")] == [1, 1]
    assert [issue["title"] for issue in github.issues] == [watch.DEPLOYED]
    assert github.comments[0].startswith("The next deployment did not pass either.")
    assert run(site, "pages") == 0  # another issue, and another matter
    assert github.issues[0]["state"] == "open"
    site.pages["/about"] = good
    assert run(site, "deployment") == 0
    assert github.issues[0]["state"] == "closed"


def test_while_github_is_away_the_run_itself_tells(site, github):
    github.away = True
    assert run(site) == 0
    site.pages["/"] = site.page(status=500)
    assert run(site) == 1
    assert github.issues == []


def test_a_machine_that_is_cut_off_says_nothing_of_the_site(site, github, monkeypatch, capsys):
    monkeypatch.setattr(smoke, "ELSEWHERE", (nobody(), nobody()))
    gone = nobody()
    assert watch.watch("pages", gone, tries=1) == 0
    assert watch.watch("deployment", gone, tries=1) == 1  # nobody looks at this one again
    assert github.issues == []
    assert "nothing can be said of the site" in capsys.readouterr().out


def test_on_ones_own_machine_it_only_looks(site, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    site.pages["/"] = site.page(status=500)
    assert run(site) == 1


# ---- What the workflows say of times is what they then ask for ---- #


@pytest.mark.parametrize("name", ["watch.yml", "backup.yml"])
def test_a_workflow_compares_the_schedule_with_one_it_has(name):
    """GitHub hands a run the line that started it, letter for letter. A line that is changed in one place only would be taken for the other."""
    text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    asked = re.findall(r"^    - cron: \"([^\"]+)\"$", text, re.M)
    compared = re.findall(r"github\.event\.schedule == '([^']+)'", text)
    assert len(asked) == 2 and len(compared) == 1 and compared[0] in asked


def test_the_owner_is_sent_to_a_part_of_the_document_that_is_there():
    headings = re.findall(r"^#+ (.+)$", (ROOT / "DEPLOYMENT.md").read_text(encoding="utf-8"), re.M)
    assert watch.WHAT_TO_DO.split("#")[1] in [heading.lower().replace(" ", "-") for heading in headings]
