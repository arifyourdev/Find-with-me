"""Tests for the web server, over real HTTP. They need no internet."""
import csv
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
import uvicorn  # noqa: E402

import server  # noqa: E402
from sample_data import place, save_city  # noqa: E402

cf = server.cf
OWN = {"X-Requested-With": "company-finder"}


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = server.DATA_DIR = Path(cls.tmp.name).resolve()
        cls.web = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=0, log_level="critical"))
        cls.thread = threading.Thread(target=cls.web.run, daemon=True)
        cls.thread.start()
        while not cls.web.started:
            time.sleep(0.01)
        cls.base = "http://127.0.0.1:%d" % cls.web.servers[0].sockets[0].getsockname()[1]

    @classmethod
    def tearDownClass(cls):
        cls.web.should_exit = True
        cls.thread.join(10)
        cls.tmp.cleanup()

    def request(self, path, body=None, headers=OWN):
        """(status, headers, body); a body that is not bytes is sent as JSON."""
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        headers = {**headers, **({"Content-Type": "application/json"} if data is not None and "Content-Type" not in headers else {})}
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data, headers), timeout=20) as answer:
                return answer.status, answer.headers, answer.read()
        except urllib.error.HTTPError as answer:
            with answer:
                return answer.code, answer.headers, answer.read()

    def api(self, path, body=None, expect=200, **options):
        status, _, answer = self.request("/api/" + path, body, **options)
        self.assertEqual(status, expect, answer[:300])
        answer = json.loads(answer)
        if expect != 200:
            self.assertTrue(answer["message"])
        return answer


class Requests(ServerCase):
    def test_page_and_headers(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'<div id="root">', body)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual((headers["X-Content-Type-Options"], headers["Cache-Control"]), ("nosniff", "no-cache"))
        script = body.decode().split('src="')[1].split('"')[0]
        self.assertEqual(self.request(script)[1].get_content_type(), "text/javascript")

    def test_private_files_are_not_served(self):
        for path in ("/server.py", "/engine/company_finder.py", "/data/cache/noida.json", "/../server.py", "/..%2f..%2fserver.py",
                     "/%2e%2e/%2e%2e/server.py", "/assets/..%5c..%5c..%5cserver.py", "/docs", "/openapi.json"):
            self.assertEqual(self.request(path)[0], 404, path)

    def test_request_text_arrives_unchanged(self):
        for text in ("quotes \" ' and \\ slash\\", "x & echo hi > file", "$(touch x) `touch x`; rm -rf /", "%PATH% ^ | <b>",
                     "--refresh --csv=x.csv", "दिल्ली software", "null \x00 byte"):
            self.assertEqual(self.api("parse", {"text": text})["text"], text)

    def test_example(self):
        answer = self.api("parse", {"text": "list me all Delhi NCR Software and Digital Marketing companies"})
        self.assertEqual((answer["summary"], answer["confirm"]), ("Software, Digital Marketing | Delhi NCR", False))
        self.assertEqual(len(self.api("options")["groups"][0]["cities"]), 6)

    def test_places_while_typing(self):
        listed = [x["label"] for x in self.api("places")]
        self.assertEqual(listed[:4], ["Delhi NCR", "Mumbai Region", "Chandigarh Tricity", "USA (10 biggest cities)"])
        self.assertEqual(len(listed), 53)
        self.assertLessEqual({"India (10 biggest cities)", "Germany (10 biggest cities)", "Singapore"}, set(listed))
        first = self.api("places?q=austin%20te")[0]
        self.assertEqual(first, {"label": "Austin, Texas, USA", "cities": [{"id": "austin-tx-us", "label": "Austin, Texas, USA", "country": "USA"}]})
        self.assertEqual(self.api("places?q=germ")[0]["label"], "Germany (10 biggest cities)")
        self.assertEqual(self.api("places?q=zzzz"), [])
        self.api("places?q=" + "x" * 101, expect=422)

    def test_other_websites_cannot_start_searches(self):
        body = json.dumps({"cities": ["noida"], "types": ["software"]}).encode()
        for kind in ("text/plain", "application/json", "application/x-www-form-urlencoded"):
            self.api("search", body, 403, headers={"Content-Type": kind})
        self.assertEqual(self.request("/api/search")[0], 404)  # opening the address does nothing

    def test_bad_input_is_explained_and_never_crashes(self):
        for body in ({}, [], {"text": 5}, {"text": ["x"]}, {"text": None}, b"{broken", {"text": "x" * 5001}, {"text": "\ud800"}):
            self.api("parse", body, 422)
        for body in (b"\xff", {"text": ""}, {"text": "x" * 301}):
            self.api("parse", body, 400)
        for cities, types in (([], ["software"]), (["noida"], []), (["x' OR 1=1"], ["software"]), (["../x"], ["software"]),
                              (["noida"], ["cat:nope"]), (["noida"], ["cat:college_university"])):
            self.api("search", {"cities": cities, "types": types}, 400)
        self.api("search", {"cities": "noida", "types": "software"}, 422)

    def test_unknown_jobs(self):
        for job in ("0" * 32, "a" * 31, "A" * 32, "..%5c..%5cserver", "a" * 32 + "%0a"):
            for path in (f"jobs/{job}", f"jobs/{job}/results", f"jobs/{job}/csv", *[f"jobs/{job}/check"] * (job != "0" * 32)):
                self.api(path, expect=400)
        self.api(f"jobs/{'0' * 32}/results?sort=nonsense", expect=422)
        self.api(f"jobs/{'0' * 32}/results?limit=0", expect=422)
        self.api(f"jobs/{'0' * 32}/results?contact=nonsense", expect=422)
        self.assertEqual(self.api(f"jobs/{'0' * 32}/check"), {"state": "none"})
        self.api(f"jobs/{'0' * 32}/check", {}, 400)

    def test_unexpected_errors_reveal_nothing(self):
        with mock.patch.object(cf, "options", side_effect=RuntimeError("secret detail")):
            self.assertNotIn("secret", self.api("options", expect=500)["message"])


class Jobs(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rows = [place(n, f"Soft {n:03}", f"https://soft{n}.in", phone=f"+91{n}") for n in range(150)]
        rows += [place(900, "=Evil <b>", "https://evil.in", "marketing_agency", phone=None),
                 place(901, "=Rani & <b>", None, phone="+919811000001", social="https://facebook.com/123456789", email="rani@gmail.com")]
        save_city(cls.data, "noida", rows)

    def finish(self, job):
        for _ in range(200):
            status = self.api(f"jobs/{job}")
            if status["state"] != "running":
                return status
            time.sleep(0.1)
        self.fail("the search did not finish")

    def test_search_from_start_to_csv(self):
        job = self.api("search", {"cities": ["noida"], "types": ["software", "digital-marketing"]})["job"]
        status = self.finish(job)
        self.assertEqual((status["state"], status["count"]), ("done", 151), status)

        everything = self.api(f"jobs/{job}/results")
        self.assertEqual((everything["total"], everything["matching"], len(everything["companies"])), (151, 151, 100))
        self.assertEqual(everything["types"], [{"name": "Software", "count": 150}, {"name": "Digital Marketing", "count": 1}])
        self.assertEqual(everything["summary"], "Software, Digital Marketing | Noida")
        self.assertEqual(len(self.api(f"jobs/{job}/results?limit=200")["companies"]), 151)

        view = "city=Noida&type=Software&sort=phone&dir=desc"
        table = self.api(f"jobs/{job}/results?{view}&limit=1000")["companies"]
        _, headers, body = self.request(f"/api/jobs/{job}/csv?{view}")
        self.assertTrue(body.startswith(b"\xef\xbb\xbf"))
        self.assertIn("attachment", headers["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))[1:]
        self.assertEqual([row[1] for row in rows], [c["website"] for c in table])
        self.assertEqual(len(rows), 150)

        only = self.request(f"/api/jobs/{job}/csv?type=Digital%20Marketing")[2].decode("utf-8-sig")
        self.assertIn("'=Evil <b>", only)
        self.assertEqual(self.api(f"jobs/{job}/results?city=Nowhere")["matching"], 0)

    def test_without_a_website(self):
        job = self.api("search", {"cities": ["noida"], "types": ["software"], "without_website": True})["job"]
        self.assertEqual(self.finish(job)["count"], 1)
        answer = self.api(f"jobs/{job}/results")
        self.assertEqual((answer["without_website"], answer["summary"]), (True, "Software | Noida | no website"))
        rani = answer["companies"][0]
        self.assertEqual((rani["company"], rani["phone"], rani["email"]), ("=Rani & <b>", "+919811000001", "rani@gmail.com"))
        self.assertEqual((rani["page"], rani["links"]), ("", {"facebook": "https://www.facebook.com/123456789"}))
        self.assertEqual(rani["google"], "https://www.google.com/maps/search/?api=1&query=%3DRani+%26+%3Cb%3E%2C+Noida+201301")
        _, headers, body = self.request(f"/api/jobs/{job}/csv")
        self.assertIn("without-website-", headers["Content-Disposition"])
        head, row = csv.reader(io.StringIO(body.decode("utf-8-sig")))
        self.assertEqual((head[0], head[-1], row[0], row[-1]), ("Company", "Look up on Google", "'=Rani & <b>", rani["google"]))

    def test_check_from_start_to_csv(self):
        job = self.api("search", {"cities": ["noida"], "types": ["software"]})["job"]
        self.finish(job)
        before = self.api(f"jobs/{job}/results")
        self.assertEqual((before["sites"], before["numbers"], before["to_check"], before["check_limit"]), ([], [], 150, 200))
        self.assertEqual(before["missing_keys"], ["youtube", "instagram"])
        self.assertEqual(before["contacts"], [{"name": "With email", "count": 0}, {"name": "With phone", "count": 150},
                                              {"name": "With social media", "count": 0}])

        self.api(f"jobs/{job}/check", {}, 403, headers={})  # other websites cannot start a check
        self.assertEqual(self.api(f"jobs/{job}/check")["state"], "none")
        with mock.patch.object(cf.subprocess, "Popen") as popen:
            self.assertEqual(self.api(f"jobs/{job}/check?sort=company&dir=desc&city=Noida", {})["state"], "running")
        self.assertIn(f"--job={job}", popen.call_args.args[0])
        cf.job_path(self.data, job, server.checks.ENDING).unlink()

        instagram = "https://www.instagram.com/soft7/"
        server.checks.save(self.data, {
            "soft7.in": {"state": "open", "made": "WordPress", "analytics": True, "pixel": False, "phones": False, "warning": False,
                         "email": "info@soft7.in", "links": {"instagram": instagram}},
            "soft8.in": {"state": "gone", "links": {}}, instagram: {"followers": 4321}})
        after = self.api(f"jobs/{job}/results?sort=instagram&dir=desc")
        first = after["companies"][0]
        self.assertEqual((first["email"], first["links"], first["followers"]), ("info@soft7.in", {"instagram": instagram}, {"instagram": 4321}))
        self.assertEqual(first["site"], {"problems": ["Not made for phones"], "uses": ["WordPress", "Google Analytics"], "unknown": False})
        self.assertEqual((after["numbers"], after["to_check"], after["contacts"][0]["count"]), (["instagram"], 148, 1))
        self.assertEqual(after["sites"][0], {"name": "No longer exists", "count": 1})
        gone = self.api(f"jobs/{job}/results?site=No%20longer%20exists")
        self.assertEqual(([c["domain"] for c in gone["companies"]], gone["to_check"]), (["soft8.in"], 0))
        self.assertIn("checked already", self.api(f"jobs/{job}/check?site=No%20longer%20exists", {}, 400)["message"])

        rows = list(csv.DictReader(io.StringIO(self.request(f"/api/jobs/{job}/csv?contact=With%20email")[2].decode("utf-8-sig"))))
        self.assertEqual([(row["Email"], row["Instagram followers"], row["Website check"], row["Made for phones"]) for row in rows],
                         [("info@soft7.in", "4321", "Works", "no")])

    def test_results_from_before_this_choice_existed(self):
        job = "b" * 32
        cf.write_json(cf.job_path(self.data, job, ".result.json"), {
            "summary": "x", "types": [], "cities": [], "releases": [], "notices": [], "count": 1, "companies": [
                {"company": "Old", "website": "https://old.in/", "domain": "old.in", "phone": "", "types": [], "cities": [], "address": ""}]})
        answer = self.api(f"jobs/{job}/results?sort=email")
        self.assertEqual((answer["without_website"], answer["companies"][0]["company"]), (False, "Old"))
        _, headers, body = self.request(f"/api/jobs/{job}/csv")
        self.assertIn("companies-", headers["Content-Disposition"])
        self.assertIn("Old,https://old.in/,", body.decode("utf-8-sig"))

    def test_no_results(self):
        job = self.api("search", {"cities": ["noida"], "types": ["solar"]})["job"]
        self.assertEqual(self.finish(job)["count"], 0)
        self.assertEqual(self.api(f"jobs/{job}/results")["companies"], [])

    def test_dead_and_failed_searches_are_reported(self):
        for number, (state, age, expected) in enumerate([("running", 0, "running"), ("running", 90, "error"), ("error", 0, "error")]):
            job = f"{number:032x}"
            cf.write_json(cf.job_path(self.data, job), {"state": state, "message": "x", "started": time.time() - age, "updated": time.time() - age})
            with mock.patch.object(cf, "HEARTBEAT", 0.1):
                self.assertEqual(self.api(f"jobs/{job}")["state"], expected)
            cf.job_path(self.data, job).unlink()

    def test_a_search_goes_on_after_standby(self):
        """Right after the computer woke up, the last sign of life is old, but the next one comes soon."""
        path, old = cf.job_path(self.data, "d" * 32), time.time() - 900
        job = {"state": "running", "message": "x", "started": old}
        cf.write_json(path, {**job, "updated": old})
        with mock.patch.object(cf.time, "sleep", lambda _: cf.write_json(path, {**job, "updated": time.time()})):
            status = cf.job_status(self.data, "d" * 32)
        self.assertEqual((status["state"], status["elapsed"]), ("running", 900))
        path.unlink()

    def test_too_many_searches(self):
        with mock.patch.object(cf, "MAX_JOBS", 0):
            self.assertIn("still running", self.api("search", {"cities": ["noida"], "types": ["software"]}, 400)["message"])

    def test_data_folder_that_cannot_be_written(self):
        with mock.patch.object(cf, "write_json", side_effect=PermissionError("no")):
            self.assertIn("data folder", self.api("search", {"cities": ["noida"], "types": ["software"]}, 400)["message"])


if __name__ == "__main__":
    unittest.main()
