#!/usr/bin/env python3
"""Find With Me engine: plain-English request -> companies from Overture Maps Places.

The web server (server.py) uses this file as a module. It also works on its own:
  python company_finder.py "software companies in Noida"              table on screen
  python company_finder.py "software companies in Noida" --csv a.csv  spreadsheet
  python company_finder.py "software companies in Noida" --json       JSON on stdout
  python company_finder.py "salons in Noida without a website"        businesses that have none
  python company_finder.py "dentists in Austin, Texas" --parse        what the request means, without searching
  python company_finder.py --places tex                              cities, states and countries that start with this
  python company_finder.py --options                                  every company type
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import difflib
import heapq
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import places
import website
from contacts import NETWORKS, best_email, emails_in, is_free, profile, profiles
from words import fold, phrase_key, singular, split_words, tokenize

HERE = Path(__file__).resolve().parent
CATALOG_URL = "https://stac.overturemaps.org/catalog.json"
S3_PATH = "s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
S3_REGION = "us-west-2"

MAX_TEXT = 300
CACHE_DAYS = 60            # a saved city is downloaded again after this many days
CACHE_FORMAT = 3           # raise this when the saved columns change; older files are then downloaded again
# Overture rates from 0 to 1 how sure it is that a place exists. A website is one more sign of life, so without one
# the rating has to be higher. The key is "without a website".
MIN_CONFIDENCE = {False: 0.2, True: 0.5}
JOB_KEEP_DAYS = 7
JOBS_KEPT = 30             # and no more than this many results, because a large one takes 20 MB
MAX_CITIES = 30            # in one search
MAX_RESULTS = 100_000      # companies in one result
HEARTBEAT = 2              # seconds between progress updates
STALE_AFTER = 60           # a job or lock silent for this long is considered dead


def env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(os.environ.get(name, default))))
    except ValueError:
        return default


PARALLEL = env_int("COMPANY_FINDER_PARALLEL", 3, 1, 6)       # cities downloaded at once
MEMORY_MB = env_int("COMPANY_FINDER_MEMORY_MB", 1024, 256, 16384)  # per download
MAX_JOBS = env_int("COMPANY_FINDER_MAX_JOBS", 3, 1, 20)      # searches running at once


class FinderError(Exception):
    """A problem with a message that is safe and useful to show to the user."""


# --------------------------------------------------------------------------- config

@lru_cache(maxsize=None)
def types_file() -> dict:
    return json.loads((HERE / "types.json").read_text(encoding="utf-8"))


def types_config() -> dict:
    return types_file()["types"]


@lru_cache(maxsize=None)
def categories() -> dict:
    """Overture category code -> its full hierarchy."""
    return json.loads((HERE / "categories.json").read_text(encoding="utf-8"))


def code_label(code: str) -> str:
    label = re.sub(r"\b(And|Or|Of)\b", lambda m: m[0].lower(), code.replace("_", " ").title())
    label = re.sub(r"\b(B2b|It|Atm|Tv|Dj|Hvac|Rv|Dvd)\b", lambda m: m[0].upper(), label)
    return re.sub(r"\b(Wom|M|Childr)ens\b", r"\1en's", label)


def type_info(type_id: str) -> dict:
    """A type from types.json, or 'cat:<code>' for any other Overture category."""
    if type_id in types_config():
        return types_config()[type_id]
    code = type_id[4:] if type_id.startswith("cat:") else ""
    if code in categories() and categories()[code][0] != "education":
        return {"label": code_label(code), "codes": [code]}
    raise FinderError("Unknown company type. Please pick one from the list.")


def check_cities(ids: list[str]) -> list[str]:
    known = places.cities()
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise FinderError("Which place should I search? Please choose a city.")
    if any(c not in known for c in ids):
        raise FinderError("Unknown city. Please pick one from the list.")
    if len(ids) > MAX_CITIES:
        raise FinderError(f"Please choose at most {MAX_CITIES} cities for one search.")
    return ids


def check_types(ids: list[str]) -> list[str]:
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise FinderError("What kind of companies? Please choose a type.")
    for t in ids:
        type_info(t)
    return ["all"] if "all" in ids else ids


def summary(type_labels: list[str], city_ids: list[str], without_website: bool) -> str:
    parts = (", ".join(type_labels), places.summary_label(city_ids), "no website" if without_website else "")
    return " | ".join(part for part in parts if part)


def options() -> dict:
    return {
        "status": "ok",
        "groups": [{"id": k, "label": v["name"], "cities": v["cities"]} for k, v in places.config()["groups"].items()],
        "types": [{"id": k, "label": v["label"]} for k, v in types_config().items()],
    }


# ---------------------------------------------------------- understanding the request

STOPWORDS = frozenset("""
a all also an and any are around as at available based best biggest business businesses by can check
co companies company contact contacts corporate details directory display each enterprise enterprises every
fetch find firm firms for from get give good have help i in including into is it
its kind kindly know large leading like list listing local located looking me my name names
near nearby need number of office offices official on or organisation organisations organization organizations other
our out phone place please plz provide provider providers region search sector service services show small some startup
startups such tell that the their them there these this to top type types url urls
want we web-site website websites what where which who with within working would you
agency agencies area city email emails but does do has having had who whose those they yet still only already listed us
map maps listings lead leads client clients customer customers owner owners people person
hai hain ho h jinki jinke jinka jiski jiska paas pas mein ka ki ke ko wale wali chahiye""".split())

NEGATIONS = {"except", "excluding", "exclude", "without", "not", "no", "non", "minus"}
EDUCATION_WORDS = {"school", "college", "institute", "academy", "university", "coaching", "tuition", "training",
                   "education", "course", "class", "educational", "tutor"}
# Words that mean another company type outside India
ABROAD = {"builder": "construction"}
# Places that nobody can search at once
TOO_LARGE = {(singular(w),) for w in """world worldwide global globally earth europe european asia asian africa african oceania
scandinavia balkans caribbean gcc eu continent""".split()} | {("middle", "east"), ("latin", "america"), ("north", "america"),
                                                             ("south", "america"), ("central", "america"), ("southeast", "asia")}


def word_set(text: str) -> frozenset:
    return frozenset(singular(word) for word in text.split())


# "without a website", "does not have its own website", "website not available", "website nahi hai"
SITE_WORDS = word_set("website webpage homepage site")
NO_BEFORE = word_set("no not non without dont don doesnt doesn havent haven hasnt hasn lack lacks lacking zero")
NO_AFTER = word_set("missing absent unavailable nahi nahin nhi")
NO_AFTER_NOT = word_set("available listed there present found exist given mentioned working")
LINKING = word_set("""a an any the their its his her own proper official working active listed available web t do does have has
having had got get with yet is are was ki ka hai""")
GOOGLE_WORDS = {"google", "gmb", "gmap"}


def is_site_word(word: str) -> bool:
    return word in SITE_WORDS or (len(word) > 5 and difflib.SequenceMatcher(None, word, "website").ratio() >= 0.8)


def no_website_words(words: list[str]) -> set[int]:
    """Positions of the words that say "without a website"; empty when the text does not say so."""
    for site in (i for i, word in enumerate(words) if is_site_word(word)):
        start = site - 1
        while start >= 0 and words[start] in LINKING:
            start -= 1
        if start >= 0 and words[start] in NO_BEFORE:
            return set(range(start, site + 1))
        end = site + 1
        while end < len(words) and words[end] in LINKING:
            end += 1
        if words[end:end + 1] and words[end] in NO_AFTER:
            return set(range(site, end + 1))
        if words[end:end + 1] == ["not"] and (end + 1 == len(words) or words[end + 1] in NO_AFTER_NOT):
            return set(range(site, min(end + 2, len(words))))
    return set()


SHOP_WORDS = ("shop", "store", "showroom")


@lru_cache(maxsize=None)
def vocabulary() -> dict:
    """phrase (tuple of singular words) -> ('type', id) | ('education', code)"""
    vocab = {}
    for code, path in categories().items():
        kind = ("education", code) if path[0] == "education" else ("type", "cat:" + code)
        vocab[phrase_key(code)] = kind
        # "yoga studio" and "yoga studio service" style codes: allow the short form too
        words = phrase_key(code)
        if len(words) > 1 and words[-1] in {"service", "company", "agency"}:
            vocab.setdefault(words[:-1], kind)
        # "book shop" and "toy showroom" for the codes bookstore and toy_store
        if words[-1] == "bookstore":
            words = (*words[:-1], "book", "store")
        if len(words) > 1 and words[-1] in SHOP_WORDS:
            for word in SHOP_WORDS:
                vocab.setdefault((*words[:-1], word), kind)
    for code, phrases in types_file()["other_words"].items():
        vocab.update({phrase_key(phrase): ("type", "cat:" + code) for phrase in phrases})
    for word in EDUCATION_WORDS:
        vocab[(singular(word),)] = ("education", word)
    for type_id, info in types_config().items():
        for phrase in [info["label"], *info["synonyms"]]:
            vocab[phrase_key(phrase)] = ("type", type_id)
    vocab.pop((), None)
    return vocab


QUESTIONS = {"place": "Which place should I search?", "type": "What kind of companies are you looking for?"}


def suggestion(word: str, types_only=False) -> dict | None:
    """What an unknown word may have been meant to be."""
    names = {" ".join(phrase): type_id for phrase, (kind, type_id) in vocabulary().items() if kind == "type"}
    close = difflib.get_close_matches(singular(word.lower()), names, n=1, cutoff=0.8)
    alike = difflib.SequenceMatcher(None, singular(word.lower()), close[0]).ratio() if close else 0
    place = None if types_only or alike >= 0.9 else places.similar(word)
    if place:
        return {"word": word, "kind": "place", "label": places.label_of(place), "items": places.as_option(place)["cities"]}
    if close:
        label = type_info(names[close[0]])["label"]
        return {"word": word, "kind": "type", "label": label, "items": [{"id": names[close[0]], "label": label}]}
    return None


def part_of_city(words: list[str], start: int, place: int, end: int, type_at, stop: set, after_comma: set) -> set[int]:
    """Positions of the words around a place that only name a part of it: "in Salt Lake Kolkata", "near Delhi airport".

    start: where the words after "in" or "near" begin. place, end: where the name of the place starts and ends.
    """
    typed = any(type_at(i)[1] for i in range(start))  # "restaurants near the hospital", but "hospitals in Delhi"

    def spots(i: int, stop_at: int, after: bool) -> set[int]:
        first, named = i, 0
        while i < stop_at:
            size, hit = type_at(i)
            covered = words[i:i + max(size, 1)]
            landmark = not places.LANDMARKS.isdisjoint(covered + words[i + size:i + size + 1][:size])
            if hit and not (landmark and typed) and (hit[0] == "education" or not hit[1].startswith("cat:")):
                break
            if after and (i in after_comma or (not hit and words[i] in stop)):
                break
            i += len(covered)
            if landmark and typed:
                named = i
            elif not hit and covered[0] not in stop and covered[0] not in places.BETWEEN and not after:
                named = i
            if after and (named or i - first > 3):
                break
        if after:
            while named and named < len(words) and named not in after_comma and words[named].isdigit():
                named += 1  # "DLF phase 3"
        elif i < stop_at:
            return set()  # something other than the name of a spot stands there: "in software in Delhi"
        elif named:
            named = stop_at
            while words[named - 1] in (stop | places.BEFORE) - places.LANDMARKS:
                named -= 1
        return set(range(first, named))

    before = spots(start, place, False)
    if place == len(words):  # "restaurants in Delhi near the airport"
        return before if any(words[i] in places.LANDMARKS for i in before) else set()
    return before | (spots(end, len(words), True) if typed else set())


def parse_request(text: str) -> dict:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        raise FinderError("Please type what you are looking for.")
    if len(text) > MAX_TEXT:
        raise FinderError(f"Please keep the request under {MAX_TEXT} characters.")

    raw, after_comma = split_words(text)
    words = [singular(t.lower()) for t in raw]
    stop = {singular(w) for w in STOPWORDS}
    vocab = vocabulary()
    longest = max(map(len, vocab))
    no_website = no_website_words(words)
    skipped = no_website | {i for i, word in enumerate(words) if word in GOOGLE_WORDS}
    too_large = {i + k for i in range(len(words)) for n in (1, 2) for k in range(n) if tuple(words[i:i + n]) in TOO_LARGE}

    def type_at(i: int) -> tuple[int, tuple | None]:
        """The longest company type that starts at this word: (number of words, meaning)."""
        for n in range(min(longest, len(words) - i), 0, -1):
            candidate = tuple(words[i:i + n])
            if n == 1 and candidate[0] in stop:
                # "IT" in capitals is a company type; "it" is just a word
                if not (candidate[0] == "it" and raw[i] == "IT" and text != text.upper()):
                    continue
            if candidate in vocab:
                return n, vocab[candidate]
        return 0, None

    where = places.read(raw, after_comma, skipped | too_large, lambda i: type_at(i)[0], STOPWORDS)
    cities = where.cities
    abroad = bool(cities) and all(places.cities()[c].country != places.HOME for c in cities)
    parts: set[int] = set()  # words that name a part of a city: "in Salt Lake, Kolkata", "near the airport"
    for start, place, end in where.leads:
        parts |= part_of_city(words, start, place, end, type_at, stop, after_comma)
    types: list[str] = []
    unknown: list[tuple[int, int]] = []  # first word and end of everything that was not understood
    education = negated = False
    before = ""  # what the previous word was

    i = 0
    while i < len(words):
        if i in skipped or i in too_large or i in where.used or i in parts:
            before = ""
            i += 1
            continue
        size, hit = type_at(i)
        if hit is None:
            before = ""
            if words[i] in NEGATIONS:
                negated = True
            elif words[i] not in stop:
                unknown.append((i, i + 1))
                before = "unknown"
            i += 1
            continue
        kind, value = hit
        if value == "shops" and size == 1 and before:
            # "jewellery showroom" means jewellers, not every shop; "xyz shop" is something I do not know
            if before == "unknown":
                unknown[-1] = (unknown[-1][0], i + 1)
            i += 1
            continue
        before = kind if kind == "type" else ""
        if kind == "education":
            education = True
        else:
            value = ABROAD.get(words[i], value) if abroad and size == 1 else value
            types += [value] if value not in types else []
        i += size

    if len(types) > 1:
        types = [t for t in types if t != "all"]  # "all types of software companies"

    suggestions = []
    for start, end in [] if len(unknown) > 20 else unknown:
        known = where.maybe.get(start)
        no_place = not cities and not where.choices
        if known and no_place:  # the exact name of a small place, but without "in" or "near"
            suggestions.append({"word": " ".join(raw[start:known[0]]), "kind": "place", "label": places.label_of(known[1]),
                                "items": places.as_option(known[1])["cities"]})
            continue
        # Two unknown words in a row can be one misspelt name, such as "san fransisco".
        pair = next((e for s, e in unknown if s == end), None)
        place_wanted = no_place or start in where.expected
        found = suggestion(" ".join(raw[start:pair])) if pair and place_wanted else None
        found = found if found and found["kind"] == "place" else suggestion(" ".join(raw[start:end]), types_only=not place_wanted)
        if found and not any(found["items"] == x["items"] or raw[start] in x["word"].split() for x in suggestions):
            suggestions.append(found)

    questions = {part: QUESTIONS[part] for part, found in (("place", cities), ("type", types)) if not found}
    unclear = [choice["word"] for choice in where.choices if not choice["chosen"]]
    if "place" in questions and unclear:
        questions["place"] = f"Which {unclear[0]} do you mean?"
    elif "place" in questions and too_large:
        questions["place"] = "Which country, state or city? A whole continent or the world is too large for one search."
    notes = [f"{area.split(' (')[0]} is too large to search as a whole, so I picked its {area.split(' (')[1][:-1]}. "
             "Add or remove cities below." for area in where.areas]
    if education:
        notes.append("Schools, colleges and training institutes are always left out of the results.")
    if parts:
        notes.append("I can only search whole cities, so I left out: " + " ".join(raw[i] for i in sorted(parts)) + ".")
    if unknown:
        notes.append("I did not understand: " + ", ".join(" ".join(raw[a:b]) for a, b in unknown) + ".")
    if negated:
        notes.append("I cannot leave things out with words like \"except\" or \"not\". Please check what I understood below.")
    if GOOGLE_WORDS & set(words):
        notes.append("I cannot search inside Google, so I use open map data instead. Businesses without a website get "
                     "a link that looks them up on Google.")

    type_labels = [type_info(t)["label"] for t in types]
    return {
        "status": "need_input" if questions else "ok",
        "text": text,
        "questions": questions,
        # The page searches straight away only when nothing needs a second look.
        "confirm": bool(questions or negated or suggestions or unclear or where.areas),
        "cities": places.as_items(cities),
        "types": [{"id": t, "label": label} for t, label in zip(types, type_labels)],
        "without_website": bool(no_website),
        "summary": summary(type_labels, cities, bool(no_website)),
        "suggestions": suggestions,
        "choices": where.choices,
        "notes": notes,
    }


# ------------------------------------------------------------------------- websites

HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,24}|xn--[a-z0-9-]{2,59})$")
TRACKING = re.compile(r"^(utm_|gclid|fbclid|y_source|mc_|igsh|_ga|ref$|source$|sc_)", re.I)


def clean_url(value: str | None) -> tuple[str, str] | None:
    """(safe http/https URL, host without www), or None when it is not a usable web address."""
    value = (value or "").strip()
    if not value or any(ord(ch) < 33 or ch in "<>\"'`\\{}|^" for ch in value):
        return None
    if not re.match(r"^[a-z][a-z0-9+.-]*:", value, re.I) or re.match(r"^[a-z0-9.-]+\.[a-z]+:\d+", value, re.I):
        value = "http://" + value.lstrip("/")
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except (ValueError, UnicodeError):
        return None
    if parts.scheme.lower() not in ("http", "https") or not HOST_RE.match(host):
        return None
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not TRACKING.match(k)])
    netloc = host + (f":{port}" if port and port not in (80, 443) else "")
    url = urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", query, ""))
    return url, (host[4:] if host.startswith("www.") else host)


def read_list(name: str) -> tuple[set[str], set[str]]:
    """The entries of a text file, and apart from them the names written as "name.*", which count under any ending."""
    lines = [line.strip() for line in (HERE / name).read_text(encoding="utf-8").splitlines()]
    lines = [line for line in lines if line and not line.startswith(("#", "//"))]
    return {x for x in lines if not x.endswith(".*")}, {x[:-2] for x in lines if x.endswith(".*")}


@lru_cache(maxsize=None)
def site_lists() -> tuple[set, set, set, set]:
    """Blocked sites, the endings under which everybody can have a site ("com", "co.uk", "*.bd", "wixsite.com"),
    and for both the names that count under any ending."""
    blocked, blocked_names = read_list("blocked_domains.txt")
    hosted, hosted_names = read_list("hosted_domains.txt")
    official, _ = read_list("public_suffix_list.dat")
    endings = {x if x.isascii() else x.encode("idna").decode("ascii") for x in official}
    return blocked, endings | hosted, blocked_names, hosted_names


@lru_cache(maxsize=100_000)
def domain_of(host: str) -> str | None:
    """The registered domain, or None for social media, directories and other blocked sites."""
    blocked, endings, blocked_names, hosted_names = site_lists()
    labels = host.split(".")
    tails = [".".join(labels[i:]) for i in range(len(labels))]  # "shop.example.co.uk", "example.co.uk", "co.uk", "uk"
    if not blocked.isdisjoint(tails):
        return None
    start = len(labels) - 2  # where the registered name starts
    for i, tail in enumerate(tails):
        if "!" + tail in endings:  # an exception in the official list
            start = i
            break
        if tail in endings or (i + 1 < len(tails) and "*." + tails[i + 1] in endings):
            start = i - 1
            break
    if start >= 0 and labels[start] in hosted_names:  # blogspot.com, blogspot.co.uk ...
        start -= 1
    if start < 0 or labels[start] in blocked_names:
        return None
    return tails[start]


def company_site(websites) -> tuple[str, str] | None:
    """First website that belongs to the company itself: (url, domain)."""
    for value in websites or []:
        cleaned = clean_url(value)
        if not cleaned:
            continue
        url, host = cleaned
        if host == "sites.google.com":  # Google Sites: the path identifies the company
            path = [p for p in urlsplit(url).path.split("/") if p][:2]
            if len(path) == 2 and path[0] == "view":
                return url, "sites.google.com/view/" + path[1].lower()
            continue
        domain = domain_of(host)
        if domain:
            return url, domain
    return None


# ------------------------------------------------------------------------- download

def connect(data_dir: Path, remote: bool = False):
    try:
        import duckdb
    except ImportError:
        raise FinderError("The Python package 'duckdb' is not installed. See the setup steps in README.md.") from None
    con = duckdb.connect()
    # Both kept inside the project: a web server account often has no home folder, or cannot write to it.
    ext = data_dir / "duckdb_extensions"
    ext.mkdir(parents=True, exist_ok=True)
    con.execute("SET home_directory = " + sql_text(data_dir.as_posix()))
    con.execute("SET extension_directory = " + sql_text(ext.as_posix()))
    temporary = data_dir / "tmp"  # used when a search needs more memory than allowed
    temporary.mkdir(exist_ok=True)
    con.execute("SET temp_directory = " + sql_text((temporary / str(os.getpid())).as_posix()))
    con.execute(f"SET memory_limit = '{MEMORY_MB}MB'")
    # Each thread keeps a block of data in memory, so with too many of them a large search would not fit into the limit.
    con.execute(f"SET threads = {min(os.cpu_count() or 1, max(1, MEMORY_MB // 128))}")
    con.execute("SET preserve_insertion_order = false")
    if remote:
        load_httpfs(con)
        con.execute(f"SET s3_region = '{S3_REGION}'")
        con.execute("SET http_timeout = 60")
        con.execute("SET http_retries = 5")
        con.execute("SET threads = 8")  # mostly waiting for the network
    return con


_install_lock = threading.Lock()


def load_httpfs(con) -> None:
    """Load DuckDB's network extension, installing it the first time. Installs must not overlap."""
    with _install_lock:
        for attempt in range(5):
            try:
                con.execute("LOAD httpfs")
                return
            except Exception:
                try:
                    con.execute("INSTALL httpfs")
                    con.execute("LOAD httpfs")
                    return
                except Exception:  # possibly another process installing it right now
                    if attempt == 4:
                        raise
                    time.sleep(1 + attempt)


def sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def write_json(path: Path, data: dict) -> None:
    """Replace the file in one step, so a reader never sees half of it."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: someone is reading the old file right now
            time.sleep(0.05)
    tmp.unlink(missing_ok=True)
    raise OSError(f"could not write {path.name}")


NOT_REACHED = "Could not reach Overture Maps to find the latest data. Check the internet connection and try again."


def latest_release() -> str:
    request = urllib.request.Request(CATALOG_URL, headers={"User-Agent": "company-finder"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.load(response).get("latest", "")
    except (OSError, ValueError) as exc:
        raise FinderError(NOT_REACHED) from exc
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", str(release)):
        raise FinderError("Overture Maps did not report a latest release. Please try again later.")
    return release


def cache_paths(data_dir: Path, city_id: str) -> tuple[Path, Path]:
    folder = data_dir / "cache"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{city_id}.parquet", folder / f"{city_id}.json"


def cached_info(data_dir: Path, city_id: str) -> dict | None:
    parquet, meta = cache_paths(data_dir, city_id)
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
        if info.get("format") != CACHE_FORMAT:
            return None
        info["fresh"] = (time.time() - info["saved"] < CACHE_DAYS * 86400
                         and info["bbox"] == list(places.cities()[city_id].bbox))
        return info if parquet.is_file() else None
    except (OSError, ValueError, KeyError):
        return None


class CityLock:
    """Stops two searches from downloading the same city at the same time."""

    def __init__(self, data_dir: Path, city_id: str):
        self.path = data_dir / "cache" / f"{city_id}.lock"
        self.stop = threading.Event()

    def acquire(self) -> bool:
        for _ in range(2):
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                threading.Thread(target=self._touch, daemon=True).start()
                return True
            except (FileExistsError, PermissionError):
                try:
                    if time.time() - self.path.stat().st_mtime < STALE_AFTER:
                        return False
                    self.path.unlink()  # left behind by a search that crashed
                except OSError:
                    return False
        return False

    def _touch(self) -> None:
        while not self.stop.wait(HEARTBEAT):
            try:
                os.utime(self.path)
            except OSError:
                pass

    def release(self) -> None:
        self.stop.set()
        for _ in range(20):
            try:
                self.path.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.05)


def watch_progress(con, stop: threading.Event, progress) -> None:
    while not stop.wait(1):
        try:
            progress(max(0.0, min(1.0, con.query_progress() / 100)))
        except Exception:  # progress is only for display
            return


def data_files(data_dir: Path, release: str) -> dict[str, list]:
    """The files of a release, and the boxes of the blocks inside them.

    Opening all of these files for every city would take longer than reading what a city needs, so this is saved.
    """
    path = cache_paths(data_dir, "delhi")[0].with_name(f"index-{release}.json")
    files = read_json(path)
    if files is None:
        con = connect(data_dir, remote=True)
        try:
            found = con.execute(f"""
                SELECT file_name, min(stats_min_value::DOUBLE) FILTER (side = 'xmin'), min(stats_min_value::DOUBLE) FILTER (side = 'ymin'),
                       max(stats_max_value::DOUBLE) FILTER (side = 'xmin'), max(stats_max_value::DOUBLE) FILTER (side = 'ymin')
                FROM (SELECT *, right(path_in_schema, 4) AS side FROM parquet_metadata({sql_text(S3_PATH.format(release=release))})
                      WHERE path_in_schema IN ('bbox, xmin', 'bbox, ymin'))
                GROUP BY file_name, row_group_id ORDER BY file_name, row_group_id""").fetchall()
        finally:
            con.close()
        files = {}
        for name, *box in found:
            # A block without numbers may hold anything.
            files.setdefault(name, []).append([-180, -90, 180, 90] if None in box else [round(x, 4) for x in box])
        for old in path.parent.glob("index-*.json"):
            with contextlib.suppress(OSError):
                old.unlink()
        write_json(path, files)
    return files


OPEN_ONLY = "AND operating_status IS DISTINCT FROM 'permanently_closed'"
# Fields that a search can do without: (field, how it is used, what replaces it)
OPTIONAL = [("operating_status", OPEN_ONLY, ""), ("emails", "websites, emails,", "websites, NULL::VARCHAR[] AS emails,")]


def inside(bbox) -> str:
    west, south, east, north = map(float, bbox)
    return f"bbox.xmin BETWEEN {west} AND {east} AND bbox.ymin BETWEEN {south} AND {north}"


def overlap(a, b) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def same_country(city: places.City) -> str:
    """SQL that keeps places across a border out: Tijuana is not San Diego, and Jersey City is not New York."""
    if city.own:
        return ""
    country, state = "addresses[1].country", "addresses[1].region"
    # Places without a country stay, and so do disputed areas: codes that start with X, except XK for Kosovo.
    rule = f"AND ({country} = '{city.country}' OR {country} IS NULL OR ({country} LIKE 'X%' AND {country} <> 'XK'))"
    if city.country == "US" and city.region:
        short = city.region[3:]
        rule += f" AND ({state} IN ('{short}', 'US-{short}', '') OR {state} IS NULL)"
    return rule


def download_city(data_dir: Path, city_id: str, release: str, files: dict[str, list], progress=lambda _: None) -> None:
    city = places.cities()[city_id]
    west, south, east, north = city.bbox
    around = (west - 0.001, south - 0.001, east + 0.001, north + 0.001)  # the numbers in "files" are rounded
    needed = [name for name, boxes in files.items() if any(overlap(box, around) for box in boxes)] or list(files)[:1]
    parquet, meta = cache_paths(data_dir, city_id)
    tmp = parquet.with_name(f"{city_id}.{os.getpid()}.part")
    query = f"""
        COPY (
            SELECT id, names.primary AS name, websites, emails, socials, phones,
                   addresses[1].freeform AS street, addresses[1].locality AS locality,
                   addresses[1].region AS region, addresses[1].postcode AS postcode,
                   taxonomy.primary AS category, taxonomy.hierarchy AS hierarchy, basic_category,
                   confidence, bbox.xmin AS lon, bbox.ymin AS lat
            FROM read_parquet([{", ".join(map(sql_text, needed))}])
            WHERE {inside(city.bbox)} AND names.primary IS NOT NULL {same_country(city)} {OPEN_ONLY}
        ) TO {sql_text(tmp.as_posix())} (FORMAT parquet, COMPRESSION zstd)"""
    try:
        for pause in (3, 10, 30, None):  # so that a short break in the connection does not end the search
            con, stop = connect(data_dir, remote=True), threading.Event()
            con.execute("SET enable_progress_bar = true")
            con.execute("SET enable_progress_bar_print = false")
            watcher = threading.Thread(target=watch_progress, args=(con, stop, progress), daemon=True)
            try:
                watcher.start()
                con.execute(query)
                rows = con.execute(f"SELECT count(*) FROM read_parquet({sql_text(tmp.as_posix())})").fetchone()[0]
                break
            except Exception as exc:
                if pause is None:
                    raise
                for field, use, instead in OPTIONAL:  # should a later release no longer have this field
                    if field in str(exc) and use in query:
                        query, pause = query.replace(use, instead), 0
            finally:
                stop.set()
                watcher.join()
                con.close()
            time.sleep(pause)
        os.replace(tmp, parquet)
        write_json(meta, {"format": CACHE_FORMAT, "release": release, "saved": time.time(), "rows": rows,
                          "bbox": list(city.bbox)})
    finally:
        tmp.unlink(missing_ok=True)


def ensure_cities(data_dir: Path, city_ids: list[str], refresh: bool, report) -> tuple[list[str], list[str]]:
    """Make sure every city is saved on disk. Returns (releases used, notices)."""
    names = places.short_names(city_ids)
    state = {}
    for c in city_ids:
        info = cached_info(data_dir, c)
        state[c] = "saved" if info and info["fresh"] and not refresh else "waiting"
    todo = [c for c in city_ids if state[c] == "waiting"]
    notices: list[str] = []
    failed: dict[str, Exception] = {}
    part = {c: 0.0 for c in todo}
    mutex = threading.Lock()

    def show() -> None:
        busy = [names[c] for c in todo if state[c] == "downloading"]
        finished = sum(1.0 if state[c] in ("saved", "failed") else part[c] for c in todo)
        report(stage="download", percent=int(100 * finished / len(todo)),
               message="Downloading " + ", ".join(busy) if busy else
                       "Download finished" if finished == len(todo) else "Preparing the download",
               cities=[{"name": names[c], "state": state[c]} for c in city_ids])

    def mark(city: str, value: str, fraction: float = 0.0) -> None:
        with mutex:
            state[city] = value
            part[city] = max(part[city], fraction)
            show()

    if todo:
        show()
        started = time.time()
        try:
            release = latest_release()
            files = data_files(data_dir, release)
        except Exception as exc:
            log(data_dir, f"could not look for the latest data\n{traceback.format_exc()}")
            if any(cached_info(data_dir, c) is None for c in todo):
                raise exc if isinstance(exc, FinderError) else FinderError(NOT_REACHED) from exc
            notices.append("Could not check for newer data, so these results use the copy saved earlier.")
            todo_now: list[str] = []
        else:
            todo_now = todo

        def work(city: str) -> None:
            lock = CityLock(data_dir, city)
            while not lock.acquire():  # another search is already downloading this city
                mark(city, "downloading")
                time.sleep(1)
            try:
                info = cached_info(data_dir, city)
                if not (info and info["fresh"] and info["saved"] >= started):
                    mark(city, "downloading")
                    download_city(data_dir, city, release, files, lambda f: mark(city, "downloading", f))
                mark(city, "saved")
            except Exception as exc:  # reported below, once the other cities are finished
                log(data_dir, f"download of {city} failed\n{traceback.format_exc()}")
                failed[city] = exc
                mark(city, "failed")
            finally:
                lock.release()

        with ThreadPoolExecutor(PARALLEL) as pool:
            list(pool.map(work, todo_now))

        lost = [names[c] for c in failed if cached_info(data_dir, c) is None]
        if lost:
            own = next((e for e in failed.values() if isinstance(e, FinderError)), None)
            if own:
                raise own
            raise FinderError(f"The download failed for {', '.join(lost)}. Check the internet connection and free "
                              "disk space, then search again. Cities that finished are saved and will not be "
                              "downloaded twice.")
        if failed:
            notices.append("Could not download newer data for " + ", ".join(names[c] for c in failed)
                           + ", so the copy saved earlier was used.")

    releases = sorted({cached_info(data_dir, c)["release"] for c in city_ids})
    return releases, notices


# --------------------------------------------------------------------------- search

# In South Asia training centres are filed under every category, so there the name decides.
STRICT_COUNTRIES = ("IN", "PK", "BD", "NP", "LK")
TRAINING_NAME = (r"(?i)institut|\b\w*academy\b|\btraining\b|\bschools?\b|\bcolleges?\b|\bcourses?\b|\bclasses\b"
                 r"|\bcoaching\b|\buniversity\b|\btuitions?\b|\btutors?\b|\btutorials?\b|\beducation\b|\bvidyalaya\b"
                 r"|\blearning cent(er|re)\b|\bskill cent(er|re)\b|\bbootcamp\b")
TRAINING_HOST = r"institut|academy|training|college|courses|coaching|\.ac\.in$|\.edu$|\.edu\.in$"
# Elsewhere the category is reliable, and "College Street Cafe" or "Institut de Beauté" are no schools. The name only
# decides when the category says nothing more than "business".
SCHOOL_NAME = (r"(?i)\b(academy|schools?|college|university|training|education|courses|tutoring|tutors?|tuition|bootcamp"
               r"|learning cent(er|re))\b")
SCHOOL_HOST = r"\.(edu|school|college|university|academy)$|\.(edu|ac|sch|k12)\.[a-z.]+$|\.k12\."
# "School ERP" is a software product, not a school.
TRAINING_ALLOW = (r"(?i)\b(school|college|university|institute|academy|education|coaching)s?\s+"
                  r"(management|erp|software|app|apps|bus|website|web|crm|marketing|street|st|road|rd|avenue|ave|park|station"
                  r"|square|town|city|heights|uniforms?)\b|\bold school\b")
HOST_SQL = r"regexp_extract(lower(trim(websites[1])), '^(?:https?://)?(?:www\.)?([^/?#:]+)', 1)"


def tidy(value) -> str:
    text = str(value or "")
    if "\\" in text or not text.isprintable():  # rare, so the slow part is skipped for all others
        text = re.sub(r"\\[tnr](?![a-z])", " ", text)  # some records hold a literal "\t"
        text = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in text)
    return " ".join(text.split()).strip(" ,")


@lru_cache(maxsize=None)
def locality_index() -> dict:
    cfg, index = places.config(), {}
    for name in cfg["outside"]:
        index[name] = None
    for city_id, city in cfg["cities"].items():
        for name in [city["name"], *city["aliases"]]:
            index[" ".join(t.lower() for t in tokenize(name))] = city_id
    return index


def city_of(searched: str, locality, region, lon: float, lat: float) -> str | None:
    """The city a place belongs to. The boxes of our own cities overlap, so there the written address decides first."""
    if not places.cities()[searched].own:
        return searched
    key = " ".join(t.lower() for t in tokenize(str(locality or "")))
    index = locality_index()
    if key in index:
        return index[key]
    if str(region or "").upper() in ("IN-DL", "DL", "DELHI"):
        return "delhi"
    best, best_distance = None, None
    for city_id, city in places.config()["cities"].items():
        west, south, east, north = city["bbox"]
        if west <= lon <= east and south <= lat <= north:
            distance = ((lon - (west + east) / 2) / (east - west)) ** 2 + ((lat - (south + north) / 2) / (north - south)) ** 2
            if best is None or distance < best_distance:
                best, best_distance = city_id, distance
    return best


def type_condition(info: dict, params: list) -> str:
    """SQL that is true when a place is of this type. Values travel as parameters."""
    params.append(info["codes"])
    parts = ["list_has_any(coalesce(hierarchy, []), ?::VARCHAR[])"]
    if info.get("weak_codes"):
        params += [info["weak_codes"], "(?i)" + info["weak_name"]]
        parts.append("(list_has_any(coalesce(hierarchy, []), ?::VARCHAR[]) AND regexp_matches(name, ?))")
    if info.get("name"):
        params.append("(?i)" + info["name"])
        parts.append("((hierarchy IS NULL OR hierarchy[1] = 'services_and_business') AND regexp_matches(name, ?))")
    condition = "(" + " OR ".join(parts) + ")"
    if info.get("not_name"):
        params.append("(?i)" + info["not_name"])
        condition += " AND NOT regexp_matches(name, ?)"
    if info.get("not_codes"):
        params.append(info["not_codes"])
        condition += " AND NOT list_has_any(coalesce(hierarchy, []), ?::VARCHAR[])"
    return "(" + condition + ")"


def load_places(con, data_dir: Path, city_ids: list[str]) -> None:
    """Fill the table "places" with everything that is saved for these cities, every place once."""
    def size(city: places.City) -> float:
        west, south, east, north = city.bbox
        return (east - west) * (north - south)

    def same_data(a: places.City, b: places.City) -> bool:
        return a.country == b.country and (a.country != "US" or a.region == b.region)

    parts, earlier = [], []
    for city in sorted((places.cities()[c] for c in city_ids), key=lambda c: (size(c), c.id)):
        # Boxes overlap. A place that lies in two of them belongs to the smaller one.
        elsewhere = "".join(f" AND NOT (lon BETWEEN {x.bbox[0]} AND {x.bbox[2]} AND lat BETWEEN {x.bbox[1]} AND {x.bbox[3]})"
                            for x in earlier if same_data(x, city) and overlap(x.bbox, city.bbox))
        parts.append(f"""SELECT id, name, websites, emails, socials, phones, street, locality, region, postcode, category, hierarchy,
                                confidence, lon, lat, '{city.id}' AS searched, '{city.country}' AS country, {HOST_SQL} AS host
                         FROM read_parquet({sql_text(cache_paths(data_dir, city.id)[0].as_posix())}) WHERE true{elsewhere}""")
        earlier.append(city)
    con.execute(f"""
        CREATE TEMP TABLE places AS
        SELECT *, coalesce(hierarchy[1] = 'education', false)
                    OR CASE WHEN country IN {STRICT_COUNTRIES}
                            THEN regexp_matches(plain_name, ?) OR coalesce(regexp_matches(host, ?), false)
                            ELSE coalesce(regexp_matches(host, ?), false)
                                 OR (coalesce(hierarchy[1], 'services_and_business') = 'services_and_business'
                                     AND regexp_matches(plain_name, ?)) END AS training
        FROM (SELECT *, regexp_replace(name, ?, '', 'g') AS plain_name FROM ({" UNION ALL ".join(parts)}))""",
                [TRAINING_NAME, TRAINING_HOST, SCHOOL_HOST, SCHOOL_NAME, TRAINING_ALLOW])
    hosts = [host for host, in con.execute("SELECT DISTINCT host FROM places WHERE host <> ''").fetchall()]
    con.execute("CREATE TEMP TABLE sites AS SELECT unnest(?::VARCHAR[]) AS host, unnest(?::VARCHAR[]) AS domain",
                [hosts, [domain_of(host) for host in hosts]])


def listed_email(emails) -> str:
    """The email address of a place, unless it is badly written or belongs to a directory."""
    for value in emails or []:
        value = tidy(value).lower()
        if emails_in(value) == [value]:
            host = value.partition("@")[2]
            tails = {host[i:] for i in range(len(host)) if i == 0 or host[i - 1] == "."}
            if is_free(value) or tails.isdisjoint(site_lists()[0]):
                return value
    return ""


def query_companies(data_dir: Path, city_ids: list[str], type_ids: list[str], without_website: bool,
                    min_confidence: float) -> tuple[list[dict], bool]:
    """The companies, and whether there are more than one result can hold."""
    params: list = []
    flags = "[" + ", ".join(type_condition(type_info(t), params) for t in type_ids) + "]"
    con = connect(data_dir)
    try:
        load_places(con, data_dir, city_ids)
        find = places_without_website if without_website else places_with_website
        companies = find(con, places.short_names(city_ids), type_ids, flags, params, min_confidence)
    finally:
        con.close()
    # When there are too many, those that the data is surest about stay.
    too_many = len(companies) > MAX_RESULTS
    if too_many:
        companies = heapq.nlargest(MAX_RESULTS, companies, key=lambda c: c["trust"])
    for company in companies:
        del company["trust"]
    companies.sort(key=lambda c: (fold(c["company"]).lower(), c["domain"], c["address"]))
    return companies, too_many


def type_labels_of(type_ids: list[str], flags: list[bool], category: str | None) -> list[str]:
    if type_ids == ["all"]:
        return [code_label(category or "other")]
    return [type_info(t)["label"] for t, on in zip(type_ids, flags) if on]


def full_address(country: str, street, locality, region, postcode) -> str:
    state = tidy(region).removeprefix(country + "-") if country in ("US", "CA", "AU") else ""
    return ", ".join(dict.fromkeys(part for part in (tidy(street), tidy(locality), state, tidy(postcode)) if part))


def town_of(country: str, locality, postcode) -> str:
    """The town and postcode for looking a business up. Our own cities are written in the result anyway."""
    return "" if country == places.HOME else " ".join(part for part in (tidy(locality), tidy(postcode)) if part)


MATCHES = 4 * MAX_RESULTS  # places that are looked at for one result


def places_with_website(con, names: dict, type_ids: list[str], flags: str, params: list, min_confidence: float) -> list[dict]:
    """One company per website domain."""
    # Domains with many places, or with places that teach. All others need no check.
    totals = {domain: (count, taught) for domain, count, taught in con.execute(
        """SELECT domain, count(*), count(*) FILTER (training) FROM places JOIN sites USING (host)
           WHERE domain IS NOT NULL GROUP BY 1 HAVING count(*) >= 8 OR count(*) FILTER (training) > 0""").fetchall()}
    rows = con.execute(f"""
        SELECT * FROM (
            SELECT name, websites, emails, socials, phones, street, locality, region, postcode, coalesce(confidence, 0) AS trust,
                   lon, lat, category, country, searched, {flags} AS flags
            FROM places WHERE host IS NOT NULL AND NOT training AND trust >= ?)
        WHERE list_contains(flags, true) ORDER BY trust DESC LIMIT {MATCHES}""", params + [min_confidence])

    order = [type_info(t)["label"] for t in type_ids]
    by_domain: dict[str, dict] = {}
    while chunk := rows.fetchmany(10_000):
        for (name, websites, emails, socials, phones, street, locality, region, postcode, trust, lon, lat, category, country,
             searched, on) in chunk:
            site = company_site(websites)
            city = city_of(searched, locality, region, lon, lat) if site else None
            name = tidy(name)
            if city not in names or not name:
                continue
            url, domain = site
            phone = tidy(next((p for p in phones or [] if p), ""))
            address = full_address(country, street, locality, region, postcode)
            company = by_domain.setdefault(domain, {"rank": None, "matches": 0, "types": {}, "cities": {}, "emails": {}, "links": {}})
            company["matches"] += 1
            # Every detail counts, so that equally good places never swap from one search to the next.
            rank = (-(trust + (0.1 if phone else 0)), name, address, url, phone, city)
            labels = type_labels_of(type_ids, on, category)
            if company["rank"] is None or rank < company["rank"]:
                company.update(rank=rank, near=town_of(country, locality, postcode), type=labels[:1])
            company["types"].update(dict.fromkeys(labels))
            company["cities"][names[city]] = None
            # Of several places the best one that has an address or a profile provides it.
            if email := listed_email(emails):
                company["emails"][email] = min(rank, company["emails"].get(email, rank))
            for network, link in profiles([*websites, *(socials or [])]).items():
                company["links"][network] = min((rank, link), company["links"].get(network, (rank, link)))

    companies = []
    for domain, found in by_domain.items():
        everything, taught = totals.get(domain, (0, 0))
        everything = max(everything, found["matches"])
        if everything >= 8 and found["matches"] / everything < 0.2:
            continue  # e.g. a bank with 1,000 branches, one of them filed under "software"
        if taught * 2 >= everything:
            continue  # the domain mostly belongs to an institute
        trust, name, address, url, phone, _ = found["rank"]
        companies.append({
            "company": name, "website": url, "domain": domain, "phone": phone,
            "email": best_email(sorted(found["emails"], key=found["emails"].get), domain),
            "links": {network: found["links"][network][1] for network in NETWORKS if network in found["links"]},
            "types": found["type"] if type_ids == ["all"] else sorted(found["types"], key=order.index),
            "cities": [city for city in names.values() if city in found["cities"]],
            "address": address, "near": found["near"], "trust": -trust,
        })
    return companies


# "Acme India Pvt. Ltd." and "ACME" are the same name; so are "+91 98765 43210" and "098765 43210".
NAME_KEY_SQL = r"""trim(regexp_replace(regexp_replace(lower(name), '[^\p{L}\p{M}\p{N}]+', ' ', 'g'),
                   '( (pvt|private|ltd|limited|llp|inc|india|llc|corp|plc|pty|pte|sdn bhd|gmbh|ug|kg|ag|sarl|sas|srl|s p a|s r l'
                   || '|bv|b v|ab|oy|aps|ltda|lda|sl|s l|sp z o o|s r o|d o o|kft|fze|fzco|wll))+ *$', ''))"""
PHONE_KEY_SQL = "right(regexp_replace(coalesce(phones[1], ''), '[^0-9]', '', 'g'), 10)"
# Sites where chains list their own branches. A page there means that the business belongs to a chain.
CHAIN_PAGE = r"(^|\.)(oyorooms|singleinterface|amazon)\."
# Public places that the data often files under a business category
PUBLIC_NAME = r"\b(govt|government|ministry|police|post office|(metro|railway|train|bus) station)\b"
PUBLIC_NAME_INDIA = r"\b(mcd|ndmc|cghs|esi)\b"


def find_brands(con) -> set[str]:
    """How the names of brands with a website start, such as "bata" or "axis bank".

    A brand is a start of one to three words that several places on the same website share, and that few places
    without this website use. So "hotel" is no brand, although many OYO hotels start with it.
    """
    return {start for start, in con.execute("""
        WITH starts AS (SELECT unnest(starts) AS start, domain, has_site FROM keyed),
        sites AS (SELECT start, domain, count(*) AS places FROM starts WHERE has_site GROUP BY ALL HAVING places >= 4),
        totals AS (SELECT start, count(*) AS places FROM starts GROUP BY ALL),
        -- "pizza" is no brand when nearly all of its places start with "pizza hut"
        longer AS (SELECT regexp_replace(start, ' [^ ]+$', '') AS start, domain, max(places) AS places
                   FROM sites WHERE contains(start, ' ') GROUP BY ALL)
        SELECT DISTINCT start FROM sites JOIN totals USING (start) LEFT JOIN longer USING (start, domain)
        WHERE sites.places >= 0.3 * totals.places AND coalesce(longer.places, 0) < 0.9 * sites.places
          AND length(start) > 1""").fetchall()}


def places_without_website(con, names: dict, type_ids: list[str], flags: str, params: list, min_confidence: float) -> list[dict]:
    """One entry per business that has no website of its own in the data; a social media or directory page is no website.

    Left out, because they probably do have a website: businesses whose name or phone number also appears on a place
    with a website, branches of brands, and names that repeat like those of a chain.
    """
    con.execute(f"""
        CREATE TEMP TABLE keyed AS
        SELECT *, domain <> '' AS has_site,
               list_distinct([array_to_string(string_split(name_key, ' ')[1:n], ' ') FOR n IN [1, 2, 3]]) AS starts
        FROM (SELECT places.*, coalesce(domain, CASE WHEN regexp_matches(host, ?) THEN host END, '') AS domain,
                     {NAME_KEY_SQL} AS name_key, {PHONE_KEY_SQL} AS phone_key
              FROM places LEFT JOIN sites USING (host))
        WHERE name_key <> ''""", [CHAIN_PAGE])
    brands = find_brands(con)
    rows = con.execute(f"""
        WITH shared AS (SELECT phone_key FROM keyed GROUP BY 1 HAVING count(DISTINCT name_key) > 3),  -- call centres
        chains AS (SELECT name_key FROM keyed GROUP BY 1 HAVING count(*) > 10)
        SELECT * FROM (
            SELECT name, websites, emails, socials, phones, street, locality, region, postcode, lon, lat, category, starts, name_key,
                   CASE WHEN phone_key IN (FROM shared) THEN '' ELSE phone_key END AS phone_key, country, searched,
                   {flags} AS flags, coalesce(confidence, 0) AS trust, id
            FROM keyed WHERE NOT has_site AND NOT training AND NOT regexp_matches(name_key, ?)
                         AND NOT (country = 'IN' AND regexp_matches(name_key, ?)))
        WHERE list_contains(flags, true) AND trust >= ?
          AND name_key NOT IN (SELECT name_key FROM keyed WHERE has_site UNION FROM chains)
          AND (phone_key = '' OR phone_key NOT IN (SELECT phone_key FROM keyed WHERE has_site))
        ORDER BY trust + CASE WHEN phone_key = '' THEN 0 ELSE 0.1 END DESC, id LIMIT {MATCHES}""",
                       [*params, PUBLIC_NAME, PUBLIC_NAME_INDIA, min_confidence])

    companies, seen = [], {}
    while len(companies) <= MAX_RESULTS and (chunk := rows.fetchmany(10_000)):
        for (name, websites, emails, socials, phones, street, locality, region, postcode, lon, lat, category, starts, name_key,
             phone_key, country, searched, on, trust, _id) in chunk:
            name, city = tidy(name), city_of(searched, locality, region, lon, lat)
            if city not in names or not name or company_site(websites) or not brands.isdisjoint(starts):
                continue
            phone = tidy(phones[0]) if phone_key else ""
            pages = [cleaned[0] for cleaned in map(clean_url, [*(websites or []), *(socials or [])]) if cleaned]
            links, email = profiles(pages), listed_email(emails)
            page = next((page for page in pages if not profile(page)), "")  # a directory, for example
            types = type_labels_of(type_ids, on, category)
            keys = [("name", name_key, tidy(postcode) or city)] + ([("phone", phone_key)] if phone_key else [])
            same = next((seen[key] for key in keys if key in seen), None)
            if same is None:
                same = {"company": name, "website": "", "domain": "", "phone": phone, "email": email, "links": links,
                        "types": types, "cities": [names[city]], "address": full_address(country, street, locality, region, postcode),
                        "near": town_of(country, locality, postcode), "page": page, "trust": trust}
                companies.append(same)
            else:  # the same business listed twice: only fill the gaps
                for detail, value in (("phone", phone), ("email", email), ("page", page)):
                    same[detail] = same[detail] or value
                same["links"] = {**links, **same["links"]}
                if type_ids != ["all"]:
                    same["types"] = [type_info(t)["label"] for t in type_ids if type_info(t)["label"] in same["types"] + types]
            for key in keys:
                seen.setdefault(key, same)
    return companies


def search(data_dir: Path, city_ids, type_ids, without_website=False, refresh=False, min_confidence=None,
           report=lambda **_: None) -> dict:
    city_ids, type_ids = check_cities(city_ids), check_types(type_ids)
    started = time.time()
    releases, notices = ensure_cities(data_dir, city_ids, refresh, report)
    report(stage="search", message="Finding matching companies")
    if min_confidence is None:
        min_confidence = MIN_CONFIDENCE[without_website]
    companies, too_many = query_companies(data_dir, city_ids, type_ids, without_website, min_confidence)
    thin = {c.country for c in map(places.cities().get, city_ids)} & places.THIN
    if thin:
        notices.append(f"The open map data for {' and '.join(sorted(map(places.country_name, thin)))} is thin, "
                       "so many businesses are missing here.")
    if too_many:
        notices.append(f"More than {MAX_RESULTS:,} companies match. These are the {MAX_RESULTS:,} that the map data is surest "
                       "about. Choose fewer cities or a narrower company type to see the others.")
    labels = [type_info(t)["label"] for t in type_ids]
    return {
        "status": "ok",
        "summary": summary(labels, city_ids, without_website),
        "without_website": without_website,
        "types": [t for t, _ in Counter(t for c in companies for t in c["types"]).most_common()] if type_ids == ["all"] else labels,
        "cities": list(places.short_names(city_ids).values()),
        "releases": releases,
        "notices": notices,
        "seconds": round(time.time() - started, 1),
        "count": len(companies),
        "companies": companies,
    }


# ------------------------------------------------------------- filter, sort and export

# "email", "links", "followers" and "site" can be missing: in results from before they existed, or before a check.
SORT_BY = {
    "company": lambda c: re.sub(r"^\W+", "", c["company"]) or c["company"],  # "#1 Salon" belongs with the numbers
    "website": lambda c: c["domain"],
    "phone": lambda c: c["phone"],
    "email": lambda c: c.get("email", ""),
    "instagram": lambda c: c.get("followers", {}).get("instagram", ""),
    "youtube": lambda c: c.get("followers", {}).get("youtube", ""),
    "type": lambda c: ", ".join(c["types"]),
    "city": lambda c: ", ".join(c["cities"]),
    "address": lambda c: c["address"],
}
CONTACTS = {
    "With email": lambda c: bool(c.get("email")),
    "With phone": lambda c: bool(c["phone"]),
    "With social media": lambda c: bool(c.get("links")),
}


def select_companies(companies: list[dict], city="", company_type="", contact="", site="", sort="company", descending=False) -> list[dict]:
    """The companies for one view. The table and the CSV both use this, so they always match."""
    value = SORT_BY[sort]

    def key(company: dict):
        found = value(company)
        return fold(found).lower() if isinstance(found, str) else found

    rows = [c for c in companies
            if (not city or city in c["cities"]) and (not company_type or company_type in c["types"])
            and (not contact or CONTACTS[contact](c)) and (not site or site in website.choices(c.get("site")))]
    filled = sorted((c for c in rows if value(c) != ""), key=key, reverse=descending)
    return filled + [c for c in rows if value(c) == ""]  # blanks always last


def safe_cell(value: str) -> str:
    """Spreadsheets run cells that start with these characters as formulas; a leading ' makes them plain text."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") else value


def google_link(company: dict) -> str:
    """Google's official address for looking something up on its map. Nothing is read from Google here."""
    near = company.get("near") or " ".join([company["cities"][0], *re.findall(r"\b\d{6}\b", company["address"])[-1:]])
    query = f"{company['company'][:150]}, {near}"
    return "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": query})


def write_csv(handle, companies: list[dict], without_website=False) -> None:
    columns = {
        "Company": lambda c: c["company"],
        "Website": lambda c: c["website"],
        "Phone": lambda c: c["phone"],
        "Email": lambda c: c.get("email", ""),
        "Type": lambda c: ", ".join(c["types"]),
        "City": lambda c: ", ".join(c["cities"]),
        "Address": lambda c: c["address"],
    }
    for network, label in NETWORKS.items():
        columns[label] = lambda c, network=network: c.get("links", {}).get(network, "")
        if network in SORT_BY:
            columns[f"{label} {website.FOLLOWERS[network]}"] = lambda c, network=network: str(SORT_BY[network](c))
    if without_website:
        del columns["Website"]
        columns.update({"Other page": lambda c: c["page"], "Look up on Google": google_link})
    else:
        columns.update({name: lambda c, name=name: website.report(c.get("site")).get(name, "") for name in website.REPORT})
    writer = csv.writer(handle)
    writer.writerow(columns)
    for c in companies:
        writer.writerow(safe_cell(cell(c)) for cell in columns.values())


# ------------------------------------------------------------------ background jobs

JOB_ID = re.compile(r"[a-f0-9]{32}")
_start_lock = threading.Lock()


def log(data_dir: Path, message: str) -> None:
    try:
        folder = data_dir / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "engine.log"
        if path.exists() and path.stat().st_size > 2_000_000:
            os.replace(path, folder / "engine.old.log")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    except OSError:
        pass


def jobs_folder(data_dir: Path) -> Path:
    folder = data_dir / "jobs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def job_path(data_dir: Path, job_id: str, ending: str = ".json") -> Path:
    if not JOB_ID.fullmatch(job_id):  # also keeps "../" out of the file name
        raise FinderError("Unknown search. Please search again.")
    return jobs_folder(data_dir) / (job_id + ending)


def read_json(path: Path) -> dict | None:
    for _ in range(10):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (PermissionError, ValueError):  # Windows: the file is being replaced at this very moment
            time.sleep(0.02)
    return None


def start_job(data_dir: Path, city_ids, type_ids, without_website=False, refresh=False) -> str:
    """Start a search in a process of its own and return its id. It goes on even if the web server restarts."""
    city_ids, type_ids = check_cities(city_ids), check_types(type_ids)
    job_id = secrets.token_hex(16)
    launch(data_dir, job_path(data_dir, job_id), "Starting the search", "company_finder.py",
           [f"--run-job={job_id}", "--cities=" + ",".join(city_ids), "--types=" + ",".join(type_ids)]
           + ["--no-website"] * without_website + ["--refresh"] * refresh)
    return job_id


def launch(data_dir: Path, path: Path, message: str, script: str, arguments: list[str]) -> None:
    """Start one of the scripts in this folder in a process of its own; it reports its progress in the file "path"."""
    try:
        with _start_lock:  # so that two requests at once cannot both take the last free place
            tidy_and_count_jobs(data_dir)
            now = time.time()
            write_json(path, {"state": "running", "stage": "start", "started": now, "updated": now, "message": message})
    except OSError as exc:
        log(data_dir, f"could not start a job: {exc}")
        raise FinderError("The data folder cannot be written to. Check its permissions and the free disk space "
                          "(see README.md).") from exc
    command = [sys.executable, "-X", "utf8", str(HERE / script), *arguments, f"--data-dir={data_dir}"]
    detach = {"start_new_session": True}
    if os.name == "nt":
        detach = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               close_fds=True, cwd=str(HERE), **detach)
    threading.Thread(target=process.wait, daemon=True).start()  # otherwise it stays behind as a zombie on Linux


def tidy_and_count_jobs(data_dir: Path) -> None:
    """Delete old jobs, and refuse a new one while too many are running."""
    now, running, results = time.time(), 0, []
    for path in jobs_folder(data_dir).glob("*.json"):
        if not re.fullmatch(r"[a-f0-9]{32}(\.result|\.check)?\.json", path.name):
            continue
        try:
            written = path.stat().st_mtime
            if now - written > JOB_KEEP_DAYS * 86400:
                path.unlink()
            elif path.name.endswith(".result.json"):
                results.append((written, path))
            else:
                job = json.loads(path.read_text(encoding="utf-8"))
                running += job["state"] == "running" and now - job["updated"] < STALE_AFTER
        except (OSError, ValueError, KeyError):
            continue
    for _, path in sorted(results, reverse=True)[JOBS_KEPT:]:
        with contextlib.suppress(OSError):
            path.unlink()
    for path in (data_dir / "tmp").glob("*"):  # left behind by searches that crashed
        with contextlib.suppress(OSError):
            if now - path.stat().st_mtime > 86400:
                shutil.rmtree(path)
    if running >= MAX_JOBS:
        raise FinderError("Other searches are still running. Please wait a moment and try again.")


def read_status(path: Path, stopped: str) -> dict | None:
    """The progress of a job, or None when there is no such job. "stopped" is the message for one that died."""
    def is_dead() -> bool:
        return job["state"] == "running" and time.time() - job["updated"] > STALE_AFTER

    job = read_json(path)
    if job is None:
        return None
    if is_dead():  # or the computer has just woken up from standby, and the job goes on in a moment
        time.sleep(2 * HEARTBEAT)
        job = read_json(path) or job
    if is_dead():
        job.update(state="error", message=stopped)
    job["elapsed"] = max(0, int(time.time() - job["started"]))
    return job


def job_status(data_dir: Path, job_id: str) -> dict:
    job = read_status(job_path(data_dir, job_id), "The search stopped unexpectedly. Please search again; cities that finished "
                                                  "downloading are saved.")
    if job is None:
        raise FinderError("This search is no longer available. Please search again.")
    return job


@lru_cache(maxsize=2)
def job_result(data_dir: Path, job_id: str) -> dict:
    """The full result of a finished job. It never changes, so the last few stay in memory. Do not modify it."""
    result = read_json(job_path(data_dir, job_id, ".result.json"))
    if result is None:
        raise FinderError("These results are no longer available. Please search again.")
    result.setdefault("without_website", False)  # missing in results from before version 2 of the saved data
    return result


def run_job(data_dir: Path, job_id: str, city_ids, type_ids, without_website=False, refresh=False) -> None:
    def work(report) -> dict:
        result = search(data_dir, city_ids, type_ids, without_website, refresh, report=report)
        write_json(job_path(data_dir, job_id, ".result.json"), result)
        return {"count": result["count"]}

    run_in_background(data_dir, job_path(data_dir, job_id), "The search", work)


def run_in_background(data_dir: Path, path: Path, name: str, work) -> None:
    """Run work(report) and write its progress into the file "path"; what it returns is part of the last report."""
    job = {"state": "running", "stage": "start", "message": f"{name} is starting", "started": time.time(), "updated": 0}
    mutex, finished = threading.Lock(), threading.Event()

    def report(**changes) -> None:
        with mutex:
            if finished.is_set():
                return
            job.update(changes, updated=time.time())
            if job["state"] != "running":
                finished.set()
            try:
                write_json(path, job)
            except OSError:
                log(data_dir, f"{path.name}: could not write progress")

    def heartbeat() -> None:
        while not finished.wait(HEARTBEAT):
            report()

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        report(**{"state": "done", "stage": "done", "message": "Finished", **work(report)})
    except FinderError as exc:
        log(data_dir, f"{path.name}: {exc}")
        report(state="error", message=str(exc))
    except Exception:
        log(data_dir, f"{path.name} crashed\n{traceback.format_exc()}")
        report(state="error", message=f"{name} stopped because of an unexpected problem. Details are in data/logs/engine.log.")


# --------------------------------------------------------------------- command line

def split_ids(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Find companies and their websites in Overture Maps data.")
    ap.add_argument("query", nargs="?", default="", help="request in plain English")
    ap.add_argument("--text", default="", help="same as the request above; safe for any text")
    ap.add_argument("--cities", default="", help="comma-separated city ids, instead of a request")
    ap.add_argument("--types", default="", help="comma-separated type ids, instead of a request")
    ap.add_argument("--no-website", action="store_true", help="find businesses that have no website")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--csv", default="", metavar="FILE", help="save the result as a CSV file")
    ap.add_argument("--parse", action="store_true", help="only show what the request means")
    ap.add_argument("--options", action="store_true", help="list the company types")
    ap.add_argument("--places", metavar="NAME", help="find cities, states and countries by the start of their name")
    ap.add_argument("--refresh", action="store_true", help="download the cities again")
    ap.add_argument("--min-confidence", type=float, help="0 to 1; normally 0.2, or 0.5 without a website")
    ap.add_argument("--data-dir", default=str(HERE.parent / "data"))
    ap.add_argument("--run-job", default="", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    data_dir = Path(args.data_dir).resolve()
    as_json = args.json or args.parse or args.options or args.places is not None
    try:
        cities, types = split_ids(args.cities), split_ids(args.types)
        if args.run_job:
            run_job(data_dir, args.run_job, cities, types, args.no_website, args.refresh)
            return 0
        if args.options:
            result = options()
        elif args.places is not None:
            result = places.suggest(args.places, 20)
        elif args.parse:
            result = parse_request(args.text or args.query)
        else:
            without_website = args.no_website
            if not cities and not types:
                understood = parse_request(args.text or args.query)
                if understood["questions"]:
                    raise FinderError(" ".join([*understood["notes"], *understood["questions"].values()]))
                cities = [c["id"] for c in understood["cities"]]
                types = [t["id"] for t in understood["types"]]
                without_website = without_website or understood["without_website"]
                for note in understood["notes"]:
                    print(note, file=sys.stderr)

            def report(message="", percent=None, **_):
                line = message + (f" ({percent}%)" if percent is not None else "")
                if line != getattr(report, "last", ""):
                    report.last = line
                    print(line, file=sys.stderr)

            result = search(data_dir, cities, types, without_website, args.refresh, args.min_confidence, report)
            for notice in result["notices"]:
                print(notice, file=sys.stderr)
    except FinderError as exc:
        if as_json:
            print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
        else:
            print(exc, file=sys.stderr)
        return 1

    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.csv:
        with open(args.csv, "w", encoding="utf-8-sig", newline="") as handle:
            write_csv(handle, result["companies"], result["without_website"])
        print(f"{result['count']} companies saved to {args.csv}")
    else:
        for c in result["companies"]:
            print(f"{c['company'][:44]:<46}{(c['domain'] or c['phone'])[:36]:<38}{', '.join(c['cities'])}")
        print(f"\n{result['summary']}: {result['count']} companies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
