"""The places that can be searched, and how requests name them.

Our own Indian cities and groups such as Delhi NCR come from cities.json, the rest of the world from world.json (made from
GeoNames). A country or state is far too large to download, so it stands for its biggest cities.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from words import fold, phrase_key, singular

HERE = Path(__file__).resolve().parent
HOME = "IN"             # cities in this country are shown without its name
BIGGEST = 10            # so many cities stand for a country or state
WELL_KNOWN = 80_000     # places of this size are recognised anywhere, smaller ones abroad only after "in", "near" and so on
UNCLEAR = 3             # ask which one is meant unless the largest place of that name is this many times larger
WORTH_OFFERING = 100    # do not offer a place of the same name that is this many times smaller
COUNTRIES_LISTED = 50   # in the empty place field, those with the most businesses
# Countries for which the map data has fewer than about one place per 1,000 people
THIN = frozenset("AF CD CF CG CI CM CN ET GH GN GW IR KP LR MG ML MR MW MZ NE NG RW SD SL SS SY TD TM TZ UG UZ YE".split())


class City(NamedTuple):
    id: str
    name: str
    country: str        # "US"
    region: str         # "US.TX", or "" when unknown
    label: str          # "Austin, Texas, USA"
    size: int           # from people and businesses, only for ranking
    places: int         # estimated number of places in the map data
    bbox: tuple         # west, south, east, north
    others: tuple       # other names
    own: bool           # from cities.json
    district: bool      # a part or suburb of a larger city


class Meaning(NamedTuple):
    """Something that a name can stand for."""
    kind: str           # "city", "group", "region" or "country"
    ref: str            # its id, for example "london-gb", "delhi-ncr", "US.TX" or "US"


@lru_cache(maxsize=None)
def config() -> dict:
    return json.loads((HERE / "cities.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def world() -> dict:
    return json.loads((HERE / "world.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def cities() -> dict[str, City]:
    known = {i: City(i, c["name"], HOME, c.get("state", ""), c["name"], c.get("size", 0), c.get("places", 0),
                     tuple(c["bbox"]), tuple(c["aliases"]), True, False) for i, c in config()["cities"].items()}
    countries = world()["countries"]
    for i, (name, country, region, part, size, places, bbox, others, *district) in world()["cities"].items():
        where = "" if country == HOME or name == countries[country][0] else countries[country][0]
        label = ", ".join(x for x in (name, part, where) if x)
        known.setdefault(i, City(i, name, country, f"{country}.{region}" if region else "", label, size, places,
                                 tuple(bbox), tuple(others), False, bool(district)))
    return known


def country_name(code: str) -> str:
    return world()["countries"][code][0]


# ------------------------------------------------------------------- what a name can mean

def is_own(meaning: Meaning) -> bool:
    return meaning.kind == "group" or (meaning.kind == "city" and cities()[meaning.ref].own)


def country_of(meaning: Meaning) -> str:
    if meaning.kind == "city":
        return cities()[meaning.ref].country
    return HOME if meaning.kind == "group" else meaning.ref.split(".")[0]


def covers(area: Meaning, meaning: Meaning) -> bool:
    """Does the country or region contain the other place?"""
    if area.kind == "country":
        return meaning != area and country_of(meaning) == area.ref
    return area.kind == "region" and meaning.kind == "city" and cities()[meaning.ref].region == area.ref


def same_area(a: City, b: City) -> bool:
    """Is the centre of one city inside the box of the other?"""
    def inside(x: City, y: City) -> bool:
        west, south, east, north = y.bbox
        return west <= (x.bbox[0] + x.bbox[2]) / 2 <= east and south <= (x.bbox[1] + x.bbox[3]) / 2 <= north
    return inside(a, b) or inside(b, a)


@lru_cache(maxsize=None)
def by_size() -> dict[str, list[City]]:
    """The cities of each country, the largest first."""
    found: dict[str, list[City]] = {}
    for city in sorted(cities().values(), key=lambda c: -c.size):
        found.setdefault(city.country, []).append(city)
    return found


@lru_cache(maxsize=2000)
def members(meaning: Meaning) -> tuple[str, ...]:
    """The ids of the cities that stand for this place."""
    if meaning.kind == "city":
        return (meaning.ref,)
    if meaning.kind == "group":
        return tuple(config()["groups"][meaning.ref]["cities"])
    chosen: list[City] = []
    for city in by_size().get(country_of(meaning), []):
        if city.district or (meaning.kind == "region" and city.region != meaning.ref):
            continue
        # Skip towns with hardly any data, and suburbs that the box of a larger city covers already
        if chosen and city.places * 100 < chosen[0].places or any(same_area(city, other) for other in chosen):
            continue
        chosen.append(city)
        if len(chosen) == BIGGEST:
            break
    return tuple(city.id for city in chosen)


def size_of(meaning: Meaning) -> int:
    return sum(cities()[c].size for c in members(meaning))


def label_of(meaning: Meaning) -> str:
    if meaning.kind == "city":
        return cities()[meaning.ref].label
    if meaning.kind == "group":
        return config()["groups"][meaning.ref]["name"]
    if meaning.kind == "country":
        name = country_name(meaning.ref)
    else:
        name, country = world()["regions"][meaning.ref][0], country_of(meaning)
        if any(m.kind == "city" and country_of(m) == country for m in index()[name_key(name)]):
            name += " State" if country == "US" else " region"  # not the city of the same name
        name += ", " + country_name(country)
    count = len(members(meaning))
    return f"{name} ({count} biggest cities)" if count > 1 else name


def name_of(meaning: Meaning) -> str:
    """The name alone: 'Springfield', 'Georgia'."""
    if meaning.kind == "city":
        return cities()[meaning.ref].name
    return label_of(meaning).split(" (")[0].split(",")[0]


def as_items(city_ids) -> list[dict]:
    """The form in which the page gets cities."""
    found = [cities()[c] for c in city_ids]
    return [{"id": c.id, "label": c.label, "country": country_name(c.country)} for c in found]


def as_option(meaning: Meaning) -> dict:
    return {"label": label_of(meaning), "cities": as_items(members(meaning))}


def summary_label(city_ids) -> str:
    """'Delhi NCR' when a whole group is chosen, 'Germany (10 cities)' for many cities, otherwise their names."""
    left, names = list(city_ids), []
    for group in config()["groups"].values():
        if set(group["cities"]) <= set(left):
            names.append(group["name"])
            left = [c for c in left if c not in group["cities"]]
    by_country: dict[str, list[City]] = {}
    for c in left:
        by_country.setdefault(cities()[c].country, []).append(cities()[c])
    for country, found in by_country.items():
        names += [f"{country_name(country)} ({len(found)} cities)"] if len(found) > 4 else [c.label for c in found]
    return ("; " if any("," in name for name in names) else ", ").join(names)


def short_names(city_ids) -> dict[str, str]:
    """City id -> the name shown in the results. The full label only when two of the cities share a name."""
    names = [cities()[c].name for c in city_ids]
    return {c: cities()[c].label if names.count(cities()[c].name) > 1 else cities()[c].name for c in city_ids}


# ----------------------------------------------------------------------- the known names

def name_key(name: str) -> tuple[str, ...]:
    if name.isascii() and name.replace(" ", "").isalnum():  # most names, and much faster
        return tuple(singular(word) for word in name.lower().split())
    return phrase_key(fold(name))


@lru_cache(maxsize=None)
def index() -> dict[tuple[str, ...], list[Meaning]]:
    """Every known name, as a tuple of words -> what it can mean."""
    found: dict[tuple[str, ...], list[Meaning]] = {}

    def add(meaning: Meaning, *names: str) -> None:
        for name in names:
            for key in {name_key(name), name_key(name.replace("'", ""))} - {()}:  # "Xi'an" and "Xian"
                if meaning not in found.setdefault(key, []):
                    found[key].append(meaning)

    for group_id, group in config()["groups"].items():
        add(Meaning("group", group_id), group["name"], *group["aliases"])
    for city in cities().values():
        add(Meaning("city", city.id), city.name, *city.others)
    for code, (name, others, _) in world()["regions"].items():
        if members(Meaning("region", code)):
            add(Meaning("region", code), name, *others)
    for code, (name, others) in world()["countries"].items():
        add(Meaning("country", code), name, *others)
    return found


@lru_cache(maxsize=None)
def abbreviations() -> dict[str, list[Meaning]]:
    """'tx' -> Texas. Only used for states."""
    found: dict[str, list[Meaning]] = {}
    for code, (_, _, short) in world()["regions"].items():
        if short:
            found.setdefault(short, []).append(Meaning("region", code))
    return found


@lru_cache(maxsize=None)
def ordinary() -> frozenset:
    """Names that are also everyday words, such as Nice, Reading and Mobile."""
    return frozenset(singular(word) for word in world()["ordinary"])


# -------------------------------------------------------------- finding places in a request

BEFORE = {singular(w) for w in "in at near nearby around from within inside across throughout outside".split()}
BETWEEN = {singular(w) for w in """the city state area region metro metropolitan greater central downtown north south east west
northern southern eastern western inner outer whole all entire of""".split()}
AFTER = {"city": "city", "state": "region", "province": "region", "region": "region", "area": "", "metro": "", "wide": "",
         "country": "country", "county": ""}
JOINING = {"and", "or", "plus"}
LANDMARKS = {singular(w) for w in """road rd street avenue ave lane marg chowk colony bridge airport station university college market
square mall park hospital hill beach circle gate sector phase block highway tower place marina
harbour harbor bay village""".split()}
SHORT_NAMES = {"uk", "usa", "uae", "ksa", "nyc"}            # recognised anywhere
AFTER_IN_ONLY = {"us", "la", "sf", "ny", "hk", "kl", "nz", "rio", "diu"}  # "restaurants in LA", but not "a la carte"
ALWAYS_ASK = {("georgia",), ("washington",)}


class Mention:
    def __init__(self, start: int, end: int, meanings: list[Meaning], sure: bool, key: tuple):
        self.start, self.end, self.meanings, self.sure, self.key = start, end, meanings, sure, key


class Reading(NamedTuple):
    cities: list        # ids
    choices: list       # names with several meanings: {"word", "chosen" (ids, or none when the user must choose), "options"}
    areas: list         # labels of countries and states that were replaced by their biggest cities
    used: set           # positions of the words that name places
    expected: set       # positions of words that were not recognised although a place should stand there
    leads: list         # (position after "in" or "near", start and end of the place that follows, the end of the text if none does)
    maybe: dict         # position -> (end, Meaning): names of small places in a spot where they may mean something else


def decide(meanings: list[Meaning], key: tuple) -> tuple[Meaning | None, list[Meaning]]:
    """The most likely meaning and the others worth offering. No meaning when the user has to choose."""
    unique: dict[str, Meaning] = {}
    for meaning in sorted(meanings, key=size_of, reverse=True):
        unique.setdefault(label_of(meaning), meaning)
    found = list(unique.values())
    own = [m for m in found if is_own(m)]
    if own:
        rest = [m for m in found if not is_own(m) and size_of(m) * UNCLEAR > size_of(own[0])
                and not any(covers(m, x) for x in own)]
        return own[0], rest[:4]
    main, others = list(found), []

    def drop(meaning: Meaning, offer: bool) -> None:
        if meaning in main:
            main.remove(meaning)
            if offer:
                others.append(meaning)

    for area in [m for m in found if m.kind in ("country", "region")]:
        for place in [m for m in found if m != area and m.kind != "country"]:
            share = size_of(place) / max(size_of(area), 1)
            if covers(area, place):
                if share >= 0.7:                             # Singapore, New York: nearly the same thing
                    drop(area, False)
                elif area.kind == "region" and share >= 0.25:
                    drop(area, True)
                else:                                        # Mexico: the country, not its capital
                    drop(place, True)
            elif area.kind == "region" and place.kind == "city" and country_of(place) == country_of(area) and key not in ALWAYS_ASK:
                drop(area, True)                             # Buenos Aires: the city, not the province next to it
    towns = [m for m in main if m.kind == "city"]
    for n, town in enumerate(towns):                         # "NYC" is New York, not Manhattan inside it
        if any(same_area(cities()[town.ref], cities()[larger.ref]) for larger in towns[:n]):
            drop(town, False)
    if len(main) > 1 and (key in ALWAYS_ASK or size_of(main[1]) * UNCLEAR > size_of(main[0])):
        return None, (main + others)[:6]
    return main[0], [m for m in main[1:] + others if size_of(m) * WORTH_OFFERING >= size_of(main[0])][:4]


def read(raw: list[str], after_comma: set[int], taken: set[int], type_length, stopwords) -> Reading:
    """Find the places in a request.

    raw: the words as typed. taken: positions that already mean something else. type_length(i): how many words the
    longest company type that starts at word i has.
    """
    names, short = index(), abbreviations()
    lower = [word.lower() for word in raw]
    words = [singular(fold(word)) for word in lower]
    longest = max(map(len, names))
    # Capital letters only help when not everything is written with them.
    plain = [word for word in raw if len(word) > 3 and word[:1].islower()]
    capital = [bool(plain) and i > 0 and word[:1].isupper() for i, word in enumerate(raw)]
    shouting = "".join(raw) == "".join(raw).upper()

    def phrases(start: int):
        for n in range(min(longest, len(words) - start), 0, -1):
            found = names.get(tuple(words[start:start + n]))
            if found and taken.isdisjoint(range(start, start + n)):
                yield n, found

    def narrowed(end: int, meanings: list[Meaning]) -> tuple[int, list[Meaning]] | None:
        """'Birmingham' followed by 'Alabama', 'AL' or 'in the UK': where these words end, and what is left."""
        start = end
        while start < len(words) and words[start] in ("in", "the") and start not in after_comma:
            start += 1
        if start >= len(words) or start in taken:
            return None
        for n, found in phrases(start):
            left = [m for m in meanings if any(covers(area, m) for area in found)]
            if left:
                return start + n, left
        if start == end and lower[start] in short and (lower[start] not in ("in", "or", "me") or raw[start].isupper() and not shouting):
            left = [m for m in meanings if any(covers(area, m) for area in short[lower[start]])]
            if left:
                return start + 1, left
        return None

    def well_known(key: tuple, meanings: list[Meaning], i: int) -> bool:
        if len(key) == 1 and (key[0] in ordinary() and not capital[i] or key[0] in AFTER_IN_ONLY and raw[i] != "US"):
            return False
        if len("".join(key)) < 4 and key[0] not in SHORT_NAMES | {"us"}:
            return False
        return any(m.kind == "country" or size_of(m) >= WELL_KNOWN or country_of(m) == HOME and len("".join(key)) > 4
                   for m in meanings)

    def mention_at(i: int, context: bool, listing: bool, maybe: dict) -> Mention | None:
        for n, found in phrases(i):
            key, end = tuple(words[i:i + n]), i + n
            if n == 1 and key[0] in BETWEEN:
                continue
            if any(map(is_own, found)):
                if type_length(i) <= n:
                    return Mention(i, end, found, True, key)
                continue
            if n == 1 and lower[i] in stopwords and not (context and lower[i] == "us"):
                continue
            if type_length(i) >= n and not (context and capital[i]):
                continue
            follows = end < len(words) and end not in after_comma and end not in taken
            if len("".join(key)) < 4 and key[0] not in SHORT_NAMES | AFTER_IN_ONLY and narrowed(end, found) is None and (
                    not capital[i] or follows and not type_length(end) and lower[end] not in stopwords):
                continue
            in_list = listing and (n > 1 or key[0] not in ordinary() or capital[i] or mentions[-1].key[0] in ordinary())
            if context or in_list:
                if follows and words[end] in LANDMARKS and not any(size_of(m) >= WELL_KNOWN for m in found):
                    continue  # "near Sohna Road" is no search in Sohna
                return Mention(i, end, found, True, key)
            if narrowed(end, found) and not (n == 1 and key[0] in ordinary() and lower[end] in ("in", "or", "me")):
                return Mention(i, end, found, True, key)
            if well_known(key, found, i):
                return Mention(i, end, found, False, key)
            if n > 1 or key[0] not in ordinary() or listing:
                maybe.setdefault(i, (end, max(found, key=size_of)))
        if context and lower[i] in short and raw[i].isupper() and not shouting and type_length(i) < 2:  # "in TX", "in CA"
            return Mention(i, i + 1, short[lower[i]], True, (lower[i],))
        return None

    mentions: list[Mention] = []
    maybe: dict = {}
    used: set[int] = set()
    expected: set[int] = set()
    leads: list[tuple[int, int, int]] = []
    context = listing = False
    before = 0            # where the words that lead to a place start: "in the greater London area"
    opened: int | None = None  # the same, but still valid after words that are no place: "in Connaught Place Delhi"
    i = 0
    while i < len(words):
        if i in taken:
            context = listing = False
            i += 1
            continue
        follows_place = bool(mentions) and mentions[-1].end == i
        if follows_place and i in after_comma:
            listing = True
        mention = mention_at(i, context, listing, maybe)
        if mention:
            while True:
                hint = AFTER.get(words[mention.end]) if mention.end < len(words) and mention.end not in after_comma else None
                if hint is not None and type_length(mention.end) < 2:
                    fitting = [m for m in mention.meanings if m.kind == hint]
                    mention.meanings, mention.end = fitting or mention.meanings, mention.end + 1
                    continue
                more = narrowed(mention.end, mention.meanings)
                if more is None:
                    break
                mention.end, mention.meanings, mention.sure = more[0], more[1], True
            if context:
                used.update(range(before, i))
            leads.append((opened if opened is not None else i, i, mention.end))
            opened = None
            mentions.append(mention)
            i, context, listing = mention.end, False, False
            continue
        if words[i] in BEFORE:
            context, listing, before = True, False, i + 1
            opened = before if opened is None else opened
        elif words[i] in JOINING and (follows_place or listing):
            listing = True
        elif words[i] not in BETWEEN:
            if (context or listing) and not type_length(i) and lower[i] not in stopwords:
                expected.add(i)
                if i + 1 < len(words) and i + 1 not in after_comma:  # the second half of "in san fransisco"
                    expected.add(i + 1)
            context = listing = False
        i += 1

    if opened is not None and mentions:
        leads.append((opened, len(words), len(words)))

    def joined(a: Mention, b: Mention) -> str:
        """How two neighbours in the request are connected: 'and', ',' or not at all."""
        between = words[a.end:b.start]
        return "," if not between and b.start in after_comma else "and" if between and set(between) <= JOINING else ""

    # Names without "in" only count when nothing better was found, or next to a sure one: "London and Delhi".
    if any(m.sure for m in mentions):
        for order in (mentions, mentions[::-1]):
            for a, b in zip(order, order[1:]):
                first, second = (a, b) if a.start < b.start else (b, a)
                if a.sure and joined(first, second):
                    b.sure = True
    # "in Kreuzberg Berlin" is a search in Kreuzberg. "in Salt Lake Kolkata" names a part of Kolkata that is not known here.
    for a, b in list(zip(mentions, mentions[1:])):
        if a.end == b.start and b.start not in after_comma and not any(map(is_own, a.meanings)):
            towns = [m for m in b.meanings if m.kind in ("city", "group") and (is_own(m) or size_of(m) >= WELL_KNOWN)]
            parts = [m for m in a.meanings if m.kind == "city" and any(same_area(cities()[m.ref], cities()[c])
                                                                      for town in towns for c in members(town))]
            if towns:
                mentions.remove(b if parts else a)
                if parts:
                    a.meanings, a.sure = parts, True
                    used.update(range(b.start, b.end))
                else:
                    start = next(lead[0] for lead in leads if lead[1] == a.start)
                    leads.append((start, b.start, b.end))
    # "UK companies in London": the country only says which London.
    for area in list(mentions):
        for other in mentions:
            if other is area or "and" in (joined(area, other), joined(other, area)):
                continue
            left = [m for m in other.meanings if any(covers(x, m) for x in area.meanings)]
            if left and area in mentions:
                other.meanings = left
                mentions = [m for m in mentions if m is not area]
                used.update(range(area.start, area.end))
    if any(m.sure for m in mentions):
        mentions = [m for m in mentions if m.sure]

    found_cities: list[str] = []
    choices, areas = [], []
    for mention in mentions:
        used.update(range(mention.start, mention.end))
        chosen, others = decide(mention.meanings, mention.key)
        ids = [c for c in members(chosen) if c not in found_cities] if chosen else []
        found_cities += ids
        if chosen and chosen.kind in ("country", "region") and len(members(chosen)) > 1:
            areas.append(label_of(chosen))
        if chosen and chosen.kind in ("country", "region"):  # "in toranto canada": that may be a misspelt city
            leads = [lead for lead in leads if lead[1] != mention.start]
        if others:
            choices.append({"word": min(map(name_of, [chosen] if chosen else others), key=len),
                            "chosen": label_of(chosen) if chosen else "", "cities": ids,
                            "options": [as_option(m) for m in others]})
    return Reading(found_cities, choices, areas, used, expected - used, leads, {k: v for k, v in maybe.items() if k not in used})


@lru_cache(maxsize=None)
def spellings() -> dict[str, tuple[int, Meaning]]:
    """Names of places that are large enough to be meant by a misspelt word -> (size, meaning)."""
    found: dict[str, tuple[int, Meaning]] = {}
    for key, meanings in index().items():
        best = max(meanings, key=lambda m: (is_own(m), size_of(m)))
        name = " ".join(key)
        if len(name) > 3 and (is_own(best) or best.kind == "country" or size_of(best) >= WELL_KNOWN / 4):
            found[name] = (size_of(best) * (10 if is_own(best) else 1), best)
    return found


def typing_errors(a: str, b: str) -> int:
    """How many letters are wrong, missing, extra or swapped with the next one."""
    before, last = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (x != y)))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                row[j] = min(row[j], before[j - 2] + 1)
        before, last = last, row
    return last[-1]


def similar(text: str) -> Meaning | None:
    """The known place that a misspelt name most likely stands for."""
    word = " ".join(singular(fold(w)) for w in text.lower().split())
    allowed = 2 if len(word) > 8 else 1 if len(word) > 3 else 0
    best = None
    for name, (size, meaning) in spellings().items():
        if name[0] not in word[:2] or abs(len(name) - len(word)) > allowed or (len(word) < 5 and not is_own(meaning)):
            continue
        errors = typing_errors(word, name)
        if errors <= allowed and (best is None or (errors, -size) < best[0]):
            best = (errors, -size), meaning
    return best[1] if best else None


# ------------------------------------------------------------------ type-ahead on the page

def plain(text: str) -> str:
    """'St. John's' -> 'st johns', 'Washington, D.C.' -> 'washington dc'."""
    text = fold(text).lower().replace("'", "").replace(".", "")
    return " ".join(text.replace("-", " ").replace(",", " ").split())


@lru_cache(maxsize=None)
def search_lines() -> dict[str, list[tuple[str, str, bool, int, Meaning]]]:
    """First letter -> (name, where it is, is it the main name, weight, meaning) for every known name."""
    lines: dict[str, list[tuple[str, str, bool, int, Meaning]]] = {}

    def add(meaning: Meaning, main: str, others, where: str, boost: float = 1) -> None:
        weight = int(size_of(meaning) * boost * (5 if country_of(meaning) == HOME else 1))
        names = {plain(name): False for name in others}
        names[plain(main)] = True
        for name, is_main in list(names.items()):
            for a, b in (("saint ", "st "), ("st ", "saint ")):
                if name.startswith(a):
                    names[b + name[len(a):]] = is_main or names.get(b + name[len(a):], False)
        for name, is_main in names.items():
            if name:
                lines.setdefault(name[0], []).append((name, where, is_main, weight, meaning))

    countries = {code: plain(" ".join([name, *others])) for code, (name, others) in world()["countries"].items()}
    regions = {code: plain(f"{name} {short}") for code, (name, _, short) in world()["regions"].items()}
    for group_id, group in config()["groups"].items():
        add(Meaning("group", group_id), group["name"], group["aliases"], " " + countries[HOME])
    for code, (name, others) in world()["countries"].items():
        add(Meaning("country", code), name, others, "", 1.5)
    for code, (name, others, short) in world()["regions"].items():
        if len(members(Meaning("region", code))) > 1:
            add(Meaning("region", code), name, others, f" {short} {countries[code.split('.')[0]]}", 0.5)  # rather the city New York
    for city in cities().values():
        add(Meaning("city", city.id), city.name, city.others, f" {regions.get(city.region, '')} {countries[city.country]}",
            0.2 if city.district else 1)
    return lines


def fit(typed: str, name: str, where: str, is_main: bool) -> float:
    """How well a name fits what was typed: the whole name, its start, or its first word and where it is."""
    if name.startswith(typed):
        return (100 if is_main else 20) if name == typed else (1 if is_main else 0.05)
    if typed.startswith(name + " ") and all(" " + word in where for word in typed[len(name):].split()):
        return 100 if is_main else 20      # "birmingham al"
    first, *rest = typed.split(" ")
    if rest and name.startswith(first + " ") and all(" " + word in name + where for word in rest):
        return 0.01                        # "rio brazil"
    return 0


def most_businesses() -> list[Meaning]:
    """The countries with the most businesses in their biggest cities."""
    countries = [Meaning("country", code) for code in world()["countries"]]
    return sorted(countries, key=lambda m: -sum(cities()[c].places for c in members(m)))[:COUNTRIES_LISTED]


def suggest(text: str, limit: int = 8) -> list[dict]:
    """Places for what has been typed so far: 'birm' or 'birmingham al'. Our groups and the main countries for no text."""
    typed = plain(text)
    if not typed:
        return [as_option(m) for m in [Meaning("group", group) for group in config()["groups"]] + most_businesses()]
    best: dict[Meaning, float] = {}
    for name, where, is_main, weight, meaning in search_lines().get(typed[0], []):
        score = fit(typed, name, where, is_main) * weight
        if score > best.get(meaning, 0):
            best[meaning] = score
    found: dict[str, Meaning] = {}
    for meaning in sorted(best, key=best.get, reverse=True):
        found.setdefault(label_of(meaning), meaning)
        if len(found) == limit:
            break
    return [as_option(m) for m in found.values()]
