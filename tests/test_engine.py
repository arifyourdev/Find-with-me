"""Tests for the search engine. They need no internet."""
import csv
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "engine")]
import company_finder as cf  # noqa: E402
import places  # noqa: E402
from sample_data import place, save_city  # noqa: E402

NCR = ["delhi", "noida", "greater-noida", "gurugram", "ghaziabad", "faridabad"]


def understood(text):
    p = cf.parse_request(text)
    return [c["id"] for c in p["cities"]], [t["id"] for t in p["types"]], p


class Config(unittest.TestCase):
    def test_every_code_exists_and_every_pattern_compiles(self):
        import duckdb
        con = duckdb.connect()
        for type_id, info in cf.types_config().items():
            self.assertTrue(info["codes"], type_id)
            for code in info["codes"] + info.get("weak_codes", []) + info.get("not_codes", []):
                self.assertIn(code, cf.categories(), type_id)
            for key in ("name", "weak_name", "not_name"):
                if key in info:
                    con.execute("SELECT regexp_matches('x', ?)", ["(?i)" + info[key]])

    def test_boxes_and_groups(self):
        cities = places.config()["cities"]
        for city in cities.values():
            w, s, e, n = city["bbox"]
            self.assertTrue(68 < w < e < 98 and 6 < s < n < 37, city["name"])
        self.assertEqual(places.config()["groups"]["delhi-ncr"]["cities"], NCR)

    def test_world(self):
        world, known = places.world(), places.cities()
        self.assertEqual(len(known), len(world["cities"]) + len(places.config()["cities"]))  # no id is used twice
        for city in known.values():
            w, s, e, n = city.bbox
            self.assertTrue(-181 < w < e < 181 and -90 < s < n < 90 and e - w < 3 and n - s < 1.1, city)
            self.assertRegex(city.id, r"^[a-z0-9-]+$")
            self.assertIn(city.country, world["countries"])
            self.assertTrue(not city.region or city.region in world["regions"], city)
        largest = [known[c].name for c in places.members(places.Meaning("country", "US"))]
        self.assertEqual((len(largest), largest[:3]), (10, ["New York", "Los Angeles", "Chicago"]))


class Parsing(unittest.TestCase):
    def test_example(self):
        cities, types, p = understood("list me all Delhi NCR Software and Digital Marketing companies")
        self.assertEqual((cities, types), (NCR, ["software", "digital-marketing"]))
        self.assertEqual(p["summary"], "Software, Digital Marketing | Delhi NCR")
        self.assertFalse(p["confirm"])

    def test_variations(self):
        for text, cities, types in [
            ("IT companies in Gurgaon", ["gurugram"], ["it-services"]),
            ("find it for me: plumbers in greater noida", ["greater-noida"], ["plumbing"]),
            ("Packers & Movers, Bangalore", ["bengaluru"], ["packers-movers"]),
            ("software firms in Delhi and Noida", ["delhi", "noida"], ["software"]),
            ("yoga studios in pune", ["pune"], ["cat:yoga_studio"]),
            ("LIST ALL SOFTWARE COMPANIES IN PUNE", ["pune"], ["software"]),
        ]:
            with self.subTest(text):
                self.assertEqual(understood(text)[:2], (cities, types))

    def test_missing_parts_are_asked_for(self):
        self.assertEqual(understood("software companies")[2]["questions"].keys(), set(["place"]))
        self.assertEqual(understood("companies in noida")[2]["questions"].keys(), set(["type"]))
        self.assertEqual(understood("hello")[2]["questions"].keys(), set(["place", "type"]))
        self.assertEqual(understood("schools in delhi")[2]["questions"].keys(), set(["type"]))

    def test_typo_is_suggested_not_assumed(self):
        cities, _, p = understood("software companies in dehli")
        self.assertEqual(cities, [])
        self.assertEqual(p["suggestions"][0]["items"], [{"id": "delhi", "label": "Delhi", "country": "India"}])
        for text, label in [("dentists in san fransisco", "San Francisco, California, USA"), ("dentists in Londn", "London, UK"),
                            ("hotels in Pariss", "Paris, France"), ("plumbers in Ahemdabad", "Ahmedabad")]:
            self.assertEqual([x["label"] for x in understood(text)[2]["suggestions"]], [label], text)
        self.assertEqual(understood("wedding photographers in udaipur")[2]["suggestions"], [])  # no word is bent into a place

    def test_places_abroad(self):
        for text, cities in [
            ("dentists in Austin, Texas", ["austin-tx-us"]), ("IT companies in London Ontario", ["london-ca"]),
            ("restaurants in LA", ["los-angeles-ca-us"]), ("plumbers in birmingham al", ["birmingham-al-us"]),
            ("software companies in São Paulo", ["sao-paulo-br"]), ("software companies in sao paulo", ["sao-paulo-br"]),
            ("hotels in Nice and Paris", ["nice-fr", "paris-fr"]), ("nice hotels in Paris", ["paris-fr"]),
            ("UK law firms in London", ["london-gb"]), ("cafes in Zuerich, Switzerland", ["zurich-ch"]),
            ("software companies in Berlin and Pune", ["berlin-de", "pune"]), ("best mobile shops in Pune", ["pune"]),
            ("salons in Greater London", ["london-gb"]), ("restaurants in Singapore", ["singapore-sg"]),
        ]:
            with self.subTest(text):
                found, types, p = understood(text)
                self.assertEqual((found, len(types), p["confirm"]), (cities, 1, False))

    def test_places_while_typing(self):
        for typed, first in [("bang", ["Bangladesh (10 biggest cities)", "Bangkok, Thailand"]), ("new y", ["New York, USA"]),
                             ("st p", ["Saint Petersburg, Russia"]), ("birmingham al", ["Birmingham, Alabama, USA"]),
                             ("la", ["Los Angeles, California, USA"]), ("münch", ["Munich, Germany"]), ("Washington, D.C.", ["Washington, D.C., USA"]),
                             ("lon", ["London, UK"]), ("bangalore", ["Bengaluru"]), ("rio brazil", ["Rio de Janeiro, Brazil"])]:
            self.assertEqual([x["label"] for x in places.suggest(typed)[:len(first)]], first, typed)
        self.assertEqual(len(places.suggest("s")), 8)
        self.assertEqual(places.suggest("..."), places.suggest(""))

    def test_countries_stand_for_their_biggest_cities(self):
        cities, _, p = understood("software companies in Germany")
        self.assertEqual((len(cities), cities[0], p["confirm"]), (10, "berlin-de", True))
        self.assertEqual(p["summary"], "Software | Germany (10 cities)")
        self.assertTrue(any("Germany is too large" in note and "10 biggest cities" in note for note in p["notes"]))
        self.assertEqual({places.cities()[c].region for c in understood("dentists in Texas")[0]}, {"US.TX"})
        self.assertIn("continent", understood("software companies in Europe")[2]["questions"]["place"])

    def test_names_with_several_meanings(self):
        cities, _, p = understood("dentists in Springfield")
        self.assertEqual((cities, p["confirm"], p["questions"]), ([], True, {"place": "Which Springfield do you mean?"}))
        self.assertEqual(p["choices"][0]["chosen"], "")
        self.assertIn("Springfield, Missouri, USA", [option["label"] for option in p["choices"][0]["options"]])
        cities, _, p = understood("dentists in London")
        self.assertEqual((cities, p["confirm"], p["choices"][0]["cities"]), (["london-gb"], False, ["london-gb"]))
        self.assertEqual([option["label"] for option in p["choices"][0]["options"]], ["London, Ontario, Canada"])

    def test_parts_of_a_city(self):
        for text, city, left_out in [("restaurants in Connaught Place, New Delhi", "delhi", "Connaught Place"),
                                     ("software companies in sector 62 noida", "noida", "sector 62"),
                                     ("interior designers in salt lake kolkata", "kolkata", "salt lake"),
                                     ("hotels near airport in delhi", "delhi", "airport"),
                                     ("restaurants near London Bridge", "london-gb", "Bridge")]:
            with self.subTest(text):
                cities, types, p = understood(text)
                self.assertEqual((cities, len(types)), ([city], 1))
                self.assertIn(f"I can only search whole cities, so I left out: {left_out}.", p["notes"])
        self.assertEqual(understood("hospitals in delhi")[1], ["hospitals"])

    def test_exclusion_needs_confirmation(self):
        self.assertTrue(understood("software in delhi except noida")[2]["confirm"])

    def test_without_a_website(self):
        for text in ("beauty salons in Noida without a website", "salons noida no website", "salons in noida website nahi hai",
                     "salons in Noida that do not have their own web site", "noida salons who doesn't have wesbites",
                     "salons in noida which are on google but website not available", "salons with no websites in noida"):
            with self.subTest(text):
                cities, types, p = understood(text)
                self.assertEqual((cities, types, p["without_website"], p["confirm"]), (["noida"], ["salons"], True, False))
                self.assertEqual(p["summary"], "Salons | Noida | no website")
                self.assertEqual(any("Google" in note for note in p["notes"]), "google" in text)
        for text in ("salons in noida", "salons in noida with website", "salons with a website not in noida",
                     "website designers in noida", "salons in noida except websites"):
            self.assertFalse(understood(text)[2]["without_website"], text)

    def test_google_question_asks_for_place_and_type(self):
        cities, types, p = understood("can we find those business who has list in google but does not have wesbites")
        self.assertEqual((cities, types, p["without_website"]), ([], [], True))
        self.assertEqual(p["questions"].keys(), {"place", "type"})
        self.assertEqual((len(p["notes"]), p["suggestions"]), (1, []))

    def test_every_type_must_be_asked_for(self):
        self.assertEqual(understood("all types of businesses in noida")[1], ["all"])
        self.assertEqual(understood("all types of software companies in noida")[1], ["software"])
        self.assertEqual(understood("list me all companies in noida")[1], [])

    def test_shops(self):
        for text, types in [("shops in noida", ["shops"]), ("jewellery showrooms in noida", ["jewellery"]), ("xyz shops in noida", []),
                            ("book shops in noida", ["cat:bookstore"]), ("chemists and kirana stores in noida", ["pharmacies", "grocery"])]:
            self.assertEqual(understood(text)[1], types, text)

    def test_bad_input(self):
        for text in ("", "   ", "x" * 301):
            with self.assertRaises(cf.FinderError):
                cf.parse_request(text)
        self.assertEqual(cf.tokenize("दिल्ली में"), ["दिल्ली", "में"])


class Websites(unittest.TestCase):
    def test_only_http_links_survive(self):
        for bad in ("javascript:alert(1)", "data:text/html,x", "ftp://a.com", "file:///etc/passwd", "http://", "", None,
                    "http://localhost", "http://1.2.3.4/", 'http://a.com/"><script>', "java\nscript:alert(1)", "not a site"):
            self.assertIsNone(cf.clean_url(bad), bad)
        self.assertEqual(cf.clean_url("www.Foo.com"), ("http://www.foo.com/", "foo.com"))
        self.assertEqual(cf.clean_url("https://foo.com/a?utm_source=x&id=2")[0], "https://foo.com/a?id=2")

    def test_domains(self):
        for host, domain in [("a.foo.com", "foo.com"), ("a.foo.co.in", "foo.co.in"), ("foo.in", "foo.in"),
                             ("shop.wixsite.com", "shop.wixsite.com"), ("in.linkedin.com", None), ("x.com", None),
                             ("netflix.com", "netflix.com"), ("company.indiamart.com", None),
                             ("shop.foo.co.uk", "foo.co.uk"), ("foo.com.br", "foo.com.br"), ("co.uk", None),
                             ("a.foo.kawasaki.jp", "a.foo.kawasaki.jp"), ("x.city.kawasaki.jp", "city.kawasaki.jp"),
                             ("foo.blogspot.co.uk", "foo.blogspot.co.uk"), ("blogspot.com", None), ("foo.github.io", "foo.github.io"),
                             ("www2.tripadvisor.fr", None), ("tripadvisor.foo.com", "foo.com"), ("foo.modoo.at", "foo.modoo.at"),
                             ("shop.xn--e1afmkfd.xn--p1ai", "xn--e1afmkfd.xn--p1ai"), ("foo.newending", "foo.newending")]:
            self.assertEqual(cf.domain_of(host), domain, host)

    def test_first_own_website_wins(self):
        self.assertEqual(cf.company_site(["https://facebook.com/foo", "https://foo.in"])[1], "foo.in")
        self.assertIsNone(cf.company_site(["https://facebook.com/foo"]))
        self.assertEqual(cf.company_site(["https://sites.google.com/view/Foo/home"])[1], "sites.google.com/view/foo")


class Exporting(unittest.TestCase):
    ROWS = [{"company": n, "website": f"https://{n}.in/", "domain": f"{n}.in", "phone": phone, "types": types, "cities": cities,
             "address": 'Say "hi", road'} for n, phone, types, cities in [
                ("b", "+2", ["Software"], ["Delhi", "Noida"]),
                ("A", "", ["Software", "Digital Marketing"], ["Noida"]),
                ("c", "+1", ["Digital Marketing"], ["Delhi"])]]

    def names(self, **view):
        return "".join(c["company"] for c in cf.select_companies(self.ROWS, **view))

    def test_contact_and_website_filters(self):
        site = {"state": "open", "made": "WordPress", "analytics": False, "pixel": True, "phones": False, "warning": False}
        rows = [{**self.ROWS[0], "email": "b@b.in"}, {**self.ROWS[1], "site": site, "links": {"x": "https://x.com/a"}},
                {**self.ROWS[2], "site": {"state": "gone"}}]
        for view, expected in (({"contact": "With email"}, "b"), ({"contact": "With phone"}, "bc"), ({"contact": "With social media"}, "A"),
                               ({"site": "No longer exists"}, "c"), ({"site": "Not checked yet"}, "b"), ({"site": "Works"}, "A"),
                               ({"site": "Not made for phones"}, "A"), ({"site": "No Google Analytics"}, "A"),
                               ({"site": "No Facebook pixel"}, ""), ({"site": "Made with WordPress"}, "A"), ({"site": "nonsense"}, "")):
            self.assertEqual("".join(c["company"] for c in cf.select_companies(rows, **view)), expected, view)

    def test_most_followers_first(self):
        rows = [{"company": name, "followers": followers} for name, followers in (
            ("a", {"instagram": 900}), ("b", {}), ("c", {"instagram": 12000}), ("d", {"instagram": 0, "youtube": 5}))] + [{"company": "e"}]
        order = lambda **view: "".join(c["company"] for c in cf.select_companies(rows, **view))  # noqa: E731
        self.assertEqual(order(sort="instagram", descending=True), "cadbe")  # as numbers, and zero is a number
        self.assertEqual(order(sort="instagram"), "dacbe")
        self.assertEqual(order(sort="youtube"), "dabce")

    def test_sort_and_filter(self):
        self.assertEqual(self.names(), "Abc")
        self.assertEqual(self.names(descending=True), "cbA")
        self.assertEqual((self.names(sort="phone"), self.names(sort="phone", descending=True)), ("cbA", "bcA"))  # blanks last
        self.assertEqual(self.names(city="Noida", company_type="Digital Marketing"), "A")
        self.assertEqual(self.names(city="Nowhere"), "")
        odd = [{"company": name} for name in ("#B", "...", "a", "1")]
        self.assertEqual("".join(c["company"] for c in cf.select_companies(odd)), "...1a#B")
        accents = [{"company": name} for name in ("Zoe", "Émile", "Oslo", "Ömer")]
        self.assertEqual([c["company"] for c in cf.select_companies(accents)], ["Émile", "Ömer", "Oslo", "Zoe"])

    def test_csv(self):
        for cell in ("=1+1", "+91 98", "-5", "@SUM(A1)", "\t=1", "\r=1", "\n=1"):
            self.assertEqual(cf.safe_cell(cell), "'" + cell)
        for cell in ("Acme", "", "a=b"):
            self.assertEqual(cf.safe_cell(cell), cell)
        handle = io.StringIO(newline="")
        site = {"state": "open", "made": "Wix", "analytics": True, "pixel": False, "phones": True, "warning": True}
        checked = {**self.ROWS[0], "email": "b@b.in", "links": {"instagram": "https://www.instagram.com/b/", "x": "https://x.com/b"},
                   "followers": {"instagram": 1200}, "site": site}
        cf.write_csv(handle, [*self.ROWS[:1], checked, {**self.ROWS[1], "site": {"state": "gone"}}])
        self.assertEqual(list(csv.reader(io.StringIO(handle.getvalue()))), [
            ["Company", "Website", "Phone", "Email", "Type", "City", "Address", "Instagram", "Instagram followers", "Facebook", "YouTube",
             "YouTube subscribers", "LinkedIn", "X", "TikTok", "Website check", "Made with", "Google Analytics", "Facebook pixel",
             "Made for phones"],
            ["b", "https://b.in/", "'+2", "", "Software", "Delhi, Noida", 'Say "hi", road', *[""] * 13],
            ["b", "https://b.in/", "'+2", "b@b.in", "Software", "Delhi, Noida", 'Say "hi", road', "https://www.instagram.com/b/", "1200",
             "", "", "", "", "https://x.com/b", "", "Works, Security warning", "Wix", "yes", "no", "yes"],
            ["A", "https://A.in/", "", "", "Software, Digital Marketing", "Noida", 'Say "hi", road', *[""] * 8, "No longer exists", *[""] * 4]])

    def test_csv_without_websites(self):
        row = {"company": "Rani & Co", "website": "", "domain": "", "phone": "+2", "types": ["Salons"], "cities": ["Noida"],
               "address": "1 Road, Noida, 201301", "page": "https://facebook.com/1"}
        handle = io.StringIO(newline="")
        cf.write_csv(handle, [row], without_website=True)
        self.assertEqual(list(csv.reader(io.StringIO(handle.getvalue()))), [
            ["Company", "Phone", "Email", "Type", "City", "Address", "Instagram", "Instagram followers", "Facebook", "YouTube",
             "YouTube subscribers", "LinkedIn", "X", "TikTok", "Other page", "Look up on Google"],
            ["Rani & Co", "'+2", "", "Salons", "Noida", "1 Road, Noida, 201301", *[""] * 8, "https://facebook.com/1",
             "https://www.google.com/maps/search/?api=1&query=Rani+%26+Co%2C+Noida+201301"]])
        self.assertTrue(cf.google_link({**row, "address": "Shop 8, Noida, UP 201304, Noida"}).endswith("Noida+201304"))
        self.assertTrue(cf.google_link({**row, "address": "Noida"}).endswith("%2C+Noida"))
        self.assertTrue(cf.google_link({**row, "near": "Irving 75039"}).endswith("%2C+Irving+75039"))


class Memory(unittest.TestCase):
    def test_threads_fit_into_the_memory_limit(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(cf.os, "cpu_count", return_value=64):
            for limit, threads in ((256, 2), (1024, 8), (16384, 64)):
                with mock.patch.object(cf, "MEMORY_MB", limit):
                    con = cf.connect(Path(folder))
                    self.assertEqual(con.execute("SELECT current_setting('threads')").fetchone(), (threads,))
                    con.close()


class Searching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.tmp.name)
        rows = [
            place(1, "Alpha Software", "https://alpha.com", conf=0.5, phone=None, email="Info@Alpha.com", social="https://facebook.com/123456789"),
            place(2, "Alpha Software Pvt Ltd", "http://www.alpha.com/noida", conf=0.8, email="alpha@gmail.com"),
            place(3, "Alpha Digital", "https://alpha.com", "marketing_agency", conf=0.3, email="sales@alpha.com", social="https://twitter.com/alpha"),
            place(4, "Only Facebook", "https://facebook.com/x"),
            place(5, "Code Training Institute", "https://codett.com"),
            place(6, "Some School", "https://someschool.in", "specialty_school"),
            place(7, "Weak Record", "https://weak.com", conf=0.05),
            place(8, "Out Of Town", "https://out.com", locality="Sonipat"),
            place(9, "Delhi Soft", "https://delhisoft.com", locality="New Delhi"),
            place(10, "Beta Infotech", "https://beta.in", None, email="beta@gamil.com"),
            place(11, "School ERP Software", "https://erp.in"),
            place(12, "Laptop Repair Software", "https://fix.in"),
            place(13, "=HYPERLINK(1)", "https://formula.in"),
            place(14, "Bad Link", "javascript:alert(1)"),
            place(15, "Bank Software Branch", "https://bank.com"),
            *[place(100 + n, f"Bank Branch {n}", "https://bank.com", "bank") for n in range(20)],
        ]
        save_city(cls.data, "noida", rows)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_rules(self):
        with mock.patch.object(cf, "latest_release", side_effect=AssertionError("must use the saved copy")):
            result = cf.search(self.data, ["noida"], ["software", "digital-marketing"])
        self.assertEqual([c["domain"] for c in result["companies"]], ["formula.in", "alpha.com", "beta.in", "erp.in"])
        alpha = result["companies"][1]
        self.assertEqual(alpha["company"], "Alpha Software Pvt Ltd")
        self.assertEqual(alpha["types"], ["Software", "Digital Marketing"])
        self.assertEqual(alpha["email"], "info@alpha.com")  # its own domain before gmail, and the surer place first
        self.assertEqual(alpha["links"], {"facebook": "https://www.facebook.com/123456789", "x": "https://x.com/alpha"})
        self.assertEqual((result["companies"][2]["email"], result["companies"][2]["links"]), ("", {}))  # misspelt

    def test_no_results_is_empty_not_invented(self):
        result = cf.search(self.data, ["noida"], ["solar"])
        self.assertEqual((result["count"], result["companies"]), (0, []))

    def test_old_copy_is_used_when_the_download_fails(self):
        with mock.patch.object(cf, "latest_release", return_value="2026-02-01.0"), mock.patch.object(cf, "data_files", return_value={}), \
                mock.patch.object(cf, "download_city", side_effect=OSError("offline")):
            result = cf.search(self.data, ["noida"], ["software"], refresh=True)
            self.assertIn("Noida", result["notices"][0])
            with self.assertRaisesRegex(cf.FinderError, "download failed for Delhi"):
                cf.search(self.data, ["delhi"], ["software"])

    def test_offline_message(self):
        with mock.patch.object(cf.urllib.request, "urlopen", side_effect=OSError("offline")):
            with self.assertRaisesRegex(cf.FinderError, "internet connection"):
                cf.search(self.data, ["delhi"], ["software"])

    def test_job_reports_errors(self):
        job = "a" * 32
        with mock.patch.object(cf, "latest_release", side_effect=RuntimeError("boom")):
            cf.run_job(self.data, job, ["delhi"], ["software"], False)
        status = json.loads((self.data / "jobs" / f"{job}.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertNotIn("boom", status["message"])

    def test_works_without_a_home_folder(self):
        # Apache on Linux starts programs without HOME, and DuckDB then refuses to install extensions.
        con = cf.connect(self.data)
        home = con.execute("SELECT current_setting('home_directory')").fetchone()[0]
        con.close()
        self.assertEqual(Path(home), self.data)

    def test_more_data_than_memory(self):
        con = cf.connect(self.data)
        con.execute("SET memory_limit = '30MB'")
        self.assertEqual(con.execute("SELECT count(*) FROM (SELECT DISTINCT 'a long name ' || range FROM range(1000000))").fetchone(), (1000000,))
        con.close()

    def test_lock(self):
        a, b = cf.CityLock(self.data, "noida"), cf.CityLock(self.data, "noida")
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        a.release()
        self.assertTrue(b.acquire())
        b.release()

    def test_copy_in_an_older_format_is_downloaded_again(self):
        _, meta = cf.cache_paths(self.data, "noida")
        saved = meta.read_text(encoding="utf-8")
        try:
            cf.write_json(meta, {**json.loads(saved), "format": cf.CACHE_FORMAT - 1})
            self.assertIsNone(cf.cached_info(self.data, "noida"))
        finally:
            meta.write_text(saved, encoding="utf-8")
        self.assertTrue(cf.cached_info(self.data, "noida")["fresh"])

    def test_short_break_in_the_connection(self):
        def execute(sql):
            if "COPY" in sql:
                raise OSError("Could not resolve hostname")

        waits, con = [], mock.Mock(execute=execute)
        with mock.patch.object(cf, "connect", return_value=con), mock.patch.object(cf.time, "sleep", waits.append), \
                self.assertRaises(OSError):
            cf.download_city(self.data, "delhi", "2026-01-01.0", {"a.parquet": [[77, 28, 78, 29]]})
        self.assertEqual((waits, con.close.call_count), ([3, 10, 30], 4))

    def test_only_the_newest_results_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cf, "JOBS_KEPT", 2):
            for n in range(4):
                path = cf.job_path(Path(tmp), f"{n:032x}", ".result.json")
                path.write_text("{}")
                os.utime(path, (time.time() - 100 + n,) * 2)
            cf.tidy_and_count_jobs(Path(tmp))
            self.assertEqual(sorted(int(p.name[:32], 16) for p in cf.jobs_folder(Path(tmp)).iterdir()), [2, 3])

    def test_unknown_ids_are_rejected(self):
        for cities, types in ((["x' OR 1=1"], ["software"]), (["noida"], ["cat:nope"]), (["noida"], ["cat:college_university"]),
                              ([], ["software"]), (["noida"], []), (list(places.cities())[:cf.MAX_CITIES + 1], ["software"])):
            with self.assertRaises(cf.FinderError):
                cf.search(self.data, cities, types)


class Abroad(unittest.TestCase):
    """Dallas and Irving overlap: Irving lies in the box of Dallas."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.tmp.name)

        def texas(i, name, site, category="software_development", locality="Dallas", **more):
            return place(i, name, site, category, locality, **{"lon": -96.8, "lat": 32.78, "postcode": "75201", "region": "TX", **more})

        irving = [texas(1, "Irving Soft", "https://irving.com", locality="Irving", postcode="75039", lon=-96.95, lat=32.81)]
        save_city(cls.data, "irving-tx-us", irving)
        save_city(cls.data, "dallas-tx-us", irving + [
            texas(2, "Dallas Soft", "https://dallas.com"), texas(3, "Émile Apps", "https://emile.com", locality="Plano"),
            texas(4, "College Street Software", "https://college.com"),    # a street, not a college
            texas(5, "Institut Digital", "https://institut-digital.com"),  # abroad this word alone says nothing
            texas(6, "Software Academy", "https://academy.example.org"), texas(7, "Dallas Software Lab", "https://lab.dallas.edu"),
            texas(8, "Code Camp", "https://camp.com", "specialty_school"),
        ])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_overlapping_cities(self):
        result = cf.search(self.data, ["dallas-tx-us", "irving-tx-us"], ["software"])
        self.assertEqual([(c["company"], c["cities"], c["address"]) for c in result["companies"]], [
            ("College Street Software", ["Dallas"], "1 Road, Dallas, TX, 75201"), ("Dallas Soft", ["Dallas"], "1 Road, Dallas, TX, 75201"),
            ("Émile Apps", ["Dallas"], "1 Road, Plano, TX, 75201"), ("Institut Digital", ["Dallas"], "1 Road, Dallas, TX, 75201"),
            ("Irving Soft", ["Irving"], "1 Road, Irving, TX, 75039")])
        self.assertEqual((result["cities"], result["summary"]),
                         (["Dallas", "Irving"], "Software | Dallas, Texas, USA; Irving, Texas, USA"))
        self.assertTrue(cf.google_link(result["companies"][-1]).endswith("Irving+Soft%2C+Irving+75039"))
        self.assertEqual(cf.search(self.data, ["dallas-tx-us"], ["software"])["companies"][-1]["cities"], ["Dallas"])

    def test_result_that_is_too_large(self):
        with mock.patch.object(cf, "MAX_RESULTS", 2):
            for without in (False, True):
                result = cf.search(self.data, ["dallas-tx-us"], ["software"], without)
                self.assertEqual((result["count"], len(result["notices"])), (0, 0) if without else (2, 1))

    def test_note_for_countries_with_little_data(self):
        self.assertEqual(cf.search(self.data, ["dallas-tx-us"], ["software"])["notices"], [])
        with mock.patch.object(places, "THIN", {"US", "CN"}):
            self.assertIn("for USA is thin", cf.search(self.data, ["dallas-tx-us"], ["software"])["notices"][0])


class Downloading(unittest.TestCase):
    """The real download, from a small local file in the format of Overture Maps."""

    ROWS = [("same country", "US", "CA", "open"), ("other spelling", "US", "US-CA", None), ("across the border", "MX", "BCN", "open"),
            ("other state", "US", "NV", "open"), ("closed", "US", "CA", "permanently_closed"), ("no country", None, None, None),
            ("disputed", "XX", "CA", None), ("Kosovo", "XK", None, None), ("closed for now", "US", "CA", "temporarily_closed")]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.source = Path(tmp.name), Path(tmp.name) / "source"
        self.source.mkdir()
        connect = cf.connect
        for name, value in (("connect", lambda data_dir, remote=False: connect(data_dir)),
                            ("S3_PATH", self.source.as_posix() + "/{release}-*.parquet")):
            patch = mock.patch.object(cf, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def release(self, name, lon, lat, status=True, emails=True):
        """Write one data file with all the rows at one spot."""
        con = cf.connect(self.data)
        con.execute("CREATE TABLE rows AS SELECT unnest(?::VARCHAR[]) AS n, unnest(?::VARCHAR[]) AS c, unnest(?::VARCHAR[]) AS r, "
                    "unnest(?::VARCHAR[]) AS o", [list(column) for column in zip(*self.ROWS)])
        con.execute(f"""COPY (SELECT n AS id, {{'primary': n}} AS names, ['https://a.com'] AS websites, NULL::VARCHAR[] AS socials,
                {"['a@a.com'] AS emails," if emails else ""}
                NULL::VARCHAR[] AS phones, [{{'freeform': '1 Road', 'locality': 'Town', 'region': r, 'postcode': '1', 'country': c}}] AS addresses,
                {{'primary': 'bank', 'hierarchy': ['services_and_business', 'bank']}} AS taxonomy, 'bank' AS basic_category, 0.9 AS confidence,
                {{'xmin': {lon}::FLOAT, 'xmax': {lon}::FLOAT, 'ymin': {lat}::FLOAT, 'ymax': {lat}::FLOAT}} AS bbox
                {", o AS operating_status" if status else ""} FROM rows)
            TO '{(self.source / f"{name}.parquet").as_posix()}' (FORMAT parquet)""")
        con.close()

    def names(self, city):
        path = cf.cache_paths(self.data, city)[0].as_posix()
        con = cf.connect(self.data)
        found = {name for name, in con.execute(f"SELECT name FROM read_parquet('{path}')").fetchall()}
        con.close()
        return found

    def test_country_state_and_closed_places(self):
        self.release("2026-01-01.0-a", -117.1, 32.7)
        self.release("2026-01-01.0-b", 77.2, 28.6)
        files = cf.data_files(self.data, "2026-01-01.0")
        self.assertEqual([Path(name).name for name in files], ["2026-01-01.0-a.parquet", "2026-01-01.0-b.parquet"])
        self.assertAlmostEqual(next(iter(files.values()))[0][0], -117.1, 3)
        for city in ("san-diego-ca-us", "tijuana-mx", "delhi"):
            cf.download_city(self.data, city, "2026-01-01.0", files)
            self.assertTrue(cf.cached_info(self.data, city)["fresh"])
        everywhere = {"no country", "disputed"}
        self.assertEqual(self.names("san-diego-ca-us"), everywhere | {"same country", "other spelling", "closed for now"})
        self.assertEqual(self.names("delhi"), {row[0] for row in self.ROWS} - {"closed"})  # our own cities have no such filter

    def test_index_is_saved_and_replaced(self):
        self.release("2026-01-01.0-a", 77.2, 28.6)
        self.release("2026-02-01.0-a", 77.2, 28.6)
        first = cf.data_files(self.data, "2026-01-01.0")
        with mock.patch.object(cf, "connect", side_effect=AssertionError("must use the saved copy")):
            self.assertEqual(cf.data_files(self.data, "2026-01-01.0"), first)
        cf.data_files(self.data, "2026-02-01.0")
        self.assertEqual([path.name for path in (self.data / "cache").glob("index-*")], ["index-2026-02-01.0.json"])

    def test_release_without_the_field_for_closed_places(self):
        self.release("2026-01-01.0-a", 77.2, 28.6, status=False)
        cf.download_city(self.data, "delhi", "2026-01-01.0", cf.data_files(self.data, "2026-01-01.0"))
        self.assertEqual(len(self.names("delhi")), len(self.ROWS))

    def test_emails_are_saved_when_the_release_has_them(self):
        for release, emails in (("2026-01-01.0", True), ("2026-02-01.0", False)):
            self.release(f"{release}-a", 77.2, 28.6, emails=emails, status=emails)
            cf.download_city(self.data, "delhi", release, cf.data_files(self.data, release))
            self.assertTrue(all((c["email"] == "a@a.com") == emails for c in cf.search(self.data, ["delhi"], ["all"])["companies"]))


class WithoutWebsite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.tmp.name)

        def salon(i, name, site=None, phone=None, **more):
            return place(i, name, site, "beauty_salon", phone=phone, **more)

        save_city(cls.data, "noida", [
            salon(1, "Rani Salon", phone="+91 98110 00001", social="https://justdial.com/rani"),
            salon(2, "RANI SALON Pvt. Ltd.", social="https://www.facebook.com/123456789", email="rani@gmail.com"),  # listed twice: same name and postcode
            salon(3, "Rani Beauty", phone="098110 00001"),                          # listed twice: same phone number
            salon(4, "Rani Salon", postcode="201304"),                              # another one elsewhere
            salon(5, "Only Instagram", "https://instagram.com/Only_Insta", "+919811000005"),
            salon(6, "Has Website", "https://has.in", "+919811000006"),
            salon(7, "Has Website", phone="+919811000007", postcode="201304"),      # website known from number 6
            salon(8, "New Name", phone="+919811000006"),                            # the same, by phone number
            salon(9, "Doubtful", conf=0.4),
            salon(10, "Hair Academy"),
            salon(11, "Sector 52 Metro Station"),
            salon(12, "Out Of Town", locality="Sonipat"),
            *[salon(20 + n, f"Looks {n}", "https://looks.in") for n in range(4)],
            salon(30, "Looks Sector 18"),                                           # branch of a brand with a website
            *[salon(40 + n, f"Hotel {n}", "https://www.oyorooms.com/1") for n in range(4)],  # chain page
            *[salon(50 + n, f"Hotel Rose {n}", phone="+911246201611") for n in range(12)],   # number of a call centre
            *[salon(70 + n, "Quick Cuts", postcode=str(201000 + n)) for n in range(11)],     # chain without a website
            place(90, "Rani Software", None, phone="+919811000090"),
        ])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_rules(self):
        result = cf.search(self.data, ["noida"], ["salons"], without_website=True)
        roses = [c for c in result["companies"] if c["company"].startswith("Hotel Rose")]
        others = [c for c in result["companies"] if c not in roses]
        self.assertEqual([(c["company"], c["phone"], c["email"], c["links"], c["page"]) for c in others], [
            ("Only Instagram", "+919811000005", "", {"instagram": "https://www.instagram.com/only_insta/"}, ""),
            ("Rani Salon", "+91 98110 00001", "rani@gmail.com", {"facebook": "https://www.facebook.com/123456789"}, "https://justdial.com/rani"),
            ("Rani Salon", "", "", {}, "")])
        self.assertEqual((len(roses), {c["phone"] for c in roses}), (12, {""}))
        self.assertEqual(result["summary"], "Salons | Noida | no website")

    def test_every_type(self):
        result = cf.search(self.data, ["noida"], ["software", "all"], without_website=True)
        self.assertEqual(result["types"], ["Beauty Salon", "Software Development"])
        self.assertIn("Rani Software", [c["company"] for c in result["companies"]])
        self.assertEqual(result["count"], sum(c["types"] == ["Beauty Salon"] for c in result["companies"]) + 1)

    def test_other_searches_are_not_affected(self):
        result = cf.search(self.data, ["noida"], ["salons"])
        self.assertEqual([c["domain"] for c in result["companies"]], ["has.in", "looks.in"])


if __name__ == "__main__":
    unittest.main()
