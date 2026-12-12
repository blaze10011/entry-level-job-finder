#!/usr/bin/env python3
"""
Search server for the Entry-Level Job Finder.

Serves the website from ../site and answers searches:

    POST /api/search         {roles, countries, types, modes}  -> {id}
    GET  /api/search/<id>?have=N                             -> progress + jobs[N:]
    GET  /api/health                                         -> index size, age, refresh state

Each search runs in the background: first the daily employer-feed index
(instant), then every live source in sources.py (Job Bank today), each one's
results appended as soon as it finishes so the page can show them while the
rest are still running. The index refreshes itself every REFRESH_HOURS by
re-running the crawler (crawler/crawl.py).

Each visitor gets SEARCH_LIMIT searches (a search makes outside requests), then a 429
with a plain message and Retry-After; see limits.py. No account is ever needed, which
Job Bank's terms require.

    python3 server/app.py                 # http://127.0.0.1:8766
    python3 server/app.py --port 9000 --no-refresh

Stdlib only.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "..", "site")
INDEX_PATH = os.path.join(SITE, "jobs.json")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "crawler"))
import crawl     # noqa: E402
import limits    # noqa: E402
import sources   # noqa: E402

REFRESH_HOURS = 6
CRAWL_TIMEOUT = 90 * 60     # a crawl that has not finished by then is stopped, and the old list kept
MAX_CONNECTIONS = 64       # connections served at once; more wait in the queue
SKILLS = crawl.load_skills()
INDEX = {"jobs": [], "rows": [], "generated": None}
PUBLIC = {"gz": b"", "etag": ""}   # jobs.json as the page gets it, compressed once per refresh
PAGES = {}                         # file name -> (modified, compressed, etag)
PAGE_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json",
              ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
STATE = {"refreshing": False, "last_error": None}
SEARCHES = {}
LOCK = threading.Lock()

SEARCH_LIMIT = limits.RateLimiter(burst=10, every=30)    # 10 searches at once, then one every 30 s
POLL_LIMIT = limits.RateLimiter(burst=150, every=0.25)   # the page polls about once a second while searching
MAX_RUNNING = 10          # searches running at the same time, all visitors together
MAX_KEPT = 60             # finished searches kept for pages still reading them
KEEP_SECONDS = 600

# Sent with every answer. The page loads code and fonts from this site only (site/vendor), and may not be shown
# inside another site.
SECURITY = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                               "font-src 'self'; img-src 'self' data:; worker-src 'self' blob:; connect-src 'self'; "
                               "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}
if os.environ.get("RENDER") == "true":   # served over HTTPS there: browsers are told never to use plain HTTP
    SECURITY["Strict-Transport-Security"] = "max-age=31536000"


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def set_index(out):
    """Swap in a new index. Rows are prepared once here and shared by every search, so a
    search holds references and not its own copy of thousands of rows."""
    gen = out.get("generated")
    rows = [dict(j, source=j.get("source") or "", seen=j.get("seen") or gen) for j in out["jobs"]]
    INDEX.update(out, rows=rows)
    # hosting is billed by data sent, and this file is most of every visit: 2.4 MB plain, about 0.4 MB compressed
    page = json.dumps({k: v for k, v in out.items() if k not in ("state", "rows")}, separators=(",", ":")).encode()
    PUBLIC.update(gz=gzip.compress(page, 9), etag='"' + hashlib.sha1(page).hexdigest()[:16] + '"')


def load_index():
    try:
        with open(INDEX_PATH) as f:
            set_index(json.load(f))
        log(f"index loaded: {len(INDEX['jobs'])} jobs, generated {INDEX.get('generated')}")
    except FileNotFoundError:
        log("no index yet; the first refresh will build it")


def index_age_hours():
    g = INDEX.get("generated")
    if not g:
        return None
    from datetime import datetime, timezone
    return (datetime.now(timezone.utc) - datetime.fromisoformat(g)).total_seconds() / 3600


def refresher():
    retry_at = 0
    while True:
        age = index_age_hours()
        if (age is None or age >= REFRESH_HOURS) and time.time() >= retry_at:
            STATE["refreshing"] = True
            log("refreshing employer-feed index…")
            try:
                # A separate, lower-priority process: the crawl's work never slows a search, and its memory is
                # handed back when it ends. crawl.py writes the file only when the result looks sound.
                p = subprocess.run([sys.executable, os.path.join(HERE, "..", "crawler", "crawl.py"), "--out", INDEX_PATH],
                                   capture_output=True, text=True, timeout=CRAWL_TIMEOUT,
                                   preexec_fn=(lambda: os.nice(10)) if hasattr(os, "nice") else None)
                for line in p.stderr.strip().splitlines()[-12:]:
                    log("crawl: " + line)
                if p.returncode:
                    raise RuntimeError(f"crawler stopped with code {p.returncode}; keeping the old index")
                with open(INDEX_PATH) as f:
                    set_index(json.load(f))
                STATE["last_error"] = None
                log(f"index refreshed: {len(INDEX['jobs'])} jobs")
            except Exception as e:
                STATE["last_error"] = f"{type(e).__name__}: {e}"
                log("index refresh failed: " + STATE["last_error"])
                retry_at = time.time() + 3600
            STATE["refreshing"] = False
        time.sleep(600)


def matches(job, s):
    return (job["type"] in s["types"] and job["mode"] in s["modes"]
            and any(c in s["countries"] or (c == "Worldwide" and job["mode"] == "remote") for c in job["countries"]))


def job_key(j):
    norm = lambda x: " ".join(re.findall(r"[^\W_]+", (x or "").lower()))   # any alphabet: Japanese titles are not all the same job
    return norm(j["company"]) + "|" + norm(j["title"])


def run_search(sid, s):
    st = SEARCHES[sid]

    def progress(msg):
        with LOCK:
            st["steps"].append(msg)
        log(f"[{sid[:6]}] {msg}")

    def add(jobs):
        # The same job can come from an employer feed and a board: the first is kept. An employer's own list can have
        # it in several places: all are kept, and the page shows them as one row.
        # Returns how many were new, so each source's count is its own.
        n = 0
        with LOCK:
            for j in jobs:
                k, src = job_key(j), j.get("source") or ""
                if j["id"] in st["ids"] or st["keys"].get(k, src) != src:
                    continue
                n += k not in st["keys"]
                st["ids"].add(j["id"]); st["keys"][k] = src
                st["jobs"].append(j)
        return n

    srcs = st["sources"]
    srcs.append({"name": "Employer career sites", "state": "running", "count": 0})
    for name, _ in sources.SOURCES:
        srcs.append({"name": name, "state": "waiting", "count": 0})
    idx = [j for j in INDEX["rows"] if matches(j, s)]
    found = add(idx)
    with LOCK:
        srcs[0].update(state="done", count=found, scanned=INDEX.get("rolesScanned", 0),
                       note=f"{INDEX.get('employersOk', 0)} employers")
    progress(f"Employer sites: {len(idx)} matching roles from {INDEX.get('employersOk', 0)} employers")

    def source_progress(i):
        # progress(msg) for messages; progress.scanned(n) counts postings the source looked at
        def p(msg):
            progress(msg)

        def scanned(n):
            with LOCK:
                srcs[i]["scanned"] = srcs[i].get("scanned", 0) + n
        p.scanned = scanned
        return p

    def run_source(i, name, fn):
        with LOCK:
            srcs[i]["state"] = "running"
        try:
            now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
            nsteps = len(st["steps"])
            added = add([dict(j, seen=j.get("seen") or now_iso) for j in fn(s, SKILLS, source_progress(i))])
            skipped = any(m.startswith(name) and "skipped" in m for m in st["steps"][nsteps:])
            with LOCK:
                srcs[i].update(state="skipped" if skipped else "done", count=added)
        except Exception as e:
            with LOCK:
                srcs[i].update(state="failed", note=type(e).__name__)
            progress(f"{name} failed: {type(e).__name__}: {e}")

    # live sources run side by side; each one's results appear as soon as it finishes
    threads = [threading.Thread(target=run_source, args=(i + 1, n, f), daemon=True)
               for i, (n, f) in enumerate(sources.SOURCES)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with LOCK:
        st["done"] = True
        st["finished"] = time.time()
        st["ids"], st["keys"] = set(), {}   # only needed while results come in
    progress(f"Done: {len(st['jobs'])} roles in {time.time() - st['started']:.0f}s")


def clean_search(body):
    def lst(k, allowed=None, cap=40):
        v = body.get(k) or []
        v = [str(x).strip()[:80] for x in v if str(x).strip()][:cap]
        return [x for x in v if x in allowed] if allowed else v
    roles = [r.lower() for r in lst("roles", cap=8)]
    extra = []
    for r in roles:
        for x, y in (("developer", "engineer"), ("engineer", "developer"), ("support", "service"), ("service", "support")):
            if x in r.split() and r.replace(x, y) not in roles + extra:
                extra.append(r.replace(x, y))
                break
    return {"roles": (roles + extra)[:6],
            "countries": lst("countries"),
            "types": lst("types", {"permanent", "temporary"}),
            "modes": lst("modes", {"remote", "hybrid", "onsite"})}


def make_room():
    """Forget old searches. False when too many are running to start another. Call with LOCK held."""
    now = time.time()
    for k in [k for k, v in SEARCHES.items() if now - v.get("finished", now) > KEEP_SECONDS or now - v["started"] > 3600]:
        del SEARCHES[k]
    finished = sorted((k for k, v in SEARCHES.items() if v["done"]), key=lambda k: SEARCHES[k]["finished"])
    for k in finished[:max(0, len(finished) - MAX_KEPT)]:
        del SEARCHES[k]
    return sum(not v["done"] for v in SEARCHES.values()) < MAX_RUNNING


def wait_text(seconds):
    if seconds < 60:
        return f"{seconds} second{'' if seconds == 1 else 's'}"
    m = -(-seconds // 60)
    return f"{m} minute{'' if m == 1 else 's'}"


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        self.slots.acquire()
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


REPORT_LIMIT = limits.RateLimiter(burst=5, every=600)   # reports of a bad job: 5, then one every 10 minutes
REPORT_WHY = {"closed": "Job has closed or link is broken", "fake": "Looks fake, unpaid or a pyramid scheme",
              "senior": "Needs more than 3 years", "wrong": "Wrong place, work style or job type", "other": "Something else"}
REPORTS_PATH = os.environ.get("REPORTS_PATH") or os.path.join(HERE, "..", "reports.jsonl")


def save_report(job_id, why, note):
    """One line per report, in the log (Render keeps it) and in reports.jsonl (lost when Render restarts)."""
    row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": job_id, "why": why, "note": note}
    job = next((j for j in INDEX["jobs"] if j["id"] == job_id), None)
    if job:
        row.update(title=job["title"], company=job["company"], url=job["url"])
    log("REPORT " + json.dumps(row, ensure_ascii=False))
    try:
        with open(REPORTS_PATH, "a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


class Handler(SimpleHTTPRequestHandler):
    timeout = 30   # a connection that goes quiet is dropped

    def visitor(self):
        return limits.client_ip(self.headers, self.client_address[0])

    def too_many(self, seconds, text):
        self.send_json({"error": text, "retryAfter": seconds}, 429, {"Retry-After": str(seconds)})

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200, headers=()):
        data = json.dumps(obj, separators=(",", ":")).encode()
        headers = dict(headers)
        if len(data) > 1400 and self.takes_gzip():
            data = gzip.compress(data, 5)
            headers["Content-Encoding"] = "gzip"
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        path = urlparse(self.path).path
        if getattr(self, "keep", False):   # the folder name carries the version, so a new version is a new address
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        elif path.endswith((".json", ".html", ".css", ".svg")) or path == "/":
            self.send_header("Cache-Control", "no-cache")   # keep a copy, but ask each time whether it changed
        for k, v in SECURITY.items():
            self.send_header(k, v)
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        """A wrong address gets the site's own page, not Python's."""
        try:
            if code != 404 or self.command not in ("GET", "HEAD"):
                raise OSError
            with open(os.path.join(SITE, "404.html"), "rb") as f:
                page = f.read()
        except OSError:
            return super().send_error(code, message, explain)
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(page)

    def list_directory(self, path):
        self.send_error(404)

    def takes_gzip(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def send_gz(self, data, etag, ctype):
        """Something kept compressed: sent that way when the browser can take it, and not at all when it has it already."""
        same = self.headers.get("If-None-Match", "").removeprefix("W/") == etag
        self.send_response(304 if same else 200)
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if same:
            return self.end_headers()
        if self.takes_gzip():
            self.send_header("Content-Encoding", "gzip")
        else:
            data = gzip.decompress(data)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_page(self, path):
        """The site's own pages and styles, compressed (the main page is 137 KB plain, 43 KB compressed).
        False if there is no such file."""
        name = path.lstrip("/") or "index.html"
        ctype = PAGE_TYPES.get(os.path.splitext(name)[1])
        if not ctype or not re.fullmatch(r"(?:vendor/[\w-][\w.-]*/)?[\w-][\w.-]*\.\w+", name) or name in ("jobs.json", "404.html"):
            return False
        full = os.path.join(SITE, name)
        try:
            stamp = os.stat(full).st_mtime_ns
            if PAGES.get(name, (0,))[0] != stamp:
                with open(full, "rb") as f:
                    body = f.read()
                PAGES[name] = (stamp, gzip.compress(body, 9), '"' + hashlib.sha1(body).hexdigest()[:16] + '"')
        except OSError:
            return False
        self.keep = name.startswith("vendor/")
        self.send_gz(PAGES[name][1], PAGES[name][2], ctype)
        return True

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/jobs.json" and PUBLIC["gz"]:
            return self.send_gz(PUBLIC["gz"], PUBLIC["etag"], "application/json")
        if u.path == "/api/health":
            return self.send_json({"ok": True, "indexJobs": len(INDEX["jobs"]), "generated": INDEX.get("generated"),
                                   "employersOk": INDEX.get("employersOk"), "refreshing": STATE["refreshing"],
                                   "sources": ["Employer sites"] + [n for n, _ in sources.SOURCES]})
        if u.path.startswith("/api/search/"):
            wait = POLL_LIMIT.take(self.visitor())
            if wait:
                return self.too_many(wait, "Too many requests. Wait a moment.")
            st = SEARCHES.get(u.path.rsplit("/", 1)[-1])
            if not st:
                return self.send_json({"error": "This search has expired. Press Search again."}, 404)
            try:
                have = max(0, int((parse_qs(u.query).get("have") or ["0"])[0]))
            except ValueError:
                return self.send_json({"error": "bad request"}, 400)
            with LOCK:   # copy under the lock, send outside it: a slow reader must not hold up other searches
                out = {"done": st["done"], "steps": list(st["steps"]), "sources": [dict(x) for x in st["sources"]],
                       "total": len(st["jobs"]), "jobs": st["jobs"][have:]}
            return self.send_json(out)
        if u.path.startswith("/api/"):
            return self.send_json({"error": "not found"}, 404)
        if self.send_page(u.path):
            return
        return super().do_GET()

    def do_POST(self):
        if urlparse(self.path).path == "/api/report":
            return self.report()
        if urlparse(self.path).path != "/api/search":
            return self.send_json({"error": "not found"}, 404)
        try:
            n = max(0, min(int(self.headers.get("Content-Length") or 0), 20000))
            s = clean_search(json.loads(self.rfile.read(n) or b"{}"))
        except Exception:
            return self.send_json({"error": "bad request"}, 400)
        if not (s["countries"] and s["types"] and s["modes"]):
            return self.send_json({"error": "tick at least one country, kind of role and way of working"}, 400)
        wait = SEARCH_LIMIT.take(self.visitor())
        if wait:
            return self.too_many(wait, f"You have searched a lot in a short time. You can search again in {wait_text(wait)}.")
        sid = uuid.uuid4().hex
        with LOCK:
            room = make_room()
            if room:
                SEARCHES[sid] = {"started": time.time(), "done": False, "steps": [], "jobs": [], "ids": set(), "keys": {}, "sources": []}
        if not room:
            return self.too_many(30, "The site is very busy right now. You can search again in 30 seconds.")
        threading.Thread(target=run_search, args=(sid, s), daemon=True).start()
        self.send_json({"id": sid})


def _report(self):
    try:
        n = max(0, min(int(self.headers.get("Content-Length") or 0), 4000))
        body = json.loads(self.rfile.read(n) or b"{}")
        job_id, why, note = str(body.get("id") or "")[:200], str(body.get("why") or ""), str(body.get("note") or "").strip()[:500]
    except Exception:
        return self.send_json({"error": "bad request"}, 400)
    if not job_id or why not in REPORT_WHY:
        return self.send_json({"error": "bad request"}, 400)
    wait = REPORT_LIMIT.take(self.visitor())
    if wait:
        return self.too_many(wait, "Thanks, we have your reports. You can send another in a few minutes.")
    save_report(job_id, why, note)
    self.send_json({"ok": True})


Handler.report = _report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8766)))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--no-refresh", action="store_true", help="never re-crawl the employer feeds")
    a = ap.parse_args()
    load_index()
    if not a.no_refresh:
        threading.Thread(target=refresher, daemon=True).start()
    srv = Server((a.host, a.port), partial(Handler, directory=SITE))
    log(f"serving http://{a.host}:{a.port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
