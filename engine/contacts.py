"""Recognises email addresses and social media profiles, in the map data and on websites."""
from __future__ import annotations

import difflib
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent

# ------------------------------------------------------------------------- email addresses

BEFORE_AT = re.compile(r"[a-z0-9_][a-z0-9._+-]{0,63}$")
AFTER_AT = re.compile(r"((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){1,5})([a-z]{2,24})(?![a-z0-9@-])")

# Addresses that are examples, belong to the makers of websites, or are read by nobody
NO_MAIL_DOMAIN = re.compile(r"(^|\.)(example|exemple|exemplo|ejemplo|esempio|beispiel|(get)?sentry|wixpress|wix|godaddy|secureserver"
                            r"|wordpress|squarespace|shopify|schema|w3|domain|(your|my)-?(domain|site|website|company|e?mail)"
                            r"|your-?(brand|business|name|store|shop)[a-z]*|email|website|sitename|company(name)?|test|sample"
                            r"|placeholder|address|businessname|doe)\.[a-z.]+$")
NO_MAIL_NAME = re.compile(r"^(no-?reply|do-?not-?reply|mailer-daemon|postmaster|abuse|(your|my)[._-]?(name|e?mail|id)|user(name)?"
                          r"|e?mail[._-]?(address|id)|first[._-]?(name)?[._-]?last[._-]?(name)?|john[._-]?(doe|smith)|jane[._-]?doe"
                          r"|example|[0-9a-f]{20,})$")
# Most useful first: addresses that answer customers, all others, and those for job seekers, lawyers and the press
FOR_CUSTOMERS = re.compile(r"^(info|contact|hello|hi|sales|enquir|inquir|office|mail|admin|support|help|care|customer|service|booking"
                           r"|reservation|appointment|reception|team|ask|connect|business|kontakt|contacto|contato|ventas|vendas)")
FOR_OTHERS = re.compile(r"^(hr|jobs?|careers?|recruit|resumes?|cv|privacy|dpo|gdpr|legal|compliance|press|media|webmaster|billing"
                        r"|accounts?|invoice|security|complaints?|grievance|unsubscribe|datenschutz|bewerbung)")
FREE_MAIL = re.compile(r"^(gmail|googlemail|yahoo|ymail|rocketmail|hotmail|outlook|live|msn|icloud|me|mac|aol|rediffmail|rediff"
                       r"|proton|protonmail|gmx|web|mail|email|yandex|zoho|zohomail|qq|163|126|naver|daum|hanmail|t-online|btinternet"
                       r"|btconnect|sky|libero|virgilio|orange|wanadoo|free|laposte|uol|bol|terra|comcast|sbcglobal|att|verizon|eim"
                       r"|emirates|bigpond|optusnet|shaw|sympatico)\.[a-z.]+$")


@lru_cache(maxsize=None)
def endings() -> frozenset:
    """Everything a domain can end with: com, in, online ..."""
    lines = (HERE / "public_suffix_list.dat").read_text(encoding="utf-8").splitlines()
    last = (line.strip().rsplit(".")[-1] for line in lines if not line.startswith("//"))
    return frozenset(name for name in last if name.isascii() and name.isalpha())


@lru_cache(maxsize=10_000)
def misspelt(host: str) -> bool:
    """True for gamil.com or gmail.con: mail to such addresses reaches nobody, or strangers."""
    name = host.split(".")[0]
    if name == "gmail":
        return host != "gmail.com"
    return 4 <= len(name) <= 8 and not FREE_MAIL.match(host) and any(
        name[0] == known[0] and difflib.SequenceMatcher(None, name, known).ratio() >= 0.8
        for known in ("gmail", "hotmail", "yahoo", "outlook"))


def emails_in(text: str) -> list[str]:
    """The email addresses in a text, in their order, each once. Addresses that are examples and the like are left out."""
    text, found, at = text.lower(), {}, -1
    while (at := text.find("@", at + 1)) >= 0:
        name, domain = BEFORE_AT.search(text[max(0, at - 64):at]), AFTER_AT.match(text, at + 1, at + 200)
        if not name or not domain or domain[2] not in endings():
            continue
        name, domain = name[0].strip("."), domain[0]
        if name and ".." not in name and not NO_MAIL_NAME.match(name) and not NO_MAIL_DOMAIN.search(domain) and not misspelt(domain):
            found[f"{name}@{domain}"] = None
    return list(found)


def is_own(address: str, domain: str) -> bool:
    """Whether this is an address on the company's own domain; info@acme.in also fits to acme.com."""
    host = address.partition("@")[2]
    return bool(domain) and (host == domain or host.endswith("." + domain) or host.split(".")[0] == domain.split(".")[0])


def is_free(address: str) -> bool:
    return bool(FREE_MAIL.match(address.partition("@")[2]))


def best_email(addresses, domain: str = "") -> str:
    """The address that most probably reaches the company with this domain. Equally good ones keep their order."""
    return min(addresses, default="", key=lambda address: (
        bool(FOR_OTHERS.match(address)), 0 if is_own(address, domain) else 1 if is_free(address) else 2,
        not FOR_CUSTOMERS.match(address)))


# ---------------------------------------------------------------------------- social media

NETWORKS = {"instagram": "Instagram", "facebook": "Facebook", "youtube": "YouTube", "linkedin": "LinkedIn", "x": "X", "tiktok": "TikTok"}
HOST = re.compile(r"^(?:(?:www|m|mobile|web|touch|mbasic|[a-z]{2}|[a-z]{2}-[a-z]{2})\.)?"
                  r"(facebook|fb|instagram|youtube|linkedin|twitter|x|tiktok)\.com$")
LINK = re.compile(r"//(?:[a-z-]{1,8}\.)?(?:facebook|fb|instagram|youtube|linkedin|twitter|x|tiktok)\.com/"
                  r"[^\s\"'<>()\\]{1,300}", re.I)
# First words of addresses that are no profile, names used as examples, and the accounts of those who make websites
NO_NAME = frozenset("""
    about accounts ads api apps business careers channel community dashboard developer developers dialog direct embed events explore
    feed feeds gaming gp groups hashtag help home i iframe_api intent jobs js l legal live login logout media messages mobile notes
    notifications o oembed p permalink photo photos plugins player_api playlist policies policy premium privacy reel reels results s
    search settings share sharer shorts signup stories story subscription_center terms tos tr trending tv v video videos watch web
    widgets your
    example examples account handle name page profile user username username_here yourchannel yourcompany yourhandle yourname yourpage
    yourprofile yourusername your_username youraccount
    avada bootstrap colorlib drupal elegantthemes elementor envato facebook facebookapp getbootstrap godaddy google hostinger html5up
    instagram joomla linkedin meta rockettheme shopify squarespace templatemonster themeforest tiktok twitter webflow weebly wix
    wix-com wixstudio wordpress wordpressdotcom x youtube
""".split())
WORD = re.compile(r"[\w.\-\u0080-\U0010ffff]{1,100}")


def profile(url: str) -> tuple[str, str] | None:
    """(network, address) when this is the address of somebody's profile, such as ("x", "https://x.com/name").

    Posts, share buttons and the like are no profiles. Of LinkedIn only the pages of companies count.
    """
    try:
        parts = urlsplit(url if "//" in url else "//" + url)
        host = HOST.match((parts.hostname or "").lower())
    except ValueError:
        return None
    path = [part for part in unquote(re.split(r"[&;,]", parts.path)[0]).split("/") if part]
    if not host or not path:
        return None
    network = {"fb": "facebook", "twitter": "x"}.get(host[1], host[1])
    if network == "instagram" and path[0] == "_u":
        del path[0]
    first, second = [*path, "", ""][:2]

    if network == "facebook":
        if first in ("pages", "people", "p") or not first.isascii():
            number = re.findall(r"\d{8,}", "/".join(path))  # .../pages/Some-Name/123456789
            return (network, f"https://www.facebook.com/{number[-1]}") if number else None
        if first == "profile.php":
            number = parse_qs(parts.query).get("id", [""])[0]
            return (network, f"https://www.facebook.com/profile.php?id={number}") if re.fullmatch(r"\d{5,20}", number) else None
        name = second if first == "pg" else first
        good = re.fullmatch(r"(?!\d{1,7}$)[A-Za-z0-9.\-]{3,100}(?<!\.php)", name)  # facebook.com/2008/fbml is no profile
        address = f"https://www.facebook.com/{name}"
    elif network == "instagram":
        name = first.lstrip("@").lower()
        good, address = re.fullmatch(r"[a-z0-9_.]{2,30}", name), f"https://www.instagram.com/{name}/"
    elif network == "youtube":
        if first in ("channel", "user", "c"):
            name = second
            good = re.fullmatch(r"UC[\w-]{22}", name, re.A) if first == "channel" else WORD.fullmatch(name)
            address = f"https://www.youtube.com/{first}/{quote(name)}"
        else:  # a handle such as @name, or an old short address
            name = first.lstrip("@")
            good, address = WORD.fullmatch(name) and "." not in name[-5:], f"https://www.youtube.com/{quote(first, safe='@')}"
    elif network == "linkedin":
        name = second
        good, address = first in ("company", "school", "showcase") and name, f"https://www.linkedin.com/{first}/{quote(name)}"
    elif network == "x":
        name = first.lstrip("@")
        good, address = re.fullmatch(r"[A-Za-z0-9_]{1,15}", name), f"https://x.com/{name}"
    else:
        name = first[1:]
        good, address = re.fullmatch(r"@[\w.]{2,24}", first, re.A), f"https://www.tiktok.com/@{name.lower()}"
    return (network, address) if good and name.lower() not in NO_NAME else None


def profiles(urls) -> dict[str, str]:
    """One profile per network: the one that is named most often, and among equals the first."""
    count, addresses = Counter(), {}
    for url in urls:
        if found := profile(url):
            network, address = found
            count[network, address.lower()] += 1
            addresses.setdefault((network, address.lower()), address)
    best: dict[str, str] = {}
    for (network, key), _ in count.most_common():  # equal counts keep their order
        best.setdefault(network, addresses[network, key])
    return {network: best[network] for network in NETWORKS if network in best}


def profiles_in(text: str) -> dict[str, str]:
    return profiles(match[0] for match in LINK.finditer(text))
