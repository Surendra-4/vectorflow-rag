"""Keep copies of the live database inside Neon, prove that each can be read, and practise a restore.

    python scripts/backup.py copy      a copy of today, held against the live database; the newest five are kept
    python scripts/backup.py drill     a fresh database out of the newest copy, looked through and taken away again

A copy is a branch in Neon: the database as it was at that moment, beside it, in the same project. It takes no room but for what
changes afterwards. Nothing leaves Neon: the repository is public, and so would be a file with everyone's texts and addresses that
a run on GitHub kept. For the same reason this says which table is wrong, and never how much is in one.

`.github/workflows/backup.yml` runs it. It needs NEON_API_KEY and NEON_PROJECT_ID, and without both it does nothing and says so.
DEPLOYMENT.md, "Copies of the database", has the steps to switch it on and those of a real restore. `copy` takes psycopg2, `drill`
what the server takes. The calls: https://neon.com/docs/reference/api-reference.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for `drill`, which asks the server's own code

API = "https://console.neon.tech/api/v2"
#: What a branch is called. Only a copy that was proven gets the first name; until then, and in a drill, it has the other.
COPY, TRIAL = "backup-", "trial-"
#: The free plan has ten branches: the live one, these and one on trial. A real restore leaves two more that cannot go: what was
#: there before it, and the copy that the live one then hangs on. And one to spare.
KEEP = 5
#: What people have here. If much less of it is there than in the last copy, somebody has to look before the good copies are gone.
LASTING = ("users", "conversations", "chunks")
#: What a branch is read through. Without one nothing could connect to it, and a larger one takes more of the plan's hours.
SMALLEST = {"type": "read_write", "autoscaling_limit_min_cu": 0.25, "autoscaling_limit_max_cu": 0.25}
#: Neon's own word for how a piece of its work ended (https://neon.com/docs/manage/operations).
WELL, BADLY = {"finished", "skipped"}, {"failed", "error", "cancelled"}
WAIT_S, POLL_S = 300.0, 5.0


class Trouble(Exception):
    """What went wrong, in words that may stand in a log that everyone can read."""


class Neon:
    def __init__(self, project: str, key: str) -> None:
        self._at, self._key = f"{API}/projects/{quote(project, safe='')}", key

    def call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        request = urllib.request.Request(self._at + path, None if body is None else json.dumps(body).encode(), {
            "Authorization": f"Bearer {self._key}", "Accept": "application/json", "Content-Type": "application/json",
        }, method=method)
        what = f"{method} {path.split('?')[0]}"
        until = time.monotonic() + WAIT_S
        while True:
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read() or b"{}")
            except urllib.error.HTTPError as refused:
                # It is busy with something else, or away, and nothing was done. Only these two may be asked again, whatever it was.
                if refused.code not in (423, 503) or time.monotonic() > until:
                    raise Trouble(f"Neon answered {refused.code} to {what}.") from None
            except (OSError, ValueError) as error:
                raise Trouble(f"Neon did not answer {what} ({type(error).__name__}).") from None
            time.sleep(POLL_S)

    def finish(self, said: Dict[str, Any]) -> None:
        """Wait for the work that an answer names."""
        until = time.monotonic() + WAIT_S
        for one in said.get("operations", ()):
            while one["status"] not in WELL:
                if one["status"] in BADLY or time.monotonic() > until:
                    raise Trouble(f"Neon did not finish {one['action']}: {one['status']}.")
                time.sleep(POLL_S)
                one = self.call("GET", f"/operations/{one['id']}")["operation"]

    def branches(self) -> List[Dict[str, Any]]:
        """All of them, the newest first."""
        found: List[Dict[str, Any]] = []
        page, cursor = "/branches?limit=100", ""
        while True:
            said = self.call("GET", page + (f"&cursor={quote(cursor, safe='')}" if cursor else ""))
            found += said["branches"]
            following = (said.get("pagination") or {}).get("next")
            if not said["branches"] or not following or following == cursor:
                return sorted(found, key=lambda one: one["created_at"], reverse=True)
            cursor = following

    @contextmanager
    def on_trial(self, parent: str) -> Iterator[Dict[str, Any]]:
        """A new branch of ``parent``, which goes again unless it was given another name."""
        said = self.call("POST", "/branches", {"branch": {"name": TRIAL + _now(), "parent_id": parent}, "endpoints": [SMALLEST]})
        branch = said["branch"]
        try:
            self.finish(said)
            yield branch
        finally:
            if branch["name"].startswith(TRIAL):
                try:
                    self.delete(branch)
                except Trouble as trouble:  # what went wrong before it is the news, and the next run takes it away
                    print(trouble)

    def rename(self, branch: Dict[str, Any], name: str) -> None:
        self.finish(self.call("PATCH", f"/branches/{branch['id']}", {"branch": {"name": name}}))
        branch["name"] = name

    def delete(self, branch: Dict[str, Any]) -> None:
        self.finish(self.call("DELETE", f"/branches/{branch['id']}"))

    def address(self, branch: str) -> str:
        """How to connect to a branch. It holds the password: never to be printed."""
        databases = self.call("GET", f"/branches/{branch}/databases")["databases"]
        named = os.environ.get("NEON_DATABASE")
        fitting = [one for one in databases if named in (None, "", one["name"])]
        if len(fitting) != 1:
            raise Trouble(f"There are {len(databases)} databases in the project. Say which with the variable NEON_DATABASE.")
        asked = urlencode({"branch_id": branch, "database_name": fitting[0]["name"], "role_name": fitting[0]["owner_name"]})
        return self.call("GET", f"/connection_uri?{asked}")["uri"]


class Table(NamedTuple):
    rows: int
    newest: Tuple[Optional[str], ...]  # the highest of each column that holds a time, a day or a whole number


def read(address: str) -> Dict[str, Table]:
    """Every table there is, as it was at one moment."""
    import psycopg2
    from psycopg2 import sql

    try:
        with closing(psycopg2.connect(address, connect_timeout=30)) as connection:
            connection.set_session(isolation_level="REPEATABLE READ", readonly=True)
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT t.schemaname, t.tablename, array_remove(array_agg(c.column_name::text ORDER BY c.ordinal_position), NULL)
                    FROM pg_tables t LEFT JOIN information_schema.columns c
                      ON c.table_schema = t.schemaname AND c.table_name = t.tablename AND c.data_type IN
                         ('timestamp with time zone', 'timestamp without time zone', 'date', 'bigint', 'integer')
                    WHERE t.schemaname NOT IN ('pg_catalog', 'information_schema') GROUP BY 1, 2 ORDER BY 1, 2""")
                found = {}
                for schema, table, columns in cursor.fetchall():
                    highest = [sql.SQL("max({})::text").format(sql.Identifier(column)) for column in columns]
                    cursor.execute(sql.SQL("SELECT {} FROM {}.{}").format(
                        sql.SQL(", ").join([sql.SQL("count(*)"), *highest]), sql.Identifier(schema), sql.Identifier(table)))
                    rows, *newest = cursor.fetchone()
                    found[table if schema == "public" else f"{schema}.{table}"] = Table(rows, tuple(newest))
                return found
    except psycopg2.Error as error:  # its text names the server and the account
        raise Trouble(f"The database could not be read ({type(error).__name__}).") from None


def differences(before: Dict[str, Table], after: Dict[str, Table], copy: Dict[str, Table]) -> List[str]:
    """What a copy that was made between two looks at the live database has and should not have. A table that was the same both
    times is the same in the copy. One that somebody wrote to in between has as many rows as it had then, or something between."""
    wrong = []
    for name in sorted({*before, *after, *copy}):
        then, now, there = before.get(name), after.get(name), copy.get(name)
        if then is None or now is None:  # made or dropped in this very minute
            continue
        if there is None:
            wrong.append(f"{name} is missing in the copy")
        elif then == now:
            if there.rows != then.rows:
                wrong.append(f"{name} has {'fewer' if there.rows < then.rows else 'more'} rows in the copy")
            elif there.newest != then.newest:
                wrong.append(f"{name} has another newest row in the copy")
        elif not min(then.rows, now.rows) <= there.rows <= max(then.rows, now.rows):
            wrong.append(f"{name}, which was written to meanwhile, has too {'few' if there.rows < then.rows else 'many'} rows in the copy")
    wrong += [f"{name} is only in the copy" for name in sorted(set(copy) - set(before) - set(after))]
    return wrong


def lost(last: Dict[str, Table], there: Dict[str, Table]) -> List[str]:
    """What is gone since the last copy: all of it, or more than half of what was not a handful."""
    now = {name: there[name].rows if name in there else 0 for name in LASTING}
    return [name for name in LASTING if name in last and last[name].rows and (not now[name] or (last[name].rows >= 20 and now[name] * 2 < last[name].rows))]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M")


def _without_leftovers(neon: Neon) -> List[Dict[str, Any]]:
    """The branches there are, once those that a run left which was cut off are gone."""
    branches = neon.branches()
    for one in branches:
        if one["name"].startswith(TRIAL):
            neon.delete(one)
    return [one for one in branches if not one["name"].startswith(TRIAL)]


def copy(neon: Neon) -> None:
    branches = _without_leftovers(neon)
    live = next(one["id"] for one in branches if one.get("default"))
    last = next((read(neon.address(one["id"])) for one in branches if one["name"].startswith(COPY)), {})
    before = read(neon.address(live))
    if not before:
        raise Trouble("There is no table in the live database.")
    with neon.on_trial(live) as made:
        after, there = read(neon.address(live)), read(neon.address(made["id"]))
        wrong = differences(before, after, there)
        if wrong:
            raise Trouble("The copy is not what it should be: " + "; ".join(wrong) + ".")
        neon.rename(made, COPY + _now())
    print(f"Made {made['name']}. It was read and held against the live database: {len(there)} tables, all as they should be.")
    gone = lost(last, there)
    if gone:
        raise Trouble(f"But most of what the last copy has is gone from the live database, in {', '.join(gone)}. If nobody meant that, restore "
                      f"the copy before this one. No copy was deleted tonight; from tomorrow on the oldest goes every night again.")
    _forget_old(neon)


def _forget_old(neon: Neon) -> None:
    branches = neon.branches()
    parents = {one.get("parent_id") for one in branches}
    ours = [one for one in branches if one["name"].startswith(COPY) and not one.get("default")]
    for one in ours[KEEP:]:
        if one["id"] in parents:  # Neon would refuse
            print(f"{one['name']} stays: another branch hangs on it, as the live one does after a restore from it.")
            continue
        neon.delete(one)
        print(f"Deleted {one['name']}.")
    print(f"Copies kept: {min(len(ours), KEEP)}, the oldest {ours[:KEEP][-1]['name']}.")


def drill(neon: Neon) -> None:
    newest = next((one for one in _without_leftovers(neon) if one["name"].startswith(COPY)), None)
    if newest is None:
        raise Trouble("There is no copy to restore from. Run `copy` first.")
    kept = read(neon.address(newest["id"]))
    with neon.on_trial(newest["id"]) as fresh:
        address = neon.address(fresh["id"])
        wrong = differences(kept, kept, read(address)) or _not_for_the_server(address)
        if wrong:
            raise Trouble(f"{newest['name']} was restored, and is not what it should be: " + "; ".join(wrong) + ".")
    print(f"Restored {newest['name']} as a fresh database: {len(kept)} tables, all as they are in the copy. The server's own start "
          "found every table and column it needs, and could read each. The fresh database is deleted again.")


def _not_for_the_server(address: str) -> List[str]:
    """What the server would miss in this database once it has started on it: `init_db` is what a start does."""
    os.environ["DATABASE_URL"] = address
    from sqlalchemy import func, inspect, select
    from sqlalchemy.exc import SQLAlchemyError

    from src.db import Base, get_engine, init_db, reset_engine

    reset_engine()
    try:
        init_db()
        look, wrong = inspect(get_engine()), []
        with get_engine().connect() as connection:
            for table in Base.metadata.sorted_tables:
                missing = {column.name for column in table.columns} - {column["name"] for column in look.get_columns(table.name)}
                if missing:
                    wrong.append(f"{table.name} lacks {', '.join(sorted(missing))}")
                else:
                    connection.execute(select(func.count()).select_from(table)).scalar_one()
        return wrong
    except SQLAlchemyError as error:  # its text can name the server and the account
        raise Trouble(f"The server's own code could not use the restored database ({type(error).__name__}).") from None
    finally:
        reset_engine()
        del os.environ["DATABASE_URL"]


def main(args: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("what", choices=["copy", "drill"])
    asked = parser.parse_args(args)
    on_github = bool(os.environ.get("GITHUB_ACTIONS"))
    given = {name: os.environ.get(name, "").strip() for name in ("NEON_API_KEY", "NEON_PROJECT_ID")}
    missing = [name for name, value in given.items() if not value]
    if len(missing) == 2:
        print(f"{'::notice::' if on_github else ''}Nothing was done: the copies of the database are not switched on "
              "(DEPLOYMENT.md, “Copies of the database”).")
        return 0
    try:
        if missing:
            raise Trouble(f"{missing[0]} is not set, and the other of the two is. Nothing was done.")
        {"copy": copy, "drill": drill}[asked.what](Neon(given["NEON_PROJECT_ID"], given["NEON_API_KEY"]))
    except Trouble as trouble:
        print(f"{'::error::' if on_github else ''}{trouble}")
        return 1
    except Exception as error:  # not its text, nor where it came from: either can hold an address
        print(f"{'::error::' if on_github else ''}It went wrong in a way nobody planned for ({type(error).__name__}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
