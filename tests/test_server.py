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
            for path in (f"jobs/{job}", f"jobs/{job}/results", f"jobs/{job}/csv"):
                self.api(path, expect=400)
        self.api(f"jobs/{'0' * 32}/results?sort=nonsense", expect=422)
        self.api(f"jobs/{'0' * 32}/results?limit=0", expect=422)

    def test_unexpected_errors_reveal_nothing(self):
        with mock.patch.object(cf, "options", side_effect=RuntimeError("secret detail")):
            self.assertNotIn("secret", self.api("options", expect=500)["message"])


class Jobs(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rows = [place(n, f"Soft {n:03}", f"https://soft{n}.in", phone=f"+91{n}") for n in range(150)]
        rows += [place(900, "=Evil <b>", "https://evil.in", "marketing_agency", phone=None),
                 place(901, "=Rani & <b>", None, phone="+919811000001", social="https://facebook.com/1")]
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
        self.assertEqual((rani["company"], rani["phone"], rani["page"]), ("=Rani & <b>", "+919811000001", "https://facebook.com/1"))
        self.assertEqual(rani["google"], "https://www.google.com/maps/search/?api=1&query=%3DRani+%26+%3Cb%3E%2C+Noida+201301")
        _, headers, body = self.request(f"/api/jobs/{job}/csv")
        self.assertIn("without-website-", headers["Content-Disposition"])
        head, row = csv.reader(io.StringIO(body.decode("utf-8-sig")))
        self.assertEqual((head[0], head[-1], row[0], row[-1]), ("Company", "Look up on Google", "'=Rani & <b>", rani["google"]))

    def test_results_from_before_this_choice_existed(self):
        job = "b" * 32
        cf.write_json(cf.job_path(self.data, job, ".result.json"), {
            "summary": "x", "types": [], "cities": [], "releases": [], "notices": [], "count": 0, "companies": []})
        self.assertFalse(self.api(f"jobs/{job}/results")["without_website"])
        self.assertIn("companies-", self.request(f"/api/jobs/{job}/csv")[1]["Content-Disposition"])

    def test_no_results(self):
        job = self.api("search", {"cities": ["noida"], "types": ["solar"]})["job"]
        self.assertEqual(self.finish(job)["count"], 0)
        self.assertEqual(self.api(f"jobs/{job}/results")["companies"], [])

    def test_dead_and_failed_searches_are_reported(self):
        for number, (state, age, expected) in enumerate([("running", 0, "running"), ("running", 90, "error"), ("error", 0, "error")]):
            job = f"{number:032x}"
            cf.write_json(cf.job_path(self.data, job), {"state": state, "message": "x", "started": time.time() - age, "updated": time.time() - age})
            self.assertEqual(self.api(f"jobs/{job}")["state"], expected)
            cf.job_path(self.data, job).unlink()

    def test_too_many_searches(self):
        with mock.patch.object(cf, "MAX_JOBS", 0):
            self.assertIn("still running", self.api("search", {"cities": ["noida"], "types": ["software"]}, 400)["message"])

    def test_data_folder_that_cannot_be_written(self):
        with mock.patch.object(cf, "write_json", side_effect=PermissionError("no")):
            self.assertIn("data folder", self.api("search", {"cities": ["noida"], "types": ["software"]}, 400)["message"])


if __name__ == "__main__":
    unittest.main()
