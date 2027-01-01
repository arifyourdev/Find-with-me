"""Checks the companies of a finished search in the background: their websites, and their followers.

What is found is kept in data/checks.db, by website and by profile, so it also shows in all other searches. After 30 days it
is deleted; YouTube asks for that.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import socket
import sqlite3
import sys
import threading
import time
import traceback
from collections import deque
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import company_finder as cf
import followers
import website
from contacts import NETWORKS, best_email

LIMIT = 200          # companies in one go; Instagram allows about 200 look-ups per hour
THREADS = 32         # websites opened at once
SECOND_TRY = 15      # seconds until a website that did not work is tried once more
COMES_BACK = 20      # seconds to wait for an internet connection that was interrupted
PATIENCE = 400       # seconds for all websites together
KEEP_DAYS = 30
RETRY_DAYS = 1       # for websites that gave no usable answer
TEMPORARY = ("silent", "broken", "refused")


# ------------------------------------------------------------------------------- the store

def connect(data_dir: Path) -> sqlite3.Connection:
    con = sqlite3.connect(data_dir / "checks.db", timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS facts (name TEXT PRIMARY KEY, checked REAL NOT NULL, facts TEXT NOT NULL) WITHOUT ROWID")
    return con


def save(data_dir: Path, facts: dict[str, dict]) -> None:
    """Store facts by the domain of a website, or by the address of a profile."""
    if facts:
        with contextlib.closing(connect(data_dir)) as con, con:
            con.executemany("INSERT OR REPLACE INTO facts VALUES (?, ?, ?)",
                            [(name, time.time(), json.dumps(fact, ensure_ascii=False)) for name, fact in facts.items()])
            changes, = con.execute("PRAGMA user_version").fetchone()  # a number that is free for our own use
            con.execute(f"PRAGMA user_version = {changes + 1}")


@lru_cache(maxsize=1)
def read_store(data_dir: Path, _stamp) -> dict[str, dict]:
    facts, now = {}, time.time()
    with contextlib.closing(connect(data_dir)) as con, con:
        con.execute("DELETE FROM facts WHERE checked < ?", [now - KEEP_DAYS * 86400])
        for name, checked, text in con.execute("SELECT name, checked, facts FROM facts"):
            fact = json.loads(text)
            if now - checked < 86400 * (RETRY_DAYS if fact.get("state") in TEMPORARY else KEEP_DAYS):
                facts[name] = fact
    return facts


def stamp(data_dir: Path) -> tuple | None:
    """Changes with every change of the store, and every hour because facts get too old."""
    if not (data_dir / "checks.db").exists():
        return None
    with contextlib.closing(connect(data_dir)) as con:
        return *con.execute("PRAGMA user_version").fetchone(), int(time.time() // 3600)


def known(data_dir: Path) -> dict[str, dict]:
    """Everything that is known and not too old. Do not modify it."""
    now = stamp(data_dir)
    return read_store(data_dir, now) if now else {}


# ------------------------------------------------------------- what is known about companies

def with_facts(company: dict, facts: dict[str, dict]) -> dict:
    """The company with everything that is known about its website and its followers."""
    site = facts.get(company["domain"]) if company["domain"] else None
    links = {**company.get("links", {}), **(site.get("links", {}) if site else {})}
    numbers = {network: facts[address]["followers"] for network, address in links.items()
               if address in facts and facts[address]["followers"] is not None}
    if not site and not numbers:
        return company
    company = {**company, "links": {network: links[network] for network in NETWORKS if network in links}, "followers": numbers}
    if site:
        emails = [email for email in (site.get("email"), company.get("email")) if email]
        company.update(site=site, email=best_email(emails, company["domain"]))
    return company


@lru_cache(maxsize=2)
def companies_now(data_dir: Path, job_id: str, _stamp) -> list[dict]:
    facts = known(data_dir)
    return [with_facts(company, facts) for company in cf.job_result(data_dir, job_id)["companies"]]


def companies(data_dir: Path, job_id: str) -> list[dict]:
    """The companies of a finished search, in the order of the result, with what is known now. Do not modify them."""
    return companies_now(data_dir, job_id, stamp(data_dir))


def is_open(company: dict, facts: dict[str, dict], keys) -> bool:
    """Whether a check could still find out something about this company."""
    return bool(company["domain"] and "site" not in company) or any(
        network in keys and address not in facts and followers.can_look_up(network, address)
        for network, address in company.get("links", {}).items())


def to_check(data_dir: Path, rows: list[dict]) -> list[dict]:
    facts, keys = known(data_dir), followers.keys(data_dir)
    return [company for company in rows if is_open(company, facts, keys)]


# ------------------------------------------------------------------------------- the check

def clean(url: str) -> str | None:
    """The address in a safe form; None for social media, directories and everything that is no web address."""
    found = cf.company_site([url])
    return urlsplit(found[0])._replace(query=urlsplit(url.strip()).query).geturl() if found else None


def online(wait: float = 0) -> bool:
    """Whether the internet connection works, or comes back within this many seconds."""
    until = time.monotonic() + wait
    while True:
        with contextlib.suppress(OSError):
            socket.create_connection((urlsplit(cf.CATALOG_URL).hostname, 443), timeout=10).close()
            return True
        if time.monotonic() >= until:
            return False
        time.sleep(2)


OFFLINE = "There is no internet connection, so the websites cannot be checked. Please try again later."


def visit_all(data_dir: Path, todo: dict[str, str], report) -> None:
    """Open the websites {domain: address} and store what they say. Those that do not work get a second chance."""
    waiting, again, mutex, offline = deque(todo.items()), deque(), threading.Lock(), threading.Event()
    finished, busy, done, saved, told = {}, 0, 0, time.monotonic(), 0.0

    def next_one():
        """(domain, address, second try), or None to wait a moment, or False when there is nothing left."""
        nonlocal busy
        with mutex:
            if waiting:
                found = (*waiting.popleft(), False)
            elif again and time.monotonic() >= again[0][0]:
                found = again.popleft()[1:]
            else:
                return None if busy or again else False
            busy += 1
            return found

    def note(domain: str, url: str, second: bool, facts: dict, our_fault: bool) -> None:
        nonlocal busy, done, saved, told
        with mutex:
            busy -= 1
            failed = facts["state"] in ("gone", "silent") or facts.get("error", 0) >= 500
            if our_fault or (failed and not second):
                again.append((time.monotonic() + SECOND_TRY, domain, url, second or not our_fault))
                return
            finished[domain] = facts
            done += 1
            if time.monotonic() - told > 0.5 or done == len(todo):
                report(stage="check", message="Checking websites", done=done, total=len(todo))
                told = time.monotonic()
            if time.monotonic() - saved > 3:
                save(data_dir, finished)
                finished.clear()
                saved = time.monotonic()

    def work() -> None:
        while not offline.is_set() and (item := next_one()) is not False:
            if item is None:
                time.sleep(0.2)
                continue
            domain, url, second = item
            try:
                facts = website.visit(url, domain, clean)
            except Exception:  # one strange website must not end the check
                cf.log(data_dir, f"check of {domain} failed\n{traceback.format_exc()}")
                facts = {"state": "refused"}
            # While this computer has no connection, for example because it was in standby, every website looks dead.
            our_fault = facts["state"] in ("gone", "silent") and not online()
            if our_fault and not online(COMES_BACK):
                offline.set()
            note(domain, url, second, facts, our_fault)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(THREADS, len(todo)))]
    for thread in threads:
        thread.start()
    for _ in range(PATIENCE):  # a website that never comes to an end must not hold up the others
        working = [thread for thread in threads if thread.is_alive()]
        if not working:
            break
        working[0].join(1)
    with mutex:
        save(data_dir, finished)
    if offline.is_set():
        raise cf.FinderError(OFFLINE)


def look_up_followers(data_dir: Path, chosen: list[dict], report) -> list[str]:
    """Store the follower numbers of these companies. Returns what the user should know."""
    facts, keys, notices = known(data_dir), followers.keys(data_dir), []
    links = [with_facts(company, facts).get("links", {}) for company in chosen]
    for network, key in keys.items():
        addresses = list(dict.fromkeys(link[network] for link in links if network in link and link[network] not in facts
                                       and followers.can_look_up(network, link[network])))[:LIMIT]
        if addresses:
            report(stage="followers", message=f"Looking up {len(addresses)} {NETWORKS[network]} accounts")
            found: dict[str, int | None] = {}
            try:
                followers.LOOK_UP[network](addresses, key, found)
            except followers.Refused as exc:
                notices.append(str(exc))
            finally:
                save(data_dir, {address: {"followers": number} for address, number in found.items()})
    return notices


def check(data_dir: Path, job_id: str, rows: list[int], report) -> dict:
    every = cf.job_result(data_dir, job_id)["companies"]
    chosen = [every[row] for row in rows if row < len(every)]
    facts = known(data_dir)
    todo = {company["domain"]: company["website"] for company in chosen if company["domain"] and company["domain"] not in facts}
    if todo:
        report(stage="check", message="Checking websites", done=0, total=len(todo))
        if not online(COMES_BACK):
            raise cf.FinderError(OFFLINE)
        visit_all(data_dir, todo, report)
    return {"notices": look_up_followers(data_dir, chosen, report)}


# ------------------------------------------------------------------- in the background

ENDING = ".check.json"
_start_lock = threading.Lock()
STOPPED = "The check stopped unexpectedly. Please start it again; everything that was found so far is saved."


def status(data_dir: Path, job_id: str) -> dict:
    """The progress of the last check of this search; its state is "none" when there was none."""
    return cf.read_status(cf.job_path(data_dir, job_id, ENDING), STOPPED) or {"state": "none"}


def start(data_dir: Path, job_id: str, **view) -> dict:
    """Check the first companies of this view of a finished search that are not checked yet.

    While a check of the same search is running, no other one is started.
    """
    with _start_lock:  # so that two requests at once cannot both start one
        if status(data_dir, job_id)["state"] != "running":
            every = companies(data_dir, job_id)
            row_of = {id(company): row for row, company in enumerate(every)}
            rows = [row_of[id(company)] for company in to_check(data_dir, cf.select_companies(every, **view))[:LIMIT]]
            if not rows:
                raise cf.FinderError("Everything in this list has been checked already.")
            cf.launch(data_dir, cf.job_path(data_dir, job_id, ENDING), "Starting the check", Path(__file__).name,
                      [f"--job={job_id}", "--rows=" + ",".join(map(str, rows))])
        return status(data_dir, job_id)


def main() -> int:
    ap = argparse.ArgumentParser(description="Checks companies of a finished search. Started by the web server.")
    ap.add_argument("--job", required=True)
    ap.add_argument("--rows", required=True, help="their places in the result, separated by commas")
    ap.add_argument("--data-dir", required=True)
    args = ap.parse_args()
    data_dir, rows = Path(args.data_dir), [int(row) for row in args.rows.split(",")]
    cf.run_in_background(data_dir, cf.job_path(data_dir, args.job, ENDING), "The check",
                         lambda report: check(data_dir, args.job, rows, report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
