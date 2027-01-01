#!/usr/bin/env python3
"""Find With Me web server: sends the React page and answers its requests.

  python server.py           then open http://localhost:8080
  python server.py --open    opens the page in the browser by itself

Settings (environment variables)
  COMPANY_FINDER_PORT   normally 8080
  COMPANY_FINDER_HOST   normally localhost, so only this computer can connect
  COMPANY_FINDER_DATA   data folder, normally ./data
"""
from __future__ import annotations

import argparse
import io
import mimetypes
import os
import sys
import threading
import time
import webbrowser
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as AnyHTTPException

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "engine"))
import checks  # noqa: E402
import company_finder as cf  # noqa: E402
import followers  # noqa: E402
import places  # noqa: E402
import website  # noqa: E402

DATA_DIR = Path(os.environ.get("COMPANY_FINDER_DATA") or ROOT / "data").resolve()
PAGE_DIR = ROOT / "frontend" / "dist"

# Windows reads these from the registry, where other programs sometimes leave wrong values.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

app = FastAPI(title="Find With Me", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def add_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/api/"):
        cache = "no-store"
    elif request.url.path.startswith("/assets/") and response.status_code == 200:
        cache = "public, max-age=31536000, immutable"  # these file names change with their content
    else:
        cache = "no-cache"
    response.headers["Cache-Control"] = cache
    return response


# ------------------------------------------------------------------ errors, always as {"message": ...}

@app.exception_handler(cf.FinderError)
def finder_error(_: Request, exc: cf.FinderError):
    return JSONResponse({"message": str(exc)}, 400)


@app.exception_handler(RequestValidationError)
def invalid_request(_: Request, __: RequestValidationError):
    return JSONResponse({"message": "The request was not understood."}, 422)


@app.exception_handler(Exception)
def unexpected_error(_: Request, __: Exception):  # the details are printed in the server's window or log
    return JSONResponse({"message": "Something went wrong on the server. Its window or log shows the details."}, 500)


def own_page_only(x_requested_with: Annotated[str | None, Header()] = None) -> None:
    """Other websites cannot send this header, so they cannot start searches from a visitor's browser."""
    if x_requested_with != "company-finder":
        raise HTTPException(403, "This request is not allowed.")


@app.exception_handler(AnyHTTPException)
def refused(_: Request, exc: AnyHTTPException):
    return JSONResponse({"message": exc.detail}, exc.status_code)


# -------------------------------------------------------------------------------------- requests

class ParseRequest(BaseModel):
    text: str = Field(max_length=5000)  # the engine explains its own, shorter limit


class SearchRequest(BaseModel):
    cities: list[str] = Field(max_length=200)
    types: list[str] = Field(max_length=200)
    without_website: bool = False
    refresh: bool = False


def view(city: str = "", type: str = "", contact: Literal[("", *cf.CONTACTS)] = "", site: str = "",
         sort: Literal[tuple(cf.SORT_BY)] = "company", dir: Literal["asc", "desc"] = "asc") -> dict:
    return {"city": city, "company_type": type, "contact": contact, "site": site, "sort": sort, "descending": dir == "desc"}


View = Annotated[dict, Depends(view)]


@app.get("/api/options")
def options():
    return cf.options()


@app.get("/api/places")
def find_places(q: Annotated[str, Query(max_length=100)] = ""):
    return places.suggest(q)


@app.post("/api/parse", dependencies=[Depends(own_page_only)])
def parse(request: ParseRequest):
    return cf.parse_request(request.text)


@app.post("/api/search", dependencies=[Depends(own_page_only)])
def search(request: SearchRequest):
    return {"job": cf.start_job(DATA_DIR, request.cities, request.types, request.without_website, request.refresh)}


@app.get("/api/jobs/{job}")
def job_status(job: str):
    return cf.job_status(DATA_DIR, job)


@app.get("/api/jobs/{job}/results")
def job_results(job: str, view: View, limit: Annotated[int, Query(ge=1)] = 100):
    result, companies = cf.job_result(DATA_DIR, job), checks.companies(DATA_DIR, job)
    rows = cf.select_companies(companies, **view)
    keys = followers.keys(DATA_DIR)

    def counts(key: str) -> list[dict]:
        found = Counter(name for company in companies for name in company[key])
        return [{"name": name, "count": found[name]} for name in result[key]]

    def for_page(company: dict) -> dict:
        if site := company.get("site"):
            company = {**company, "site": {"problems": website.problems(site), "uses": website.uses(site),
                                           "unknown": site["state"] == "refused"}}
        return {**company, "google": cf.google_link(company)} if result["without_website"] else company

    return {
        "summary": result["summary"], "without_website": result["without_website"],
        "releases": result["releases"], "notices": result["notices"],
        "cities": counts("cities"), "types": counts("types"),
        "contacts": [{"name": name, "count": sum(map(has, companies))} for name, has in cf.CONTACTS.items()],
        "sites": website.count_choices(company.get("site") for company in companies),
        "numbers": [network for network in followers.LOOK_UP if any(network in company.get("followers", {}) for company in companies)],
        "missing_keys": [network for network in followers.LOOK_UP if network not in keys],
        "to_check": len(checks.to_check(DATA_DIR, rows)), "check_limit": checks.LIMIT,
        "total": result["count"], "matching": len(rows), "companies": [for_page(company) for company in rows[:limit]],
    }


@app.post("/api/jobs/{job}/check", dependencies=[Depends(own_page_only)])
def start_check(job: str, view: View):
    """Check the first companies of this view that are not checked yet: their websites and followers."""
    return checks.start(DATA_DIR, job, **view)


@app.get("/api/jobs/{job}/check")
def check_status(job: str):
    return checks.status(DATA_DIR, job)


@app.get("/api/jobs/{job}/csv")
def job_csv(job: str, view: View):
    result, text = cf.job_result(DATA_DIR, job), io.StringIO(newline="")
    cf.write_csv(text, cf.select_companies(checks.companies(DATA_DIR, job), **view), result["without_website"])
    name = ("without-website" if result["without_website"] else "companies") + time.strftime("-%Y-%m-%d.csv")
    # utf-8-sig starts with a mark that tells Excel the file is UTF-8
    return Response(text.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ------------------------------------------------------------------------------------------ page

if (PAGE_DIR / "index.html").is_file():
    app.mount("/", StaticFiles(directory=PAGE_DIR, html=True))
else:
    @app.get("/")
    def page_missing():
        return PlainTextResponse("The page has not been built yet. In the frontend folder run: npm ci, then "
                                 "npm run build. After that, start the server again.", 503)


def main() -> int:
    ap = argparse.ArgumentParser(description="Find With Me web server")
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    args = ap.parse_args()
    host = os.environ.get("COMPANY_FINDER_HOST") or "localhost"
    port = int(os.environ.get("COMPANY_FINDER_PORT") or 8080)
    url = f"http://{'localhost' if host in ('0.0.0.0', '::') else host}:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))

    def when_ready() -> None:
        while not server.started:
            time.sleep(0.05)
        print(f"Find With Me is running at {url}\nPress Ctrl+C to stop.", flush=True)
        if args.open:
            webbrowser.open(url)
        for load in (cf.vocabulary, places.index, places.search_lines, places.spellings):
            load()  # takes about a second, which the first request does not have to wait for

    threading.Thread(target=when_ready, daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    except SystemExit:
        if not server.started:
            print(f"Could not start on port {port}. Find With Me may already be running: {url}\n"
                  "To use another port, set COMPANY_FINDER_PORT.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
