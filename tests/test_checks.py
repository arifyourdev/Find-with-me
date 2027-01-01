"""Tests for the website check and the follower numbers. They need no internet: the websites are made up and run on this computer."""
import contextlib
import gzip
import ipaddress
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import checks  # noqa: E402
import company_finder as cf  # noqa: E402
import contacts  # noqa: E402
import followers  # noqa: E402
import website  # noqa: E402


class Contacts(unittest.TestCase):
    def test_emails_in_a_text(self):
        for text, expected in (
                ("Write to Info@Acme.com. Or: sales@acme.co.za, info@acme.com", ["info@acme.com", "sales@acme.co.za"]),
                ("<a href='mailto:hi@acme.studio'>", ["hi@acme.studio"]),
                ("logo@2x.png, app@1.2.3.js, @acme, a@b, me@localhost, x@acme.nonsense", []),
                ("noreply@acme.com your@email.com name@example.com john.doe@acme.com 0123456789abcdef0123456789@sentry.io", []),
                ("abc@gamil.com, abc@gmail.con, abc@yaho.com", []),
                ("a..b@acme.com, .@acme.com, a@acme..com", []),
                ("@" * 1000 + "a" * 100_000, [])):
            self.assertEqual(contacts.emails_in(text), expected, text[:80])

    def test_the_most_useful_email(self):
        for addresses, expected in (
                (["hr@acme.com", "web@agency.com", "acme@gmail.com", "ravi@acme.com", "info@acme.com"], "info@acme.com"),
                (["web@agency.com", "acme@gmail.com"], "acme@gmail.com"),
                (["privacy@acme.com", "web@agency.com"], "web@agency.com"),
                (["hr@acme.com"], "hr@acme.com"), (["b@acme.in", "a@acme.com"], "b@acme.in"), ([], "")):
            self.assertEqual(contacts.best_email(addresses, "acme.com"), expected)

    def test_profiles(self):
        for url, expected in (
                ("https://www.facebook.com/Acme.Noida/?ref=page", "https://www.facebook.com/Acme.Noida"),
                ("http://m.facebook.com/pages/Acme/123456789012", "https://www.facebook.com/123456789012"),
                ("facebook.com/profile.php?id=100012345678", "https://www.facebook.com/profile.php?id=100012345678"),
                ("https://instagram.com/Acme_Noida?igsh=x", "https://www.instagram.com/acme_noida/"),
                ("https://www.youtube.com/@acme", "https://www.youtube.com/@acme"),
                ("https://youtube.com/channel/UC1234567890123456789012/videos", "https://www.youtube.com/channel/UC1234567890123456789012"),
                ("https://in.linkedin.com/company/acme/about", "https://www.linkedin.com/company/acme"),
                ("https://twitter.com/acme", "https://x.com/acme"), ("https://www.tiktok.com/@Acme", "https://www.tiktok.com/@acme")):
            self.assertEqual(contacts.profile(url)[1], expected)
        for url in ("https://www.facebook.com/sharer/sharer.php?u=x", "https://www.facebook.com/2008/fbml", "https://www.facebook.com/",
                    "https://www.instagram.com/p/ABC/", "https://www.youtube.com/watch?v=abc", "https://www.youtube.com/embed/abc",
                    "https://www.linkedin.com/in/somebody", "https://twitter.com/intent/tweet", "https://x.com/yourusername",
                    "https://facebook.com.evil.com/acme", "https://acme.com/facebook.com/acme", "http://[broken", ""):
            self.assertIsNone(contacts.profile(url), url)

    def test_one_profile_per_network(self):
        text = """<a href="https://www.facebook.com/agency">by</a> <a href="https://www.facebook.com/acme">1</a> x.com/no
                  <a href="https://facebook.com/Acme/">2</a> <a href="//www.linkedin.com/company/acme">3</a>"""
        self.assertEqual(contacts.profiles_in(text), {"facebook": "https://www.facebook.com/acme", "linkedin": "https://www.linkedin.com/company/acme"})


class Sites(BaseHTTPRequestHandler):
    """Answers for all made-up websites. An answer is a page, or (status, headers, body), or a function that writes it."""

    def do_GET(self):
        address = self.headers["Host"] + self.path
        self.server.seen.append(address)
        answer = self.server.pages.get(address, (404, {}, "not here"))
        if callable(answer):
            with contextlib.suppress(OSError):  # the visitor does not wait for the end
                answer(self)
            return
        status, headers, body = answer if isinstance(answer, tuple) else (200, {}, answer)
        body = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        for name, value in {"Content-Type": "text/html; charset=utf-8", "Content-Length": len(body), **headers}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def page(body="", head="", title="Acme", words=200):
    return f"<html><head><title>{title}</title>{head}</head><body>{body}{' word' * words}</body></html>"


def to(address, status=301):
    return status, {"Location": address}, ""


class Visits(unittest.TestCase):
    """The names of these websites lead to a small web server on this computer, except for the ones that no longer exist."""

    GONE = {"gone.com", "www.gone.com", "half.com"}

    @classmethod
    def setUpClass(cls):
        cls.web = ThreadingHTTPServer(("127.0.0.1", 0), Sites)
        cls.web.daemon_threads = True
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown()
        cls.web.server_close()

    def setUp(self):
        connect = socket.create_connection

        def address(host):
            if host in self.GONE:
                raise website.Problem("gone", connected=False)
            return "93.184.215.14"

        for patch in (mock.patch.object(website, "public_address", address), mock.patch.object(website, "PATIENCE", 1),
                      mock.patch.object(website.socket, "create_connection", lambda _, timeout: connect(self.web.server_address, timeout))):
            patch.start()
            self.addCleanup(patch.stop)

    def visit(self, url="http://acme.com/", domain="acme.com", **pages):
        """What the check says about a website with these pages; "home" is its homepage, all others are given as {address: page}."""
        home = {"acme.com/": pages["home"]} if "home" in pages else {}
        self.web.pages, self.web.seen = {**home, **pages.get("others", {})}, []
        return website.visit(url, domain, checks.clean)

    def test_what_a_homepage_says(self):
        found = self.visit(home=page(
            '<a href="mailto:Hello@acme.com">Mail</a> <a href="https://instagram.com/acme">I</a> <img src="/wp-content/a.png">',
            '<meta name="viewport" content="width=device-width"><script src="https://www.googletagmanager.com/gtag/js?id=G-1"></script>'))
        self.assertEqual(found, {"state": "open", "made": "WordPress", "analytics": True, "pixel": False, "phones": True, "warning": False,
                                 "email": "hello@acme.com", "links": {"instagram": "https://www.instagram.com/acme/"}})
        found = self.visit(home=page("""<script>{"url":"https:\\/\\/www.facebook.com\\/acme","mail":"care\\u0040acme.com"};fbq('init', '1')</script>
                                        <script src="https://cdn.shopify.com/s/files/1/a.js"></script>"""))
        self.assertEqual((found["made"], found["pixel"], found["phones"], found["links"]),
                         ("Shopify", True, False, {"facebook": "https://www.facebook.com/acme"}))

    def test_strange_emails_count_only_when_they_can_be_clicked(self):
        for body, expected in (("made by web@agency.com", ""), ("acme@gmail.com", "acme@gmail.com"),
                               ('<a href="mailto:acme@partner.com?subject=x">', "acme@partner.com"),
                               ("<script>a='web@agency.com'; b='x@gmail.com'; c='info@acme.com'</script>", "info@acme.com")):
            self.assertEqual(self.visit(home=page(body))["email"], expected, body)

    def test_redirects(self):
        target = page("info@acme.com")
        for first in (to("http://www.acme.com/home"), to("//www.acme.com/home", 302), page(words=5, head='<meta http-equiv="refresh" '
                      'content="0; url=http://www.acme.com/home">'), '<frameset><frame src="http://www.acme.com/home"></frameset>'):
            found = self.visit(home=first, others={"www.acme.com/home": target})
            self.assertEqual((found["state"], found.get("email")), ("open", "info@acme.com"), first)
        self.assertEqual(self.visit(home=to("/"))["state"], "refused")  # round in circles

    def test_social_media_pages_are_never_opened(self):
        for first in (to("https://www.facebook.com/acme"), page(words=5, head='<meta http-equiv=refresh content="0;url=https://fb.com/acme">')):
            self.assertEqual(self.visit(home=first), {"state": "moved", "links": {"facebook": "https://www.facebook.com/acme"}})
            self.assertEqual(self.web.seen, ["acme.com/robots.txt", "acme.com/"])
        self.assertEqual(self.visit(home=to("https://www.justdial.com/acme")), {"state": "moved", "links": {}})

    def test_robots_txt_is_respected(self):
        home, closed = page("info@acme.com"), {"state": "refused", "links": {}}
        for rules in ("User-agent: *\nDisallow: /", "User-agent: website-check\nDisallow: /\n\nUser-agent: *\nDisallow:"):
            self.assertEqual(self.visit(home=home, others={"acme.com/robots.txt": rules}), closed)
            self.assertEqual(self.web.seen, ["acme.com/robots.txt"])
        for rules in ("User-agent: *\nDisallow: /wp-admin/", "User-agent: Other\nDisallow: /", "<html>User-agent: *\nDisallow: /</html>"):
            self.assertEqual(self.visit(home=home, others={"acme.com/robots.txt": rules})["state"], "open")
        contact = {"acme.com/robots.txt": "User-agent: *\nDisallow: /contact", "acme.com/contact": page("info@acme.com")}
        self.assertEqual(self.visit(home=page('<a href="/contact">Contact</a>'), others=contact)["email"], "")

    def test_the_contact_page(self):
        others = {"acme.com/contact-us": page('info@acme.com <a href="https://x.com/acme">X</a>'), "other.com/contact": page("info@other.com")}
        found = self.visit(home=page('<a href="http://other.com/contact">c</a> <a class=b href=/contact-us>Contact</a>'), others=others)
        self.assertEqual((found["email"], found["links"]), ("info@acme.com", {"x": "https://x.com/acme"}))
        self.assertNotIn("other.com/contact", self.web.seen)

    def test_websites_with_problems(self):
        for answer, expected in (
                ((500, {}, "oops"), "broken"), ((404, {}, "nothing"), "broken"), ((403, {}, "no"), "refused"), ((429, {}, "slow down"), "refused"),
                (page("<script>window._cf_chl_opt={}</script>"), "refused"), ((200, {"Content-Type": "application/pdf"}, "%PDF"), "refused"), ("", "refused"),
                (page("This domain is for sale"), "parked"), (page("This Account has been suspended."), "parked"),
                (page(title="Coming soon", words=10), "parked"), (page(title="Index of /", words=10), "parked"),
                (page(title="Situs Slot Gacor Hari Ini"), "parked"), (page(title="acme.com is for sale", words=10), "parked"),
                (page(title="Coming soon: our new shop"), "open"), (page("We sell domain names and online games"), "open")):
            self.assertEqual(self.visit(home=answer)["state"], expected, answer)
        self.assertEqual(self.visit(home=to("http://www.hugedomains.com/acme"), others={"www.hugedomains.com/acme": page()})["state"], "parked")
        self.assertEqual(self.visit("http://acme.com/old", home=page())["state"], "open")  # only one page is missing

    def test_other_ways_to_write_the_address(self):
        self.assertEqual(self.visit("http://gone.com/", "gone.com"), {"state": "gone", "links": {}})
        self.assertEqual(self.web.seen, [])
        self.assertEqual(self.visit("http://half.com/", others={"www.half.com/": page()})["state"], "open")
        self.assertEqual(self.visit("https://acme.com/", home=page())["state"], "open")  # only http works
        self.assertEqual(self.visit("http://acme.com:25/", home=page())["state"], "refused")
        self.assertEqual(self.web.seen, [])

    def test_certificates(self):
        """A page with a bad certificate is still read, and the warning is only noted for what every browser warns about."""
        class Strict:
            def __init__(self, code):
                self.code = code

            def wrap_socket(self, *_, **__):
                problem = ssl.SSLCertVerificationError("bad")
                problem.verify_code = self.code
                raise problem

        for code, expected in ((10, True), (18, True), (62, True), (20, False)):
            context = mock.Mock(wrap_socket=lambda sock, **_: sock)
            with mock.patch.object(website, "security", lambda strict, code=code, context=context: Strict(code) if strict else context):
                found = self.visit("https://acme.com/", home=page())
            self.assertEqual((found["state"], found["warning"]), ("open", expected), code)

    def test_pages_without_end(self):
        def endless(handler):
            handler.wfile.write(b"HTTP/1.0 200 OK\r\nContent-Type: text/html\r\n\r\n<title>Acme</title>info@acme.com ")
            while True:
                handler.wfile.write(b"word " * 10_000)

        def dripping(handler):
            handler.wfile.write(b"HTTP/1.0 200 OK\r\nContent-Type: text/html\r\n\r\n")
            while True:
                handler.wfile.write(b"word ")
                time.sleep(0.05)

        bomb = gzip.compress(b"info@acme.com " + b" " * 50_000_000)
        zipped = {"Content-Encoding": "gzip"}
        self.assertEqual(self.visit(home=endless)["email"], "info@acme.com")
        self.assertEqual(self.visit(home=(200, zipped, bomb))["email"], "info@acme.com")
        self.assertEqual(self.visit(home=(200, zipped, gzip.compress(page("info@acme.com").encode())[:-20]))["email"], "info@acme.com")  # cut off
        self.assertEqual(self.visit(home=(200, zipped, b"not gzip"))["state"], "silent")
        with mock.patch.object(website, "TOTAL", 1):
            started = time.monotonic()
            self.visit(home=dripping)
            self.visit(home=lambda handler: time.sleep(5))
            self.assertLess(time.monotonic() - started, 4)


class Addresses(unittest.TestCase):
    def test_only_public_addresses_are_contacted(self):
        for address in ("127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255",
                        "::1", "::", "fe80::1", "fd00::1", "ff02::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "2001:0:1::1"):
            self.assertFalse(website.is_public(ipaddress.ip_address(address)), address)
        for address in ("8.8.8.8", "93.184.215.14", "2606:4700::1111"):
            self.assertTrue(website.is_public(ipaddress.ip_address(address)), address)

    def test_names_that_lead_into_the_own_network(self):
        def lookup(*found):
            return mock.patch.object(website.socket, "getaddrinfo", return_value=[(0, 0, 0, "", (address, 0)) for address in found])

        with lookup("10.0.0.1", "fe80::1%eth0"), self.assertRaises(website.Problem), mock.patch.object(website.socket, "create_connection") as connect:
            website.Visit(checks.clean).request("http://acme.com/", 1000)
        connect.assert_not_called()
        with lookup("2606:4700::1111", "127.0.0.1", "8.8.8.8"):
            self.assertEqual(website.public_address("acme.com"), "8.8.8.8")

    def test_names_are_looked_up_once(self):
        with mock.patch.object(website, "public_address", side_effect=website.Problem("silent", connected=False)) as look_up:
            self.assertEqual(website.visit("http://acme.com/", "acme.com", checks.clean), {"state": "silent", "links": {}})
        look_up.assert_called_once_with("acme.com")

    def test_names_that_do_not_exist(self):
        for known, expected in ((True, "gone"), (False, "silent")):
            with mock.patch.object(website.socket, "getaddrinfo", side_effect=socket.gaierror(1, "x")), self.assertRaises(website.Problem) as caught, \
                    mock.patch.object(website, "no_such_name", return_value=known):
                website.public_address("acme.com")
            self.assertEqual((caught.exception.state, caught.exception.connected), (expected, False))

        with mock.patch.object(website.os, "name", "posix"):
            self.assertEqual([website.no_such_name("acme.com", error) for error in (socket.EAI_NONAME, socket.EAI_AGAIN)], [True, False])
        for code, expected in ((9003, True), (9501, True), (0, False), (1460, False), (9002, False), (9852, False)):  # the last: no connection
            with mock.patch.object(website.os, "name", "nt"), \
                    mock.patch.object(website.ctypes, "WinDLL", create=True, return_value=mock.Mock(DnsQuery_W=lambda *_, code=code: code)):
                self.assertEqual(website.no_such_name("acme.com", 11001), expected, code)

    def test_what_may_be_opened(self):
        for url in ("http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://0x7f000001/", "ftp://acme.com/", "file:///c:/x", "javascript:alert(1)",
                    "https://www.facebook.com/acme", "https://justdial.com/x", "https://accounts.google.com/", "http://acme.com:99999/"):
            self.assertIsNone(checks.clean(url), url)
        for url, expected in (("http://user:pw@acme.com/a?b=c#d", "http://acme.com/a?b=c"), ("HTTPS://Acme.com", "https://acme.com/"),
                              ("https://sites.google.com/view/acme/home", "https://sites.google.com/view/acme/home")):
            self.assertEqual(checks.clean(url), expected)


class Followers(unittest.TestCase):
    """The answers below are written as the documentation of YouTube and Instagram shows them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def answers(self, *answers):
        """followers.ask() gives these answers, one after the other: (status, answer) or (status, answer, headers)."""
        return mock.patch.object(followers, "ask", side_effect=[answer if len(answer) == 3 else (*answer, {}) for answer in answers])

    def test_the_file_for_the_keys(self):
        self.assertEqual(followers.keys(self.data), {})
        file = self.data / "keys.txt"
        self.assertEqual(followers.keys(self.data), {})  # the new file has no keys in it yet
        text = file.read_text(encoding="utf-8")
        file.write_text(text.replace("YOUTUBE_KEY=", 'YOUTUBE_KEY = "AIza0123456789" '), encoding="utf-8-sig")
        self.assertEqual(followers.keys(self.data), {"youtube": "AIza0123456789"})
        file.write_text("YOUTUBE_KEY=with a space\nINSTAGRAM_TOKEN=line\x0bbreak1234567\nOTHER=0123456789\n", encoding="utf-8")
        self.assertEqual(followers.keys(self.data), {})

    def test_youtube(self):
        ids = [f"UC{number:022}" for number in range(60)]
        addresses = [*(f"https://www.youtube.com/channel/{i}" for i in ids), "https://www.youtube.com/@acme", "https://www.youtube.com/user/old"]
        channel = lambda name, count, hidden=False: {  # noqa: E731
            "id": name, "statistics": {"subscriberCount": str(count), "hiddenSubscriberCount": hidden}}
        found = {}
        with self.answers((200, {"items": [channel(ids[1], 1230), channel(ids[0], 0), channel(ids[2], 5, True)]}), (200, {}),
                          (200, {"items": [channel("UCx", 45600)]}), (404, {"error": {"errors": [{"reason": "channelNotFound"}]}})) as ask:
            followers.youtube(addresses, "KEY", found)
        self.assertEqual([found[address] for address in addresses[:4]], [0, 1230, None, None])
        self.assertEqual(sorted(filter(None, found.values())), [1230, 45600])
        self.assertEqual(len(found), 62)
        self.assertEqual(ask.call_count, 4)  # 50 channels at once
        for call in ask.call_args_list:
            self.assertNotIn("KEY", call.args[0])  # never in an address, because addresses end up in logs
            self.assertEqual(call.args[1], {"X-Goog-Api-Key": "KEY"})
        self.assertIn("forHandle=%40acme", ask.call_args_list[2].args[0] + ask.call_args_list[3].args[0])
        self.assertFalse(followers.can_look_up("youtube", "https://www.youtube.com/c/acme"))
        self.assertFalse(followers.can_look_up("facebook", "https://www.facebook.com/acme"))

    def test_what_youtube_can_refuse(self):
        for error, expected in (
                ({"errors": [{"reason": "quotaExceeded"}]}, "midnight"), ({"details": [{"reason": "API_KEY_INVALID"}]}, "copied completely"),
                ({"errors": [{"reason": "accessNotConfigured"}]}, "switch on"), ({"details": [{"reason": "API_KEY_HTTP_REFERRER_BLOCKED"}]}, "restrictions"),
                ({"message": "Something\n new"}, "Something new"), ({}, "no reason given")):
            with self.answers((403, {"error": error})), self.assertRaisesRegex(followers.Refused, expected):
                followers.youtube(["https://www.youtube.com/@acme"], "SECRET", {})

    def test_instagram(self):
        addresses = [f"https://www.instagram.com/acme.{number}/" for number in range(7)]
        numbers = {"acme.0": 0, "acme.1": 5200}

        def graph(url, header, name):
            self.assertNotIn("TOKEN", url)
            self.assertEqual(header, {"Authorization": "Bearer TOKEN"})
            if "/me/assigned_instagram_accounts?" in url:
                return 400, {"error": {"code": 100, "message": "no such field"}}, {}
            if "/me/accounts?" in url:
                return 200, {"data": [{"id": "1"}, {"id": "2", "instagram_business_account": {"id": "178"}}]}, {}
            self.assertIn("/v27.0/178?fields=business_discovery.username%28acme.", url)
            account = url.split("%28")[1].split("%29")[0]
            if account in numbers:
                return 200, {"business_discovery": {"followers_count": numbers[account], "id": "9"}, "id": "178"}, {"X-App-Usage": '{"call_count":20}'}
            return 400, {"error": {"code": 110, "error_subcode": 2207013, "message": "Cannot find User"}}, {}

        found = {}
        with mock.patch.object(followers, "ask", side_effect=graph):
            followers.instagram(addresses, "TOKEN", found)
        self.assertEqual(found, {address: numbers.get(address.split("/")[3]) for address in addresses})

    def test_instagram_with_the_other_kind_of_key(self):
        found = {}
        with self.answers((200, {"data": [{"id": "178"}]}), (200, {"business_discovery": {"followers_count": 7}})):
            followers.instagram(["https://www.instagram.com/acme/"], "TOKEN", found)
        self.assertEqual(list(found.values()), [7])

    def test_what_instagram_can_refuse(self):
        own = (200, {"data": [{"id": "178"}]})
        error = lambda code: (400, {"error": {"code": code, "message": "x"}})  # noqa: E731
        for answers, expected in (
                ([error(190)], "may have expired"), ([error(4)], "about 200"), ([(200, {"data": []})] * 2, "not connected"), ([error(200)] * 2, "permission"),
                ([own, error(190)], "may have expired"), ([own, (429, {})], "about 200"), ([own, error(10)], "permission"), ([own, error(1)], "error: x")):
            with self.answers(*answers), self.assertRaisesRegex(followers.Refused, expected):
                followers.instagram(["https://www.instagram.com/acme/"], "TOKEN", {})

    def test_instagram_stops_before_its_limit(self):
        found, busy = {}, (200, {"business_discovery": {"followers_count": 7}}, {"X-App-Usage": '{"call_count":97,"total_time":3}'})
        with self.answers((200, {"data": [{"id": "178"}]}), *[busy] * 5), self.assertRaisesRegex(followers.Refused, "about 200"):
            followers.instagram([f"https://www.instagram.com/acme{number}/" for number in range(9)], "TOKEN", found)
        self.assertEqual(len(found), 5)  # what was found before stays


def company(name, domain="", **more):
    return {"company": name, "website": f"https://{domain}/" if domain else "", "domain": domain, "phone": "", "email": "", "links": {}, "page": "",
            "types": ["Software"], "cities": ["Noida"], "address": "", **more}


OPEN = {"state": "open", "made": "", "analytics": False, "pixel": False, "phones": True, "warning": False, "email": "", "links": {}}


class Checks(unittest.TestCase):
    JOB = "c" * 32

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        self.reports = []

    def result(self, *companies):
        cf.job_result.cache_clear()
        cf.write_json(cf.job_path(self.data, self.JOB, ".result.json"), {"companies": list(companies), "count": len(companies)})

    def report(self, **changes):
        self.reports.append(changes)

    def websites(self, answers, online=True):
        """website.visit() gives these answers: {domain: [first, second]}; the waiting times are left out.

        "online" says whether the internet connection works, or is a list of the answers to this question, one after the other.
        """
        left, self.visited = {domain: list(found) for domain, found in answers.items()}, []

        def visit(url, domain, clean):
            self.visited.append(domain)
            found = left[domain].pop(0)
            if isinstance(found, Exception):
                raise found
            return found

        stack = contextlib.ExitStack()
        for patch in (mock.patch.object(website, "visit", visit), mock.patch.object(checks, "SECOND_TRY", 0),
                      mock.patch.object(checks, "online", lambda wait=0: online.pop(0) if isinstance(online, list) else online)):
            stack.enter_context(patch)
        return stack

    def test_facts_are_forgotten_in_time(self):
        for age, expected in ((0, {"open.com", "silent.com", "x"}), (2, {"open.com", "x"}), (29, {"open.com", "x"}), (31, set())):
            with mock.patch.object(checks.time, "time", lambda age=age, now=time.time(): now - age * 86400):
                checks.save(self.data, {"open.com": OPEN, "silent.com": {"state": "silent"}, "x": {"followers": 5}})
            self.assertEqual(set(checks.known(self.data)), expected, age)
        with contextlib.closing(checks.connect(self.data)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM facts").fetchone(), (0,))  # really deleted

    def test_companies_with_facts(self):
        self.result(company("A", "a.com", email="a@gmail.com", links={"x": "https://x.com/a", "instagram": "https://www.instagram.com/wrong/"}),
                    company("B", "b.com"), company("C", links={"instagram": "https://www.instagram.com/c/", "youtube": "https://www.youtube.com/@c"}))
        self.assertNotIn("site", checks.companies(self.data, self.JOB)[0])
        checks.save(self.data, {"a.com": {**OPEN, "email": "info@a.com", "links": {"instagram": "https://www.instagram.com/a/"}},
                                "https://www.instagram.com/a/": {"followers": 10}, "https://www.instagram.com/wrong/": {"followers": 99},
                                "https://www.instagram.com/c/": {"followers": 0}, "https://www.youtube.com/@c": {"followers": None}})
        a, b, c = checks.companies(self.data, self.JOB)
        self.assertEqual((a["email"], a["links"], a["followers"]),
                         ("info@a.com", {"instagram": "https://www.instagram.com/a/", "x": "https://x.com/a"}, {"instagram": 10}))
        self.assertNotIn("site", b)
        self.assertEqual(c["followers"], {"instagram": 0})
        self.assertNotIn("site", cf.job_result(self.data, self.JOB)["companies"][0])  # the saved result itself never changes

    def test_what_is_left_to_check(self):
        rows = [company("A", "a.com", site=OPEN), company("B", "b.com"), company("C", links={"youtube": "https://www.youtube.com/@c"}),
                company("D", "d.com", site=OPEN, links={"instagram": "https://www.instagram.com/d/"}),
                company("E", links={"youtube": "https://www.youtube.com/c/e", "facebook": "https://www.facebook.com/e"})]
        left = lambda: "".join(c["company"] for c in checks.to_check(self.data, rows))  # noqa: E731
        self.assertEqual(left(), "B")
        (self.data / "keys.txt").write_text("YOUTUBE_KEY=0123456789\nINSTAGRAM_TOKEN=0123456789", encoding="utf-8")
        self.assertEqual(left(), "BCD")
        checks.save(self.data, {"https://www.youtube.com/@c": {"followers": None}})  # a hidden number is an answer, too
        self.assertEqual(left(), "BD")

    def test_second_chance(self):
        gone, silent = {"state": "gone", "links": {}}, {"state": "silent", "links": {}}
        answers = {"good.com": [OPEN], "late.com": [silent, OPEN], "busy.com": [{"state": "broken", "error": 503}, OPEN], "missing.com": [{"state": "broken", "error": 404}],
                   "gone.com": [gone, gone], "back.com": [gone, OPEN], "silent.com": [silent, silent], "odd.com": [RuntimeError("x")]}
        with self.websites(answers):
            checks.visit_all(self.data, {domain: f"https://{domain}/" for domain in answers}, self.report)
        self.assertEqual({domain: facts["state"] for domain, facts in checks.known(self.data).items()}, {
            "good.com": "open", "late.com": "open", "busy.com": "open", "missing.com": "broken", "gone.com": "gone", "back.com": "open",
            "silent.com": "silent", "odd.com": "refused"})
        self.assertEqual((self.reports[-1]["done"], self.reports[-1]["total"]), (8, 8))
        self.assertIn("odd.com", (self.data / "logs" / "engine.log").read_text(encoding="utf-8"))

    def test_nothing_is_called_gone_without_internet(self):
        self.result(company("A", "a.com"))
        with self.websites({"a.com": []}, online=False), self.assertRaisesRegex(cf.FinderError, "no internet"):
            checks.check(self.data, self.JOB, [0], self.report)
        self.assertEqual(self.visited, [])
        gone = {"state": "gone", "links": {}}
        with self.websites({"a.com": [gone], "b.com": [OPEN]}, online=False), self.assertRaisesRegex(cf.FinderError, "no internet"), \
                mock.patch.object(checks, "THREADS", 1):
            checks.visit_all(self.data, {"b.com": "https://b.com/", "a.com": "https://a.com/"}, self.report)  # it stopped in the middle
        self.assertEqual(checks.known(self.data), {"b.com": OPEN})

    def test_a_failure_does_not_count_while_the_connection_is_interrupted(self):
        gone = {"state": "gone", "links": {}}
        with self.websites({"a.com": [gone, gone, OPEN]}, online=[False, True, True]):  # interrupted, back again, steady
            checks.visit_all(self.data, {"a.com": "https://a.com/"}, self.report)
        self.assertEqual(checks.known(self.data), {"a.com": OPEN})

    def test_waiting_for_the_connection(self):
        for answers, wait, expected in (([OSError(), OSError(), mock.Mock()], 20, True), ([OSError()], 0, False), ([mock.Mock()], 0, True)):
            with mock.patch.object(checks.socket, "create_connection", side_effect=answers), mock.patch.object(checks.time, "sleep"):
                self.assertEqual(checks.online(wait), expected)

    def test_websites_and_followers_together(self):
        (self.data / "keys.txt").write_text("YOUTUBE_KEY=0123456789\nINSTAGRAM_TOKEN=0123456789", encoding="utf-8")
        self.result(company("A", "a.com"), company("B", "b.com"), company("C", links={"youtube": "https://www.youtube.com/@c"}), company("D", "d.com"))
        checks.save(self.data, {"b.com": OPEN})

        def instagram(addresses, key, found):
            found[addresses[0]] = 12
            raise followers.Refused("used up")

        def youtube(addresses, key, found):
            found.update(dict.fromkeys(addresses, 34))

        with self.websites({"a.com": [{**OPEN, "links": {"instagram": "https://www.instagram.com/a/"}}]}), \
                mock.patch.dict(followers.LOOK_UP, {"youtube": youtube, "instagram": instagram}):
            self.assertEqual(checks.check(self.data, self.JOB, [0, 1, 2, 99], self.report), {"notices": ["used up"]})
        self.assertEqual(self.visited, ["a.com"])
        self.assertEqual([c.get("followers") for c in checks.companies(self.data, self.JOB)], [{"instagram": 12}, {}, {"youtube": 34}, None])

    def test_start(self):
        self.result(*(company(f"{number:03}", f"site{number}.com") for number in range(250)))
        checks.save(self.data, {"site0.com": OPEN})
        self.assertEqual(checks.status(self.data, self.JOB), {"state": "none"})
        with mock.patch.object(cf.subprocess, "Popen") as popen:
            self.assertEqual(checks.start(self.data, self.JOB, sort="company", descending=True)["state"], "running")
            self.assertEqual(checks.start(self.data, self.JOB)["state"], "running")  # not a second one meanwhile
        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertIsInstance(command, list)
        self.assertIn("--rows=" + ",".join(map(str, range(249, 49, -1))), command)  # the first 200 as shown on the page
        cf.job_path(self.data, self.JOB, checks.ENDING).unlink()
        checks.save(self.data, {f"site{number}.com": OPEN for number in range(250)})
        with self.assertRaisesRegex(cf.FinderError, "checked already"):
            checks.start(self.data, self.JOB)
        with self.assertRaises(cf.FinderError):
            checks.start(self.data, "../x")

    def test_the_process(self):
        """The program that the server starts, from the beginning to the end. Everything is known, so it opens no website."""
        self.result(company("A", "a.com"))
        checks.save(self.data, {"a.com": OPEN})
        done = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "engine" / "checks.py"), f"--job={self.JOB}", "--rows=0", f"--data-dir={self.data}"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        status = checks.status(self.data, self.JOB)
        self.assertEqual((status["state"], status["notices"]), ("done", []))

    def test_findings_in_words(self):
        bad = {**OPEN, "phones": False, "warning": True, "made": "Wix", "analytics": True}
        self.assertEqual((website.problems(bad), website.uses(bad)), (["Security warning", "Not made for phones"], ["Wix", "Google Analytics"]))
        self.assertEqual((website.problems(OPEN), website.uses(OPEN)), ([], []))
        self.assertEqual((website.problems({"state": "gone"}), website.problems({"state": "refused"})), (["No longer exists"], []))
        self.assertEqual(website.count_choices([None, None]), [])
        self.assertEqual([(x["name"], x["count"]) for x in website.count_choices([bad, OPEN, {"state": "gone"}, None])], [
            ("No longer exists", 1), ("Security warning", 1), ("Not made for phones", 1), ("No Google Analytics", 1), ("No Facebook pixel", 2),
            ("Made with Wix", 1), ("Works", 2), ("Not checked yet", 1)])


if __name__ == "__main__":
    unittest.main()
