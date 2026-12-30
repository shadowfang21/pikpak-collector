"""Build or refresh the local code database from R18.dev's official weekly dump.

Run in the folder that holds .env. https://r18.dev/dumps/latest redirects to the
newest dump (CC0, published every Tuesday, about 270 MB). If the database
(PIKPAK_DB in .env) already holds that dump, nothing is downloaded. Otherwise
the tables summarize.py needs are converted to SQLite. The existing database is
replaced only after the new one is complete, so a failure leaves it usable.

Exit codes: 0 up to date or updated, 1 failed (existing database unchanged).
"""

import gzip
import os
import re
import sqlite3
import subprocess
import sys
import zlib
from pathlib import Path

import requests
from dotenv import load_dotenv

from summarize import NEEDED

LATEST = "https://r18.dev/dumps/latest"
HERE = Path.cwd()
ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


class UpdateError(Exception):
    """The new database could not be built."""


def newest():
    """Return (url, date) of the newest dump.

    The site's firewall refuses Python's requests library but serves curl, which
    is part of Windows 10+, macOS and most Linux systems.
    """
    p = subprocess.run(["curl", "-sS", "--max-time", "45", "-o", os.devnull,
                        "-w", "%{http_code} %{redirect_url}", LATEST], capture_output=True, text=True)
    if p.returncode:
        raise UpdateError(p.stderr.strip() or f"curl failed ({p.returncode})")
    status, _, url = p.stdout.partition(" ")
    m = re.search(r"dump_(\d{4}-\d{2}-\d{2})\.sql\.gz$", url)
    if not m or not url.startswith("https://"):
        raise UpdateError(f"{LATEST} did not point at a dump (HTTP {status}); has the site changed?")
    return url, m[1]


def current(path):
    """Return the dump date of an existing database, or None."""
    if not path.is_file():
        return None
    db = sqlite3.connect(path)
    try:
        return db.execute("SELECT dump_date FROM import_info").fetchone()[0]
    except (sqlite3.DatabaseError, TypeError):
        return None  # built by another tool, or unreadable: replace it
    finally:
        db.close()


def download(url, target):
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        size, done, shown = int(r.headers.get("Content-Length") or 0), 0, 0
        with open(target, "wb") as f:
            for chunk in r.iter_content(2**20):
                f.write(chunk)
                done += len(chunk)
                if done - shown >= 50 * 2**20:
                    shown = done
                    print(f"  {done >> 20} / {size >> 20} MB", flush=True)
    if size and done != size:
        raise UpdateError(f"download incomplete: {done} of {size} bytes")


def field(text):
    """Decode one value of PostgreSQL's COPY text format."""
    if text == r"\N":
        return None
    if "\\" not in text:
        return text
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[1]), text)


def convert(dump, target, date):
    """Copy the needed tables from the dump into a new SQLite file."""
    db = sqlite3.connect(target)
    counts = {}
    try:
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("PRAGMA synchronous = OFF")
        with gzip.open(dump, "rt", encoding="utf-8", newline="\n") as lines:
            for line in lines:
                m = re.match(r"COPY public\.(\w+) \((.+)\) FROM stdin;", line)
                if not m or m[1] not in NEEDED:
                    continue
                table, columns = m[1], [c.strip(' "') for c in m[2].split(",")]
                missing = NEEDED[table] - set(columns)
                if missing:
                    raise UpdateError(f"{table} no longer has: {', '.join(sorted(missing))}")
                keep = [i for i, c in enumerate(columns) if c in NEEDED[table]]
                kinds = ", ".join(f"{c} {'INTEGER' if re.search(r'^id$|(maker|label|series|actress)_id|_mins', c) else 'TEXT'}"
                                  for c in (columns[i] for i in keep))
                db.execute(f"CREATE TABLE {table} ({kinds})")

                def rows():
                    for row in lines:
                        row = row.rstrip("\n")
                        if row == r"\.":
                            return
                        values = row.split("\t")
                        if len(values) != len(columns):
                            raise UpdateError(f"unexpected row in {table}")
                        yield [field(values[i]) for i in keep]
                    raise UpdateError(f"dump ends inside {table}")

                counts[table] = db.executemany(
                    f"INSERT INTO {table} VALUES ({','.join('?' * len(keep))})", rows()).rowcount
                print(f"  {table}: {counts[table]:,}", flush=True)
        empty = [t for t in NEEDED if not counts.get(t)]
        if empty:
            raise UpdateError(f"dump has no data for: {', '.join(empty)}")
        db.execute("CREATE INDEX cast_by_video ON derived_video_actress (content_id)")
        db.execute("CREATE TABLE import_info (dump_date TEXT)")
        db.execute("INSERT INTO import_info VALUES (?)", (date,))
        db.commit()
    finally:
        db.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv(HERE / ".env")
    path = HERE / (os.getenv("PIKPAK_DB", "").strip() or "r18.sqlite")
    dump, draft = path.with_name(path.name + ".dump.part"), path.with_name(path.name + ".part")
    try:
        url, date = newest()
        have = current(path)
        if have and have >= date:
            print(f"up to date: {path.name} holds the dump of {have}")
            return
        print(f"updating {path.name}: {have or 'none'} -> {date}", flush=True)
        draft.unlink(missing_ok=True)
        download(url, dump)
        convert(dump, draft, date)
        draft.replace(path)
        print(f"-> {path} ({path.stat().st_size >> 20} MB)")
    except (UpdateError, requests.RequestException, sqlite3.Error, OSError, EOFError, zlib.error, UnicodeError) as e:
        sys.exit(f"UPDATE FAILED: {e}\n（原有的資料庫未變動）")
    finally:
        dump.unlink(missing_ok=True)
        draft.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
