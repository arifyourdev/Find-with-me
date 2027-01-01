"""Follower numbers, from the official interfaces of YouTube and Instagram. Each needs a free key of the user's own.

The keys are kept in data/keys.txt. They are sent to YouTube and Instagram only, and never shown, logged or exported.
"""
from __future__ import annotations

import contextlib
import json
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit

YOUTUBE = "https://www.googleapis.com/youtube/v3/channels"
INSTAGRAM = "https://graph.facebook.com/v27.0/"
KEY_NAMES = {"YOUTUBE_KEY": "youtube", "INSTAGRAM_TOKEN": "instagram"}
KEY_FILE = """\
# Your own free keys for the follower numbers. Paste each key right after the "=" sign and save this file.
# How to get them: see "Follower numbers" in README.md. Keep this file private.

YOUTUBE_KEY=
INSTAGRAM_TOKEN=
"""


class Refused(Exception):
    """No more numbers can be read now. The text tells the user why."""


def keys(data_dir: Path) -> dict[str, str]:
    """The keys that are filled in, such as {"youtube": "AIza..."}. The file for them is made when it is missing."""
    path = data_dir / "keys.txt"
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        with contextlib.suppress(OSError):
            path.write_text(KEY_FILE, encoding="utf-8")
            path.chmod(0o600)  # on Linux: for nobody else
        return {}
    except (OSError, ValueError):
        return {}
    pairs = ((name.strip(), value.strip().strip("\"'")) for name, _, value in (line.partition("=") for line in lines))
    return {KEY_NAMES[name]: value for name, value in pairs if name in KEY_NAMES and re.fullmatch(r"[!-~]{10,2000}", value)}


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # a key must never travel on to another address


def ask(url: str, header: dict, name: str):
    """(status, answer, headers) of one request."""
    request = urllib.request.Request(url, headers={"User-Agent": "follower-check/1.0", "Accept": "application/json", **header})
    try:
        try:
            with urllib.request.build_opener(NoRedirects).open(request, timeout=20) as answer:
                return answer.status, json.loads(answer.read(2_000_000)), answer.headers
        except urllib.error.HTTPError as answer:
            with answer:
                return answer.code, json.loads(answer.read(2_000_000)), answer.headers
    except (OSError, ValueError) as exc:
        raise Refused(f"{name} could not be reached. Please try again later.") from exc


def shortened(message) -> str:
    return re.sub(r"\s+", " ", str(message or "no reason given"))[:200]


# ---------------------------------------------------------------------------------- YouTube

def youtube_filter(address: str) -> tuple[str, str] | None:
    """How YouTube finds this channel: by its id, its @handle or its old user name. It offers no way for other addresses."""
    path = unquote(urlsplit(address).path).strip("/").split("/")
    if path[0].startswith("@"):
        return "forHandle", path[0]
    return ({"channel": "id", "user": "forUsername"}[path[0]], path[1]) if path[0] in ("channel", "user") else None


def youtube_channels(key: str, **wanted) -> list[dict]:
    status, answer, _ = ask(YOUTUBE + "?" + urlencode({"part": "statistics", "maxResults": 50, **wanted}), {"X-Goog-Api-Key": key}, "YouTube")
    if status == 200:
        return answer.get("items") or []
    error = answer.get("error") or {}
    reasons = {str(item.get("reason")) for item in [*(error.get("errors") or []), *(error.get("details") or [])]}
    if "channelNotFound" in reasons:
        return []
    if reasons & {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "RATE_LIMIT_EXCEEDED"}:
        raise Refused("YouTube's free look-ups for today are used up. They start again at midnight Pacific Time.")
    if reasons & {"API_KEY_INVALID", "keyInvalid", "keyExpired"}:
        raise Refused("YouTube did not accept the key in data/keys.txt. Please check that it was copied completely.")
    if reasons & {"SERVICE_DISABLED", "accessNotConfigured"}:
        raise Refused("The YouTube key is not ready yet: switch on \"YouTube Data API v3\" in the Google Cloud console (see README.md).")
    if any("BLOCKED" in reason for reason in reasons):
        raise Refused("The restrictions of the YouTube key do not allow this use: allow \"YouTube Data API v3\", and set the "
                      "application restrictions to \"None\" (see README.md).")
    raise Refused(f"YouTube answered with an error: {shortened(error.get('message'))}")


def subscribers(channels: list[dict]) -> int | None:
    numbers = channels[0].get("statistics", {}) if channels else {}
    return int(numbers["subscriberCount"]) if "subscriberCount" in numbers and not numbers.get("hiddenSubscriberCount") else None


def youtube(addresses: list[str], key: str, found: dict) -> None:
    """Fill found[address] with the number of subscribers, or None when it is hidden or there is no such channel."""
    ids, names = {}, []
    for address in addresses:
        kind, name = youtube_filter(address)
        if kind == "id":
            ids[name] = address
        else:
            names.append((address, kind, name))
    for start in range(0, len(ids), 50):
        group = list(ids)[start:start + 50]
        channels = {channel.get("id"): channel for channel in youtube_channels(key, id=",".join(group))}
        found.update({ids[name]: subscribers([channels[name]] if name in channels else []) for name in group})

    def one(item) -> None:
        address, kind, name = item
        found[address] = subscribers(youtube_channels(key, **{kind: name}))

    with ThreadPoolExecutor(5) as pool:
        for start in range(0, len(names), 5):  # in small steps, so that an error ends it early
            list(pool.map(one, names[start:start + 5]))


# -------------------------------------------------------------------------------- Instagram

LIMIT_REACHED = "Instagram allows about 200 look-ups per hour, and they are used up. Please check the rest in an hour."
EXPIRED = "Instagram did not accept the key in data/keys.txt. It may have expired; README.md explains how to make a new one."


def graph(path: str, token: str, **wanted) -> dict:
    status, answer, headers = ask(INSTAGRAM + path + "?" + urlencode(wanted), {"Authorization": f"Bearer {token}"}, "Instagram")
    error = answer.get("error") or {}
    code = error.get("code")
    if status == 200 and not error:
        with contextlib.suppress(ValueError, TypeError, AttributeError):
            used = max(json.loads(headers.get("X-App-Usage") or "{}").values(), default=0)
            answer["nearly_used_up"] = used >= 95  # percent of what is allowed in an hour
        return answer
    if code == 110 or error.get("error_subcode") == 2207013:
        return {}  # no such account, or a private person's, which Instagram does not show
    if status == 429 or code in (4, 17, 32, 613, 80002):
        raise Refused(LIMIT_REACHED)
    if code in (102, 104, 190):
        raise Refused(EXPIRED)
    if code == 10 or 200 <= (code or 0) < 300:
        raise Refused("The Instagram key lacks a permission. README.md lists the ones that it needs.")
    raise Refused(f"Instagram answered with an error: {shortened(error.get('message'))}")


def own_account(token: str) -> str:
    """The id of the user's own Instagram account. Instagram only answers questions about others through it.

    Keys from Meta's "Unified login" list the account itself, those from "Facebook login" the Facebook page it belongs to.
    """
    problem = None
    for path, fields in (("me/assigned_instagram_accounts", "id"), ("me/accounts", "instagram_business_account")):
        try:
            for item in graph(path, token, fields=fields, limit=100).get("data") or []:
                account = str((item.get("instagram_business_account") or {}).get("id", "") if path == "me/accounts" else item.get("id", ""))
                if re.fullmatch(r"\d+", account):
                    return account
        except Refused as exc:
            if str(exc) in (EXPIRED, LIMIT_REACHED):
                raise
            problem = exc  # the other kind of key
    raise problem or Refused("The Instagram key works, but it is not connected to an Instagram business or creator account (see README.md).")


def instagram(addresses: list[str], token: str, found: dict) -> None:
    """Fill found[address] with the number of followers, or None when Instagram does not show it."""
    account = own_account(token)

    def one(address: str) -> bool:
        name = urlsplit(address).path.strip("/")
        answer = graph(account, token, fields=f"business_discovery.username({name}){{followers_count}}")
        found[address] = (answer.get("business_discovery") or {}).get("followers_count")
        return answer.get("nearly_used_up", False)

    with ThreadPoolExecutor(5) as pool:
        for start in range(0, len(addresses), 5):
            if any(list(pool.map(one, addresses[start:start + 5]))) and start + 5 < len(addresses):
                raise Refused(LIMIT_REACHED)


# ------------------------------------------------------------------------------------- both

LOOK_UP = {"youtube": youtube, "instagram": instagram}


def can_look_up(network: str, address: str) -> bool:
    return network == "instagram" or (network == "youtube" and youtube_filter(address) is not None)
