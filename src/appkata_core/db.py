"""The local SQLite cache (R1.8, R9.1). Versioned schema, migrated on open."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
from datetime import datetime, timezone

from .platform import data_dir

SCHEMA_VERSION = 8
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sources(
    url TEXT PRIMARY KEY, input_url TEXT, releases_page INTEGER DEFAULT 0, forge TEXT,
    settings TEXT DEFAULT '{}', added_at TEXT);
CREATE TABLE IF NOT EXISTS apps(
    url TEXT PRIMARY KEY, name TEXT, description TEXT, summary TEXT, readme TEXT, raw_base TEXT,
    icon TEXT, hero TEXT, forge TEXT, host TEXT, repo TEXT, releases TEXT DEFAULT '[]',
    archived INTEGER DEFAULT 0, fetched_at TEXT, error TEXT, error_code TEXT, error_extra TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS trusts(
    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE, name TEXT, path TEXT, own INTEGER DEFAULT 0,
    enabled INTEGER DEFAULT 1, verified_commit TEXT, verified_at TEXT, synced_at TEXT,
    problem TEXT DEFAULT '', problem_detail TEXT DEFAULT '', warnings TEXT DEFAULT '[]', added_at TEXT,
    score INTEGER DEFAULT 3);
CREATE TABLE IF NOT EXISTS authorities(
    id INTEGER PRIMARY KEY, trust_id INTEGER REFERENCES trusts(id) ON DELETE CASCADE, kind TEXT,
    fingerprint TEXT, key TEXT, name TEXT, email TEXT, enabled INTEGER DEFAULT 1, pending INTEGER DEFAULT 0,
    first_commit TEXT, first_at TEXT, last_commit TEXT, last_at TEXT, pending_commits INTEGER DEFAULT 0,
    UNIQUE(trust_id, fingerprint));
CREATE TABLE IF NOT EXISTS reviews(
    trust_id INTEGER REFERENCES trusts(id) ON DELETE CASCADE, url TEXT, app TEXT, source TEXT,
    tags TEXT DEFAULT '[]', trust INTEGER, rating INTEGER, section TEXT DEFAULT '', settings TEXT DEFAULT '{}',
    PRIMARY KEY(trust_id, url));
CREATE TABLE IF NOT EXISTS installs(
    url TEXT PRIMARY KEY, name TEXT, version TEXT, date TEXT, asset TEXT, kind TEXT,
    record TEXT DEFAULT '{}', installed_at TEXT);
CREATE TABLE IF NOT EXISTS app_settings(url TEXT PRIMARY KEY, pinned TEXT, min_age INTEGER, install TEXT);
CREATE TABLE IF NOT EXISTS foreign_installs(url TEXT PRIMARY KEY, location TEXT, version TEXT, checked_at TEXT,
    adopt TEXT DEFAULT '');
-- package channels (R16): Trusts' channel lines, the project's AppStream ID, link checks
CREATE TABLE IF NOT EXISTS app_meta(url TEXT PRIMARY KEY, appstream_id TEXT DEFAULT '', manifest TEXT DEFAULT '', metainfo TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS channel_checks(
    url TEXT, kind TEXT, value TEXT, state TEXT DEFAULT 'unchecked', detail TEXT DEFAULT '', verified INTEGER,
    etag TEXT DEFAULT '', commit_seen TEXT DEFAULT '', version_seen TEXT DEFAULT '', tag TEXT DEFAULT '',
    built_from TEXT DEFAULT '', checked_at TEXT, PRIMARY KEY(url, kind, value));
-- what an app's forge said of a name in a build's sources (R16.1.5): `kept` for good, else for the
-- one build it was asked about; `build` is that build while it isn't judged yet, and NULL after
CREATE TABLE IF NOT EXISTS forge_answers(
    url TEXT, asked TEXT, answer TEXT, build TEXT, kept INTEGER DEFAULT 0, asked_at TEXT, PRIMARY KEY(url, asked));
"""


# The Audit (R13): append-only. Triggers refuse every UPDATE and DELETE.
AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit(
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, kind TEXT NOT NULL,
    action TEXT NOT NULL, subject TEXT NOT NULL, url TEXT DEFAULT '', detail TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS audit_kind ON audit(kind, id);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit is append-only'); END;
"""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _narrow(path: str, most: int) -> None:
    """Takes from a file or folder every permission beyond `most`. Never adds one."""
    try:
        has = stat.S_IMODE(os.stat(path).st_mode)
        if has & ~most:
            os.chmod(path, has & most)
    except OSError:          # not ours to change (a folder another account made): left as it is
        pass


def private_dir(path: str) -> None:
    """Makes a folder for the user's own account alone (0700), and narrows it when it is there
    already and wider. AppKata's data folder holds the database, with the API tokens in plain text
    (R11.1.6), and its log folder the user's Sources, paths and commands: made as the umask allows
    they were 0755, open to every other account the home folder lets in (CR1 #434). Windows keeps
    both under %LOCALAPPDATA%, which is the user's own."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.name != "nt":
        _narrow(path, 0o700)


def private_file(path: str) -> None:
    """Makes a file for the user's own account alone (0600) when it isn't there, and narrows one
    that is."""
    if os.name == "nt":
        return
    try:
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    except OSError:          # can't be made or written: whoever opens it next says so
        return
    _narrow(path, 0o600)


class DB:
    def __init__(self, path: str):
        folder = os.path.dirname(os.path.abspath(path))
        if folder == data_dir():
            private_dir(folder)
        else:                    # a database kept elsewhere (a test's, a script's): its folder isn't AppKata's to narrow
            os.makedirs(folder, exist_ok=True)
        # the file is made before SQLite opens it: SQLite gives its -wal and -shm the database's own mode
        for file in (path, path + "-wal", path + "-shm"):
            if file == path or os.path.exists(file):
                private_file(file)
        self.path = path
        self.lock = threading.RLock()
        self.c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA foreign_keys = ON")
        self.c.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _migrate(self) -> None:
        with self.lock:
            self.c.executescript(SCHEMA)
            row = self.c.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
            v = int(row[0]) if row else 0
            if v < 2:
                self.c.executescript(AUDIT_SCHEMA)
            if v < 3:      # the install choice for each app (R4.9)
                cols = [r[1] for r in self.c.execute("PRAGMA table_info(app_settings)")]
                if "install" not in cols:
                    self.c.execute("ALTER TABLE app_settings ADD COLUMN install TEXT")
            if v < 4:      # reviewers' recommended install options (R10.3.1)
                cols = [r[1] for r in self.c.execute("PRAGMA table_info(reviews)")]
                if "settings" not in cols:
                    self.c.execute("ALTER TABLE reviews ADD COLUMN settings TEXT DEFAULT '{}'")
            if v < 5:      # each Trust's Score, 1–5 stars (R10.6.2)
                cols = [r[1] for r in self.c.execute("PRAGMA table_info(trusts)")]
                if "score" not in cols:
                    self.c.execute("ALTER TABLE trusts ADD COLUMN score INTEGER DEFAULT 3")
            if v < 6:      # a foreign install a package channel matches exactly can be adopted (R16.4.2)
                cols = [r[1] for r in self.c.execute("PRAGMA table_info(foreign_installs)")]
                if "adopt" not in cols:
                    self.c.execute("ALTER TABLE foreign_installs ADD COLUMN adopt TEXT DEFAULT ''")
            if v < 7:      # Trusts' channel lines are read from their reviews' settings now (R16.1.3)
                self.c.execute("DROP TABLE IF EXISTS trust_channels")
            if v < 8:      # what a project's own manifest declares (R2.7)
                cols = [r[1] for r in self.c.execute("PRAGMA table_info(app_meta)")]
                if "manifest" not in cols:
                    self.c.execute("ALTER TABLE app_meta ADD COLUMN manifest TEXT DEFAULT ''")
                if "metainfo" not in cols:
                    self.c.execute("ALTER TABLE app_meta ADD COLUMN metainfo TEXT DEFAULT ''")
            if v < SCHEMA_VERSION:
                self.c.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (str(SCHEMA_VERSION),))

    def x(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.lock:
            return self.c.execute(sql, args)

    def all(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.c.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        with self.lock:
            r = self.c.execute(sql, args).fetchone()
            return dict(r) if r else None

    def tx(self):
        return _Tx(self)

    def change_record(self, url: str, change) -> dict | None:
        """Rewrite an install's record as one transaction: read it, hand it to `change`, and write
        back what that returns, or nothing when it returns None. The record written, or None (no
        install, a record that isn't one, nothing to change).

        A record is JSON rewritten whole, and more than one process rewrites AppKata's own: the
        running AppKata, and a start that keeps something for it. This database's lock is one
        process's, and a read and a write that each commit by themselves let another process
        write between them, which the write then undid (PR #970's review, P1-3). The transaction
        takes the database's write lock before it reads, so the other process waits its turn. Not
        to be called inside another transaction."""
        with self.tx():
            row = self.c.execute("SELECT record FROM installs WHERE url=?", (url,)).fetchone()
            try:
                rec = json.loads(row[0] or "{}") if row else None
            except ValueError:
                rec = None
            new = change(rec) if isinstance(rec, dict) else None
            if new is not None:
                self.c.execute("UPDATE installs SET record=? WHERE url=?", (json.dumps(new), url))
            return new

    # settings (JSON values)
    def get(self, key: str, default=None):
        r = self.one("SELECT value FROM settings WHERE key=?", (key,))
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except ValueError:
            return default

    def put(self, key: str, value) -> None:
        self.x("INSERT OR REPLACE INTO settings VALUES(?, ?)", (key, json.dumps(value)))


class _Tx:
    """One transaction, under the database's lock: the lock is given back on every road out, the
    ones where a step raises too. It was kept when BEGIN IMMEDIATE raised (another process's write,
    held past SQLite's wait): `__exit__` runs only for a `with` that was entered, so every other
    thread's next call waited for good (PR #970's review, P2-2). And a COMMIT that raises leaves
    its transaction open on the connection, which is every later call's: it is rolled back."""

    def __init__(self, db: DB):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        try:
            self.db.c.execute("BEGIN IMMEDIATE")
        except BaseException:
            self.db.lock.release()
            raise
        return self.db

    def __exit__(self, et, ev, tb):
        try:
            try:
                self.db.c.execute("COMMIT" if et is None else "ROLLBACK")
            except BaseException:
                if et is None and self.db.c.in_transaction:
                    self.db.c.execute("ROLLBACK")
                raise
        finally:
            self.db.lock.release()
        return False
