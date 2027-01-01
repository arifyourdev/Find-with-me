"""Opens a company's website once, like a visitor does, and notes what its homepage says.

Nothing here is trusted: the addresses come from open data, and the pages from strangers. So only public internet addresses
are contacted, every page is limited in size and time, and what a page says is searched but never run.
"""
from __future__ import annotations

import ctypes
import http.client
import ipaddress
import os
import re
import socket
import ssl
import time
import zlib
from collections import Counter
from functools import lru_cache
from typing import NamedTuple
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from contacts import best_email, emails_in, is_free, is_own, profile, profiles_in

NAME = "website-check"  # what the websites see, and what a robots.txt can name
AGENT = f"Mozilla/5.0 (compatible; {NAME}/1.0)"
PAGE_LIMIT = 1_500_000  # bytes of one page
CONNECT = 6             # seconds to wait for a connection
PATIENCE = 10           # seconds to wait for an answer
TOTAL = 25              # seconds for everything on one website


class Problem(Exception):
    """Why a page could not be read.

    gone: the address no longer exists    silent: no usable answer
    refused: closed to programs           moved: only forwards to a social media or directory page, which is not opened
    """

    def __init__(self, state: str, url: str = "", connected: bool = True):
        super().__init__(state)
        self.state, self.url, self.connected = state, url, connected


class Page(NamedTuple):
    url: str
    status: int
    headers: http.client.HTTPMessage
    text: str


# ------------------------------------------------------------------------------ connecting

def is_public(address) -> bool:
    """False for addresses inside one's own network, which a strange address in the data must never lead to."""
    if address.version == 6 and (address in ipaddress.ip_network("64:ff9b::/96") or address.sixtofour or address.teredo):
        return False  # these can hold any other address
    return address.is_global and not address.is_multicast


def no_such_name(host: str, error: int) -> bool:
    """Whether a look-up failed because this name does not exist, or has no address. If not, the name server had a problem."""
    if os.name != "nt":
        return error in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME))
    # Windows mixes the two up, for example while it has no connection. This asks the name server itself and gets its exact answer.
    found, dns = ctypes.c_void_p(), ctypes.WinDLL("dnsapi")
    bypass_cache, treat_as_fqdn = 0x8, 0x1000
    code = dns.DnsQuery_W(ctypes.c_wchar_p(host), 1, bypass_cache | treat_as_fqdn, None, ctypes.byref(found), None)
    if found:
        dns.DnsRecordListFree(found, 1)
    return code in (9003, 9501)  # no such name, no address


def public_address(host: str) -> str:
    try:
        # With a dot at the end a name is complete. Otherwise some networks would try "name.their-own-domain" as well.
        found = {ipaddress.ip_address(item[4][0].split("%")[0]) for item in socket.getaddrinfo(host + ".", None, type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise Problem("gone" if no_such_name(host, exc.errno) else "silent", connected=False) from exc
    except (OSError, ValueError) as exc:
        raise Problem("silent", connected=False) from exc
    public = sorted((address for address in found if is_public(address)), key=lambda address: (address.version, address))
    if not public:
        raise Problem("silent", connected=False)
    return str(public[0])


@lru_cache(maxsize=None)
def security(strict: bool) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not strict:  # for reading a page although something is wrong with its certificate; nothing secret is ever sent
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        context.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 4)
        context.set_ciphers("ALL:@SECLEVEL=0")
    return context


# Certificates that every browser warns about: out of date, made by the website itself, or for another name. Other errors can
# also come from this computer, for example when it does not know a new issuer yet.
BAD_CERTIFICATE = {10, 18, 62}


class Visit:
    """Everything that is requested from one website."""

    def __init__(self, clean):
        """clean(url) gives the address in a safe form, or None when it must not be opened."""
        self.clean, self.until = clean, time.monotonic() + TOTAL
        self.bad_certificate, self.rules, self.addresses = False, {}, {}

    def address(self, host: str) -> str:
        """Every name is looked up only once, because a broken name server can take long to fail."""
        if host not in self.addresses:
            try:
                self.addresses[host] = public_address(host)
            except Problem as problem:
                self.addresses[host] = problem
        if isinstance(self.addresses[host], Problem):
            raise self.addresses[host]
        return self.addresses[host]

    def patience(self, seconds: float) -> float:
        left = self.until - time.monotonic()
        if left <= 0:
            raise Problem("silent")
        return min(seconds, left)

    def connect(self, secure: bool, address: str, host: str, port: int, strict: bool) -> socket.socket:
        try:
            sock = socket.create_connection((address, port), timeout=self.patience(CONNECT))
        except OSError as exc:
            raise Problem("silent", connected=False) from exc
        try:
            sock.settimeout(self.patience(PATIENCE))
            return security(strict).wrap_socket(sock, server_hostname=host) if secure else sock
        except BaseException:
            sock.close()
            raise

    def request(self, url: str, limit: int) -> Page:
        """One page. Redirects are not followed."""
        parts = urlsplit(url)
        secure, host = parts.scheme == "https", parts.hostname
        port = parts.port or (443 if secure else 80)
        if port < 1024 and port not in (80, 443):
            raise Problem("refused")  # no website, but for example a mail server
        address = self.address(host)
        try:
            try:
                sock = self.connect(secure, address, host, port, strict=True)
            except ssl.SSLError as exc:
                sock = self.connect(secure, address, host, port, strict=False)
                self.bad_certificate |= getattr(exc, "verify_code", 0) in BAD_CERTIFICATE
            with sock:
                connection = http.client.HTTPConnection(host, port)
                connection.sock = sock
                target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~") + ("?" + quote(parts.query, safe="/%:@!$&'()*+,;=~?")
                                                                              if parts.query else "")
                connection.request("GET", target, headers={
                    "Host": parts.netloc, "User-Agent": AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.5",
                    "Accept-Language": "en,*;q=0.5", "Accept-Encoding": "gzip", "Connection": "close"})
                answer = connection.getresponse()
                return Page(url, answer.status, answer.headers, self.read(answer, limit))
        except ConnectionError as exc:  # it took the request and hung up, as some do when a program asks
            raise Problem("refused") from exc
        except (OSError, http.client.HTTPException, zlib.error, ValueError) as exc:
            raise Problem("silent") from exc

    def read(self, answer: http.client.HTTPResponse, limit: int) -> str:
        if not re.search("html|text|^$", answer.headers.get("Content-Type", "").lower()):
            return ""
        unzip = zlib.decompressobj(47) if "gzip" in answer.headers.get("Content-Encoding", "").lower() else None
        body = b""
        try:
            while len(body) < limit and time.monotonic() < self.until and (chunk := answer.read1(65536)):
                body += unzip.decompress(chunk, limit - len(body)) if unzip else chunk
        except (OSError, http.client.HTTPException, zlib.error):
            if not body:
                raise
        return body[:limit].decode("utf-8", "replace")

    def open(self, url: str, limit: int = PAGE_LIMIT) -> Page:
        """A page, after following its redirects."""
        for _ in range(8):
            page = self.request(url, limit)
            target = page.headers.get("Location") if page.status in (301, 302, 303, 307, 308) else forward_in(page.text)
            if not target:
                return page
            try:
                target = urljoin(url, target.strip())
            except ValueError:
                raise Problem("silent") from None
            url = self.clean(target)
            if not url:
                raise Problem("moved", target)
        raise Problem("refused")  # goes round in circles, often because it wants cookies

    def welcome(self, url: str) -> bool:
        """Whether the website's robots.txt allows programs to open this page."""
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
        if origin not in self.rules:
            self.rules[origin] = rules = RobotFileParser()
            try:
                page = self.open(origin + "/robots.txt", 200_000)
                lines = page.text.splitlines() if page.status == 200 and "<html" not in page.text[:1000].lower() else []
            except Problem as problem:
                if not problem.connected:
                    raise
                lines = []
            rules.parse(lines)
        return self.rules[origin].can_fetch(NAME, url)

    def home(self, url: str) -> Page:
        """The page at this address, or at the same address written with or without www, http or https."""
        parts = urlsplit(url)
        other_name = parts.netloc[4:] if parts.netloc.startswith("www.") else "www." + parts.netloc
        other_way = "http" if parts.scheme == "https" else "https"
        tries = {"gone": parts._replace(netloc=other_name).geturl(), "silent": parts._replace(scheme=other_way).geturl()}
        while True:
            try:
                if not self.welcome(url):
                    raise Problem("refused")
                return self.open(url)
            except Problem as problem:
                again = tries.pop(problem.state, None)
                if not again:
                    raise
                url, before = again, problem
                if before.state == "gone":
                    tries.pop("silent", None)


FORWARD = re.compile(r"<meta[^>]{0,80}http-equiv\s*=\s*[\"']?refresh[^>]{0,80}?url\s*=\s*[\"']?([^\"'>\s]{1,500})", re.I)


FRAME = re.compile(r"<frameset\b.{0,500}?<frame\b[^>]{0,300}?\bsrc\s*=\s*[\"']?([^\"'>\s]{1,500})", re.I | re.S)


def forward_in(text: str) -> str:
    """The target of a small page that only sends its visitors on, or shows another page inside a frame."""
    found = (FORWARD.search(text) or FRAME.search(text)) if len(text) < 5000 else None
    return found[1].replace("&amp;", "&") if found else ""


# ---------------------------------------------------------------------------- what a page says

# All words below are looked for in the lower-case text of a page.

# Closed to programs or to visitors without a password; these codes say nothing about what other visitors see.
REFUSES = {401, 403, 405, 406, 407, 418, 429, 451, 503, 999}
WALL = ("_cf_chl_opt", "cf-browser-verification", "sgcaptcha", "/_incapsula_resource", "imunify360", "checking your browser", "ddos-guard",
        "sucuri_cloudproxy_js", "enable javascript and cookies to continue", "are you a robot", "human verification")
# Addresses that expired and are for sale, and pages without a website behind them
PARKED_HOST = re.compile(r"(^|\.)(hugedomains|dan|sedo|sedoparking|afternic|parkingcrew|bodis|above|domainmarket|buydomains|atom"
                         r"|expireddomains|undeveloped|brandbucket|namecheap|namepros|porkbun|dynadot|epik|uniregistry)\.(com|net|org)$")
PARKED = re.compile(r"domain(?: name)?,? (?:[\w.-]+ )?(?:is|may be|could be) (?:available )?for sale|buy this domain|this domain has expired"
                    r"|domain (?:name )?(?:has |is )?expired|parked (?:free|domain)|domain is parked|sedoparking|parkingcrew"
                    r"|this account has been suspended|account suspended|window\.location\.href\s*=\s*[\"']/lander|window\.park\s*=")
EMPTY_TITLE = re.compile(r"coming soon|under construction|launching soon|website is unavailable|site not found|future home of|^index of /"
                         r"|welcome to nginx|default (?:\w+ )?page|^it works|^[\w-]+(?:\.[a-z]{2,10}){1,2} (?:is )?for sale")
# Gambling sites take over addresses that companies gave up; their titles are mostly Indonesian or Vietnamese.
GAMBLING = ("gacor", "togel", "slot88", "slot 88", "slot online", "situs slot", "bandar bola", "bandar slot", "sbobet", "maxwin", "toto macau",
            "xoilac", "nhà cái", "keonhacai")
GAMBLING_TITLE = re.compile("|".join(GAMBLING) + r"|permainan|\bgame online\b|\bsitus\b|online casinos? for real money")
TITLE = re.compile(r"<title[^>]{0,200}>(.{0,500}?)</title", re.S)
MADE_WITH = {
    "Shopify": ("cdn.shopify.com/s/files", "/cdn/shop/", "shopify.theme"),
    "Wix": ("static.parastorage.com", "static.wixstatic.com"),
    "Squarespace": ("static1.squarespace.com", "static.squarespace_context"),
    "Webflow": ("data-wf-site",),
    "GoDaddy": ("img1.wsimg.com/isteam", "img1.wsimg.com/blobby", "img1.wsimg.com/ceph"),
    "Weebly": (".editmysite.com/",),
    "WordPress": ("/wp-content/", "/wp-includes/", 'content="wordpress'),
    "Joomla": ("/media/jui/", "/media/system/js/", 'content="joomla'),
    "Drupal": ("/sites/default/files", "/sites/all/", "drupal-settings-json", 'content="drupal'),
    "Magento": ("magento_", "/frontend/magento/"),
    "PrestaShop": ('content="prestashop', "var prestashop"),
    "OpenCart": ("catalog/view/theme/", "catalog/view/javascript/"),
}
ANALYTICS = ("googletagmanager.com/gt", "googletagmanager.com/ns", "google-analytics.com/", "'gtm-", '"gtm-')
PIXEL = ("/fbevents.js", "fbq('init", 'fbq("init', "facebook.com/tr?id=")
PHONES = re.compile(r"<meta[^>]{1,200}?name\s*=\s*[\"']?viewport")

SCRIPTS = re.compile(r"<(script|style)\b.*?</\1\s*>|<!--.*?-->", re.I | re.S)
MAILTO = re.compile(r"mailto:([^\"'?<>\s]{5,200})", re.I)
ANCHOR = re.compile(r"<a\b[^>]{0,1000}?\bhref\s*=\s*[\"']?([^\"'\s>]{1,500})[^>]{0,1000}>(.{0,300}?)</a\b", re.I | re.S)
# In German-speaking countries the "Impressum" must name an email address.
CONTACT = re.compile(r"impressum|contact|kontakt|contatt|contato|contacto|iletisim|get-in-touch|reach-us", re.I)


def has(text: str, words) -> bool:
    return any(word in text for word in words)


def plain(text: str) -> str:
    """The code of a page without the ways in which links are written inside scripts and other links."""
    for old, new in (("\\/", "/"), ("\\u002F", "/"), ("&amp;", "&"), ("%3A%2F%2F", "://"), ("%2F", "/"), ("%40", "@"), ("%20", " ")):
        text = text.replace(old, new)
    return re.sub(r"\\u00[0-9a-f]{2}|\\[nrt]", " ", text, flags=re.I)


def emails_on(text: str, domain: str) -> list[str]:
    """The addresses on a page. Strange ones only count when they can be clicked, and in scripts only the company's own."""
    clickable = emails_in(" ".join(map(unquote, MAILTO.findall(text))))
    visible = [address for address in emails_in(SCRIPTS.sub(" ", text)) if is_own(address, domain) or is_free(address)]
    hidden = [address for address in emails_in(text) if is_own(address, domain)]
    return list(dict.fromkeys([*clickable, *visible, *hidden]))


def is_empty(low: str) -> bool:
    """Whether there is no website of the company any more, or not yet: for sale, suspended, taken over, not built."""
    title = TITLE.search(low)
    title = re.sub(r"\s+", " ", title[1]).strip() if title else ""
    if GAMBLING_TITLE.search(title) or sum(map(low.count, GAMBLING)) >= 100:
        return True
    if len(low) < 100_000 and PARKED.search(low):
        return True
    return bool(EMPTY_TITLE.search(title)) and len(re.sub(r"<[^>]*>", " ", SCRIPTS.sub(" ", low)).split()) < 150


def contact_page(page: Page, text: str) -> str:
    """The address of the page with the contact details, when the homepage links to one."""
    for url, label in ANCHOR.findall(text):
        if CONTACT.search(url.split("?")[0]) or CONTACT.search(re.sub(r"<[^>]*>", "", label)[:40]):
            try:
                target = urljoin(page.url, url).split("#")[0]
                same_site = urlsplit(target).hostname == urlsplit(page.url).hostname
            except ValueError:
                continue
            if same_site and target != page.url:
                return target
    return ""


# ------------------------------------------------------------------- the findings in words

STATES = {"open": "Works", "gone": "No longer exists", "parked": "Expired or empty", "broken": "Shows an error",
          "silent": "Does not answer", "moved": "Only forwards elsewhere", "refused": "Could not be checked"}
REPORT = ("Website check", "Made with", "Google Analytics", "Facebook pixel", "Made for phones")
FOLLOWERS = {"instagram": "followers", "youtube": "subscribers"}


def problems(site: dict) -> list[str]:
    """What is wrong with a website."""
    if site["state"] == "open":
        return ["Security warning"] * site["warning"] + ["Not made for phones"] * (not site["phones"])
    return [] if site["state"] == "refused" else [STATES[site["state"]]]


def uses(site: dict) -> list[str]:
    """What a website is made with, and how it counts its visitors."""
    if site["state"] != "open":
        return []
    return [site["made"]] * bool(site["made"]) + ["Google Analytics"] * site["analytics"] + ["Facebook pixel"] * site["pixel"]


def choices(site: dict | None) -> list[str]:
    """The choices of the page's filter that this website belongs to."""
    if site is None:
        return ["Not checked yet"]
    found = [STATES[site["state"]]]
    if site["state"] == "open":
        found += problems(site) + ["No Google Analytics"] * (not site["analytics"]) + ["No Facebook pixel"] * (not site["pixel"])
        found += [f"Made with {site['made']}"] * bool(site["made"])
    return found


def count_choices(sites) -> list[dict]:
    """How many websites belong to each choice, problems first. Empty when none was checked yet."""
    found = Counter(choice for site in sites for choice in choices(site))
    if set(found) <= {"Not checked yet"}:
        return []
    first = [STATES[state] for state in ("gone", "parked", "silent", "broken", "moved")]
    first += ["Security warning", "Not made for phones", "No Google Analytics", "No Facebook pixel"]
    last = [STATES["open"], STATES["refused"], "Not checked yet"]
    made = sorted((choice for choice in found if choice not in first + last), key=lambda choice: -found[choice])
    return [{"name": choice, "count": found[choice]} for choice in [*first, *made, *last] if found[choice]]


def report(site: dict | None) -> dict[str, str]:
    """The same for a spreadsheet: {column: text}."""
    if site is None:
        return {}
    texts = [", ".join([STATES[site["state"]], *["Security warning"] * site.get("warning", False)])]
    if site["state"] == "open":
        texts += [site["made"], *("yes" if site[fact] else "no" for fact in ("analytics", "pixel", "phones"))]
    return dict(zip(REPORT, texts))


# --------------------------------------------------------------------------------- the visit

def visit(url: str, domain: str, clean) -> dict:
    """What the website at this address says: {"state": ..., and for an open website: "email", "links", "made", ...}.

    Besides the states of a Problem there are: open, parked (there is no website of the company) and broken (an error page).
    """
    site = Visit(clean)
    try:
        page = site.home(url)
        if page.status >= 400 and page.status not in REFUSES and urlsplit(page.url).path.strip("/"):
            page = site.open(urljoin(page.url, "/"))  # the company may only have moved that one page
    except Problem as problem:
        found = profile(problem.url)
        return {"state": problem.state, "links": dict([found]) if found else {}}
    low = page.text.lower()
    if PARKED_HOST.search(urlsplit(page.url).hostname) or is_empty(low):
        return {"state": "parked"}
    if page.status in REFUSES or (len(low) < 30_000 and has(low, WALL)) or not low.strip():
        return {"state": "refused"}
    if page.status >= 400:
        return {"state": "broken", "error": page.status}

    text = plain(page.text)
    emails, links, low = emails_on(text, domain), profiles_in(text), text.lower()
    facts = {
        "state": "open",
        "made": next((name for name, signs in MADE_WITH.items() if has(low, signs)), ""),
        "analytics": has(low, ANALYTICS),
        "pixel": has(low, PIXEL),
        "phones": bool(PHONES.search(low)),
        "warning": site.bad_certificate,
    }
    if not emails or not links:
        target = contact_page(page, text)
        try:
            if target and site.clean(target) and site.welcome(target):
                more = plain(site.open(target).text)
                emails += emails_on(more, domain)
                links = {**profiles_in(more), **links}
        except Problem:
            pass
    return {**facts, "email": best_email(emails, domain), "links": links}
