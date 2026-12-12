"""
Opens a job's link and says whether it really leads to that job.

    check(url)          -> "ok", "bad" (gone or broken) or "unsure" (the site would not say)
    check_jobs(jobs)    -> the jobs fit to show, plus what was dropped and why

A dead job shows itself in one of three ways, tried on each hiring platform on 11 Dec 2026: a 404
(Ashby, Lever, SmartRecruiters, Personio, Teamtailor, Recruitee, Breezy), a jump back to the employer's
list of jobs (Greenhouse), or a page that says the job has closed.

Pages are read slowly, a few at a time per site, and a site that asks us to slow down is left alone.
A site that refuses automated visits is never worked around: its job is shown only if the employer's
own feed lists it now and the link is on the hiring platform itself.

Stdlib only.
"""
import ipaddress
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import watchlist as W

UA = "Mozilla/5.0 (compatible; EntryLevelJobFinder link check)"
READ = 300_000          # bytes of a page that are read
RECHECK_HOURS = 48      # a link found good is opened again after this
BUDGET = 20 * 60        # seconds for one crawl's link checks; the rest wait for the next crawl

# The hiring platforms' own sites. A link here, for a job in the employer's feed right now, is sound even
# on the odd day the page itself cannot be opened.
PLATFORM = re.compile(r"(^|\.)(greenhouse\.io|ashbyhq\.com|lever\.co|smartrecruiters\.com|workable\.com|recruitee\.com|"
                      r"myworkdayjobs\.com|personio\.(?:de|com)|teamtailor\.com|breezy\.hr)$")
# Read through their own feeds every crawl: Workday opens each posting, and Workable blocks extra visits.
FEED_IS_PROOF = re.compile(r"(^|\.)(myworkdayjobs\.com|workable\.com)$")

CLOSED = re.compile(r"(?:this|the) (?:job|position|role|vacancy|posting|job posting|opening)(?: you are looking for)? (?:has (?:now )?(?:closed|expired|been (?:filled|closed|removed))|is (?:now |currently )?(?:closed|no longer (?:available|open|active|accepting applications)))"
                    r"|no longer accepting applications|(?:job|position|vacancy|posting) (?:was )?not found|we couldn[’']t find this job|this job has expired"
                    r"|sorry,? (?:but )?(?:this|the) (?:job|position|page)[^.]{0,40}(?:closed|expired|filled|not (?:found|available|exist)|no longer)|page (?:not found|doesn[’']t exist)|404 error", re.I)
IF_NOT_YET = re.compile(r"(?:until|once|when|if|after|unless|before|in case|should)\s+(?:\w+\s+){0,3}$", re.I)


def _public(host):
    """False for an address inside a private network: feeds are other people's text, and a link in
    one must not make the server open something on its own network."""
    try:
        return all(ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in socket.getaddrinfo(host, None))
    except (OSError, ValueError):
        return False


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlparse(urljoin(req.full_url, newurl))
        if u.scheme not in ("http", "https") or not _public(u.hostname or ""):
            raise urllib.error.URLError("redirect to a private address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPEN = urllib.request.build_opener(_Redirects, urllib.request.HTTPSHandler(context=W._CTX))


def says_closed(html):
    text = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1>", " ", html)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    for m in CLOSED.finditer(text):
        if not IF_NOT_YET.search(text[max(0, m.start() - 45):m.start()]):
            return m.group(0)
    return ""


def _marker(url):
    """The part of a link that names the job: an id or long slug. It has to survive any redirect."""
    u = urlparse(url)
    ids = re.findall(r"\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}", u.path + "?" + u.query)
    return ids[0] if ids else (u.path.rstrip("/").rsplit("/", 1)[-1] or "")


def check(url, timeout=15):
    """("ok" | "bad" | "unsure", why)"""
    u = urlparse(url or "")
    if u.scheme not in ("http", "https") or not u.hostname:
        return "bad", "not a web address"
    try:
        socket.getaddrinfo(u.hostname, None)
    except OSError:
        return "bad", "site does not exist"
    if not _public(u.hostname):
        return "bad", "private address"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.5", "Accept-Language": "en"})
    try:
        with _OPEN.open(req, timeout=timeout) as r:
            final, body = r.geturl(), r.read(READ).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return "bad", f"page gone ({e.code})"
        return "unsure", f"HTTP {e.code}"
    except Exception as e:
        return "unsure", type(e).__name__
    f = urlparse(final)
    if "error=true" in f.query:
        return "bad", "sent back to the employer's job list"
    mark = _marker(url)
    if final.rstrip("/") != url.rstrip("/") and mark and mark.lower() not in final.lower() and mark not in body:
        if len(f.path.rstrip("/")) < len(u.path.rstrip("/")):
            return "bad", "sent to a general page"
    closed = says_closed(body)
    if closed:
        return "bad", "says: " + closed[:60]
    if len(body) < 200:
        return "unsure", "empty page"
    return "ok", ""


# ------------------------------------------------------------------ many ----

def _site(url):
    """Which site's pace a link counts against: all *.teamtailor.com is one site, and so on."""
    h = (urlparse(url).hostname or "").lower()
    m = PLATFORM.search(h)
    return m.group(2) if m else h


WORKERS = {"greenhouse.io": 2, "ashbyhq.com": 4, "smartrecruiters.com": 4, "lever.co": 3}   # everywhere else: 1
GAP = {"personio.de": 0.8, "personio.com": 0.8, "greenhouse.io": 0.7}   # everywhere else: 0.25 s. Greenhouse slowed us at 8 a second


def _fallback(job):
    """Greenhouse's own page for a job, for when the employer's site is broken or will not open to us.
    The plain job-boards address only bounces back to the employer's site; this one shows the job."""
    if job["id"].startswith("greenhouse:"):
        _, slug, jid = job["id"].split(":", 2)
        return f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={jid}"
    return None


def check_jobs(jobs, log=lambda m: None, budget=BUDGET, checker=check):
    """Returns (jobs to show, {reason: count}). Each job shown gets "checked", when its link was last found good."""
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    stop = time.monotonic() + budget
    sites, slowed, lock, verdict, warned, rest = {}, set(), threading.Lock(), {}, {}, {}

    def recent(j, hours):
        try:
            return (now - datetime.fromisoformat(j["checked"])).total_seconds() < hours * 3600
        except (KeyError, TypeError, ValueError):
            return False

    for j in jobs:
        host = (urlparse(j.get("url") or "").hostname or "").lower()
        if FEED_IS_PROOF.search(host):
            j["checked"] = j.get("seen") or stamp
            verdict[j["id"]] = ("ok", "")
        elif recent(j, RECHECK_HOURS):
            verdict[j["id"]] = ("ok", "")
        else:
            sites.setdefault(_site(j["url"]), []).append(j)

    def one(j, site):
        if time.monotonic() > stop or site in slowed:
            return "unsure", "not reached"
        time.sleep(GAP.get(site, 0.25))
        v, why = checker(j["url"])
        slow_down = why == "HTTP 429" or (why == "HTTP 403" and site in WORKERS)   # Greenhouse says 403 when it has had enough
        if slow_down:
            with lock:
                first = warned.get(site, 0) == 0
                warned[site] = warned.get(site, 0) + 1
                if warned[site] > 6:      # still asking us to stop after a minute's rest
                    slowed.add(site)
            if first:
                rest[site] = time.monotonic() + 60
        wait = rest.get(site, 0) - time.monotonic()
        if wait > 0:
            time.sleep(min(wait, 60))
            if slow_down:
                v, why = checker(j["url"])
        return v, why

    def site_run(site, rows):
        with ThreadPoolExecutor(WORKERS.get(site, 1)) as pool:
            for j, v in zip(rows, pool.map(lambda j: one(j, site), rows)):
                verdict[j["id"]] = v

    total = sum(len(v) for v in sites.values())
    log(f"checking {total} links on {len(sites)} sites ({len(jobs) - total} already known good)")
    with ThreadPoolExecutor(16) as pool:   # the biggest sites first, so they do not finish last
        list(pool.map(lambda kv: site_run(*kv), sorted(sites.items(), key=lambda kv: -len(kv[1]))))

    # the employer's own site would not answer: use the hiring platform's page for the same job
    spare = [j for j in jobs if verdict[j["id"]][0] != "ok" and _fallback(j) and _fallback(j) != j["url"]
             and not PLATFORM.search(urlparse(j["url"]).hostname or "")]
    if spare:
        log(f"trying the hiring platform's own page for {len(spare)} jobs")

        def second(j):
            if "greenhouse.io" in slowed or time.monotonic() > stop + 300:
                return j, _fallback(j), ("unsure", "not reached")
            time.sleep(GAP["greenhouse.io"])
            return j, _fallback(j), checker(_fallback(j))
        with ThreadPoolExecutor(2) as pool:
            for j, u, v in pool.map(second, spare):
                if v[0] != "bad":   # Greenhouse's own page for a job its feed lists now
                    j["url"] = u
                    verdict[j["id"]] = v

    show, dropped = [], {}
    for j in jobs:
        v, why = verdict[j["id"]]
        if v == "ok":
            if not recent(j, RECHECK_HOURS):
                j["checked"] = stamp
        elif v == "unsure" and PLATFORM.search(urlparse(j["url"]).hostname or ""):
            j.pop("checked", None)   # listed in the employer's feed now, on the platform itself; opened again next time
        elif v == "unsure" and recent(j, 7 * 24):
            pass                     # good within the week and still in the feed: one bad day does not remove it
        else:
            dropped[why] = dropped.get(why, 0) + 1
            continue
        show.append(j)
    return show, dropped
