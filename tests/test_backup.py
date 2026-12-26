"""The copies of the database: made, proven, kept for a while, and restored for practice. Nothing here asks Neon: a server on this
machine stands in for its API. With ``RAG_TEST_DATABASE_URL`` its branches are real databases, copied by Postgres itself."""

import itertools
import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_smoke import script

backup = script("backup")
Table = backup.Table
MADE_UP = secrets.token_hex(8)  # what stands in for every key and password here
LIVE = {"users": Table(3, ("2026-12-26 10:00:00+00",)), "chunks": Table(40, ("40",)), "usage_off": Table(0, ())}


class Neon:
    """As much of Neon as the script asks. ``data`` is what is in each branch, by its id."""

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                sent = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
                if outer.busy:
                    outer.busy -= 1
                    status, said = 423, {}
                else:
                    outer.calls.append(f"{self.command} {urlsplit(self.path).path.removeprefix('/projects/a-project')}")
                    status, said = outer.do(self.command, urlsplit(self.path), sent)
                body = json.dumps(said).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PATCH = do_DELETE = answer

            def log_message(self, *_):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.calls, self.busy, self.ends, self.data, self._count = [], 0, "finished", {}, itertools.count(1)
        self.branches = [{"id": "br-live", "name": "main", "default": True, "created_at": "2026-12-01T00:00:00Z"}]
        self.after_copying = lambda branch: None
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def add(self, name, parent="br-live"):
        n = next(self._count)
        at = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(days=n)
        self.branches.append({"id": f"br-{n}", "name": name, "parent_id": parent, "default": False, "created_at": at.isoformat()})
        self.data[f"br-{n}"] = self.copied(parent, f"br-{n}")
        return self.branches[-1]

    def names(self):
        return [one["name"] for one in self.branches]

    # What a branch is. The databases of the second half do this for real.
    def copied(self, parent, _branch):
        return dict(self.data.get(parent, {}))

    def gone(self, branch):
        self.data.pop(branch, None)

    def address(self, branch):
        return f"postgresql://an-owner:{MADE_UP}@{branch}.example/neondb"

    def do(self, method, url, sent):
        path = url.path.removeprefix("/projects/a-project")
        working = {"operations": [{"id": "op-1", "action": "something", "status": "running"}]}
        branch = path.split("/")[2] if path.count("/") > 1 else None
        if path.startswith("/operations/"):
            return 200, {"operation": {"id": "op-1", "action": "something", "status": self.ends}}
        if path == "/connection_uri":
            asked = parse_qs(url.query)
            assert asked["database_name"] == ["neondb"] and asked["role_name"] == ["an-owner"]
            return 200, {"uri": self.address(asked["branch_id"][0])}
        if path.endswith("/databases"):
            return 200, {"databases": [{"name": "neondb", "owner_name": "an-owner"}]}
        if method == "GET":  # two pages
            first = "cursor" not in parse_qs(url.query)
            return 200, {"branches": self.branches[:2] if first else self.branches[2:], "pagination": {"next": "more"} if first else {}}
        if method == "POST":
            assert [one["type"] for one in sent["endpoints"]] == ["read_write"]  # else nothing could connect to it
            made = self.add(sent["branch"]["name"], sent["branch"]["parent_id"])
            self.after_copying(made["id"])
            return 201, {"branch": dict(made), **working}
        [found] = [one for one in self.branches if one["id"] == branch]
        if method == "PATCH":
            found["name"] = sent["branch"]["name"]
            return 200, {"branch": found, **working}
        if any(one.get("parent_id") == branch for one in self.branches) or found["default"]:
            return 422, {}
        self.branches.remove(found)
        self.gone(branch)
        return 200, {"branch": found, **working}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def switched_on(monkeypatch, neon):
    monkeypatch.setattr(backup, "API", f"http://127.0.0.1:{neon.server.server_port}")
    monkeypatch.setattr(backup, "POLL_S", 0.0)
    monkeypatch.setenv("NEON_PROJECT_ID", "a-project")
    monkeypatch.setenv("NEON_API_KEY", MADE_UP)
    monkeypatch.delenv("NEON_DATABASE", raising=False)


@pytest.fixture
def neon(monkeypatch):
    stand_in = Neon()
    stand_in.data["br-live"] = dict(LIVE)
    switched_on(monkeypatch, stand_in)
    monkeypatch.setattr(backup, "read", lambda address: dict(stand_in.data[urlsplit(address).hostname.removesuffix(".example")]))
    yield stand_in
    stand_in.close()


@pytest.mark.parametrize("what", ["copy", "drill"])
@pytest.mark.parametrize("on_github", [False, True], ids=["by hand", "in a run on GitHub"])
def test_does_nothing_and_says_so_until_it_is_switched_on(neon, monkeypatch, capsys, what, on_github):
    """On GitHub the sentence is a notice on the page of the run. The tests run there too, so the test says which it is."""
    monkeypatch.setenv("NEON_API_KEY", "")
    monkeypatch.delenv("NEON_PROJECT_ID")
    if on_github:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    else:
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert backup.main([what]) == 0
    said = "Nothing was done: the copies of the database are not switched on (DEPLOYMENT.md, “Copies of the database”).\n"
    assert capsys.readouterr().out == ("::notice::" if on_github else "") + said
    assert neon.calls == []


def test_says_which_half_is_missing(neon, monkeypatch, capsys):
    monkeypatch.delenv("NEON_PROJECT_ID")
    assert backup.main(["copy"]) == 1
    assert "NEON_PROJECT_ID is not set" in capsys.readouterr().out
    assert neon.calls == []


def test_a_copy_gets_its_name_once_it_is_proven(neon, capsys):
    neon.busy = 2  # Neon is still at something else: asked again
    named = []
    neon.after_copying = lambda _: named.extend(neon.names())
    assert backup.main(["copy"]) == 0
    assert [name.split("-")[0] for name in named] == ["main", "trial"]
    assert [name.split("-2")[0] for name in neon.names()] == ["main", "backup"]
    assert "3 tables, all as they should be" in capsys.readouterr().out


def test_keeps_the_newest_five_and_what_others_hang_on(neon, capsys):
    old = [neon.add(f"backup-2026-12-{day:02}-0237") for day in range(1, 9)]
    neon.add("trial-2026-12-08-0437", old[7]["id"])  # by a run that was cut off
    neon.add("something-of-the-owner")
    neon.branches[0]["parent_id"] = old[0]["id"]  # the live one was restored from it
    assert backup.main(["copy"]) == 0
    kept = [name for name in neon.names() if name.startswith("backup-")]
    assert kept[0] == "backup-2026-12-01-0237" and kept[1:5] == [f"backup-2026-12-{day:02}-0237" for day in range(5, 9)] and len(kept) == 6
    assert "something-of-the-owner" in neon.names() and not any(name.startswith("trial-") for name in neon.names())
    assert "backup-2026-12-01-0237 stays" in capsys.readouterr().out


def test_a_copy_that_is_not_right_goes_and_takes_none_of_the_others_place(neon, capsys):
    for day in range(1, 8):
        neon.add(f"backup-2026-12-{day:02}-0237")
    before = neon.names()
    neon.after_copying = lambda branch: neon.data[branch].update(users=Table(2, LIVE["users"].newest))
    assert backup.main(["copy"]) == 1
    assert neon.names() == before
    said = capsys.readouterr().out
    assert "users has fewer rows in the copy" in said and "3" not in said  # everyone can read the log: not how many


def test_a_database_that_was_emptied_is_told_before_the_good_copies_are_gone(neon, capsys):
    for day in range(1, 6):
        neon.add(f"backup-2026-12-{day:02}-0237")
    neon.data["br-live"]["users"] = Table(0, (None,))
    assert backup.main(["copy"]) == 1
    assert len([name for name in neon.names() if name.startswith("backup-")]) == 6  # the new one, and none is gone
    assert "gone from the live database, in users." in capsys.readouterr().out
    assert backup.main(["copy"]) == 0  # told once: the last copy is as empty


@pytest.mark.parametrize("then, now, told", [(100, 49, True), (100, 50, False), (1, 0, True), (19, 1, False), (0, 0, False)])
def test_what_counts_as_gone(then, now, told):
    assert backup.lost({"chunks": Table(then, ()), "rate_limits": Table(500, ())}, {"chunks": Table(now, ())}) == (["chunks"] if told else [])


def test_neon_not_finishing_is_told(neon, capsys):
    neon.ends = "failed"
    assert backup.main(["copy"]) == 1
    assert "Neon did not finish something: failed." in capsys.readouterr().out


SAME = LIVE["users"]


@pytest.mark.parametrize("before, after, there, found", [
    (SAME, SAME, SAME, []),
    (SAME, SAME, Table(2, SAME.newest), ["users has fewer rows in the copy"]),
    (SAME, SAME, Table(4, SAME.newest), ["users has more rows in the copy"]),
    (SAME, SAME, Table(3, ("2026-12-25 10:00:00+00",)), ["users has another newest row in the copy"]),
    (SAME, SAME, None, ["users is missing in the copy"]),
    (None, None, SAME, ["users is only in the copy"]),
    (SAME, Table(5, ("later",)), Table(4, ("in between",)), []),
    (SAME, Table(5, ("later",)), Table(2, ()), ["users, which was written to meanwhile, has too few rows in the copy"]),
    (Table(5, ("then",)), Table(3, ("later",)), Table(6, ()), ["users, which was written to meanwhile, has too many rows in the copy"]),
    (None, SAME, None, []),  # made in that minute
])
def test_what_a_copy_is_held_against(before, after, there, found):
    assert backup.differences(*({} if one is None else {"users": one} for one in (before, after, there))) == found


def test_nothing_of_an_address_is_ever_said(neon, monkeypatch, capsys):
    monkeypatch.undo()
    switched_on(monkeypatch, neon)
    monkeypatch.setattr(neon, "address", lambda _: f"postgresql://an-owner:{MADE_UP}@127.0.0.1:1/neondb?application_name=ep-somewhere")
    assert backup.main(["copy"]) == 1
    monkeypatch.setattr(backup, "read", lambda address: 1 / 0 if address is None else [][address])  # an error nobody planned for
    assert backup.main(["copy"]) == 1
    said = "".join(capsys.readouterr())
    assert "The database could not be read (OperationalError)." in said and "in a way nobody planned for (TypeError)" in said
    assert not any(part in said for part in ("an-owner", MADE_UP, "127.0.0.1", "ep-somewhere", "a-project"))


# ---- With real databases ---- #


class OnPostgres(Neon):
    """A branch is a database that Postgres copies from another."""

    def __init__(self, url):
        super().__init__()
        self.url = url.replace("+psycopg2", "")

    def name(self, branch):
        live = urlsplit(self.url).path[1:]
        return live if branch == "br-live" else f"{live}_{branch.replace('-', '_')}"

    def address(self, branch):
        return self.url.rsplit("/", 1)[0] + f"/{self.name(branch)}"

    def run(self, statement, branch=None):
        import psycopg2

        connection = psycopg2.connect(self.address(branch) if branch else self.url.rsplit("/", 1)[0] + "/postgres")
        connection.autocommit = True
        try:
            connection.cursor().execute(statement)
        finally:
            connection.close()

    def copied(self, parent, branch):
        self.run(f'DROP DATABASE IF EXISTS "{self.name(branch)}"')
        self.run(f'CREATE DATABASE "{self.name(branch)}" TEMPLATE "{self.name(parent)}"')

    def gone(self, branch):
        self.run(f'DROP DATABASE "{self.name(branch)}"')


@pytest.fixture
def real(monkeypatch, database_url):
    if not os.environ.get("RAG_TEST_DATABASE_URL"):
        pytest.skip("RAG_TEST_DATABASE_URL names no Postgres")
    from src.db import User, init_db, reset_engine, session_scope

    monkeypatch.setenv("DATABASE_URL", database_url)
    reset_engine()
    init_db()
    with session_scope() as db:
        db.add_all([User(email=f"{n}@example.org") for n in range(3)])
    reset_engine()  # a database that somebody is connected to cannot be copied
    stand_in = OnPostgres(database_url)
    switched_on(monkeypatch, stand_in)
    yield stand_in
    reset_engine()
    for one in stand_in.branches[1:]:
        stand_in.gone(one["id"])
    stand_in.close()


def test_a_real_copy_is_read_and_can_be_restored(real, capsys):
    real.run("CREATE SCHEMA preview; CREATE TABLE preview.users (id text); CREATE TABLE \"a \"\"table\"\"\" (at date)", "br-live")
    assert backup.main(["copy"]) == 0
    copied = backup.read(real.address("br-1"))
    assert copied["users"].rows == 3 and any(copied["users"].newest)
    assert {"preview.users", 'a "table"', "pipelines", "chunks"} <= set(copied)
    assert backup.main(["drill"]) == 0
    assert [name.split("-")[0] for name in real.names()] == ["main", "backup"]
    said = capsys.readouterr().out
    assert f"{len(copied)} tables, all as they should be" in said and "could read each" in said


def test_a_row_that_is_lost_in_a_real_copy_is_found(real, capsys):
    real.after_copying = lambda branch: real.run("DELETE FROM users WHERE email = '0@example.org'", branch)
    assert backup.main(["copy"]) == 1
    assert "users has fewer rows in the copy" in capsys.readouterr().out


def test_a_copy_from_before_a_new_table_can_be_restored_and_one_without_a_column_cannot(real, capsys):
    real.run("DROP TABLE spent", "br-live")
    assert backup.main(["copy"]) == 0
    assert backup.main(["drill"]) == 0  # a start makes what is missing
    real.run("ALTER TABLE conversations DROP COLUMN rev", "br-live")
    assert backup.main(["copy"]) == 0
    capsys.readouterr()
    assert backup.main(["drill"]) == 1
    assert "conversations lacks rev" in capsys.readouterr().out
    assert not any(name.startswith("trial-") for name in real.names())
