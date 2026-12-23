"""
Live, per-search sources for the search server.

Each source takes the candidate's search (roles, countries, types, modes) and
yields finished job records in the same shape as the daily index (jobs.json),
so the page ranks them the same way.

    jobbank   Job Bank (Canada). Keyword search per role, then every posting's
              own page is read for work location, permanent/temporary, years
              of experience and language.

Add a source by writing one function with the same signature and listing it
in SOURCES at the bottom.
"""
import html
import os
import re
import sys
import ssl
import threading
import time
import urllib.parse
import urllib.request
import zlib
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "crawler"))
import linkcheck       # noqa: E402
import trust           # noqa: E402
import jobbank as JB   # noqa: E402  (Job Bank parser)
import triage as T     # noqa: E402
import watchlist as W  # noqa: E402

_PAGE_CACHE = OrderedDict()   # url -> (time read, parsed posting), newest last
PAGE_TTL, PAGE_MAX = 12 * 3600, 1000   # re-read twice a day, so a closed posting drops out
_CACHE_LOCK = threading.Lock()


# ---- every live result is checked before it is shown -----------------------

_LINKS = OrderedDict()            # url -> (time, verdict)
LINK_TTL, LINK_MAX = 6 * 3600, 3000
# The Swedish state service: its own live feed lists the job as open and gives
# this link to its own page, so a page that merely will not answer us is still shown; a dead one never is.
BOARD_SITES = re.compile(r"(^|\.)(arbetsformedlingen\.se)$", re.I)


def links_ok(jobs, budget=10):
    """The jobs whose links lead somewhere real. Anything not answered within the budget is left out
    (and remembered for the next search), unless the board's own feed vouches for it."""
    def one(url):
        hit = _LINKS.get(url)
        if hit and time.time() - hit[0] < LINK_TTL:
            return hit[1]
        v = linkcheck.check(url, timeout=8)[0]
        if v != "unsure":
            with _CACHE_LOCK:
                _LINKS[url] = (time.time(), v)
                while len(_LINKS) > LINK_MAX:
                    _LINKS.popitem(last=False)
        return v
    host = lambda u: (urllib.parse.urlparse(u or "").hostname or "").lower()
    todo = {j["url"] for j in jobs}
    pool = ThreadPoolExecutor(6)
    futs = {pool.submit(one, u): u for u in todo}
    done, _ = wait(futs, timeout=budget)
    pool.shutdown(wait=False, cancel_futures=True)
    got = {futs[f]: f.result() for f in done if not f.exception()}
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for j in jobs:
        if got.get(j["url"]) == "ok":
            j["checked"] = stamp
    return [j for j in jobs if got.get(j["url"]) == "ok"
            or (got.get(j["url"], "unsure") == "unsure" and BOARD_SITES.search(host(j["url"])))]


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def _jobbank_ctx():
    # Job Bank's servers stall on a TLS 1.3 handshake from Python (the request
    # times out after ~8-20s, seen as "SSL handshake timeout"),
    # but connect in under a second on TLS 1.2. curl is unaffected.
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


_JB_CTX = _jobbank_ctx()


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": JB.UA})
    with urllib.request.urlopen(req, timeout=timeout, context=_JB_CTX) as r:
        return r.read().decode("utf-8", "replace")


def _search_jobbank(keyword):
    qs = urllib.parse.urlencode({"searchstring": keyword, "action": "Search", "sort": "D"})
    return JB.parse(_get(f"{JB.BASE}?{qs}"))


def _read_jobbank_posting(url):
    hit = _PAGE_CACHE.get(url)
    if hit and time.time() - hit[0] < PAGE_TTL:
        return hit[1]
    txt = _text(_get(url))
    low = txt.lower()
    closed = bool(re.search(r"no longer (available|advertised)|this job posting (has expired|is closed)", low))
    if "work must be completed remotely" in low or re.search(r"work location (remote|work from home|telework)", low):
        mode = "remote"
    elif "hybrid" in low[:6000] and ("both on location and remotely" in low or "work location hybrid" in low):
        mode = "hybrid"
    else:
        mode = "onsite"
    m = re.search(r"terms of employment (permanent|temporary|casual|seasonal|fixed[- ]term)", low)
    typ = "permanent" if (m and m.group(1) == "permanent") or not m else "temporary"
    exp = re.search(r"experience (will train|experience an asset|\d+ months? to less than \d+ (?:months?|years?)|"
                    r"(\d+) years? to less than \d+ years?|(\d+) years? or more)", low)
    min_years = None
    if exp:
        min_years = int(exp.group(2) or exp.group(3) or 0) if (exp.group(2) or exp.group(3)) else 0
    else:
        # Postings Job Bank republishes from other boards (e.g. "Source indeed.com")
        # carry years only in free text: use the shared scanner.
        kind, low_years = T.parse_exp_years(W._scan_experience(txt))
        if kind == "stated":
            min_years = low_years
    lang = re.search(r"languages (english or french|english and french|bilingual|english|french)", low)
    french = bool(lang and lang.group(1) in ("french", "english and french", "bilingual"))
    start = low.find("overview")
    desc = txt[start:start + 5000] if start >= 0 else txt[:5000]
    out = {"closed": closed, "mode": mode, "type": typ, "minYears": min_years, "french": french, "desc": desc}
    with _CACHE_LOCK:
        _PAGE_CACHE.pop(url, None)
        _PAGE_CACHE[url] = (time.time(), out)
        while len(_PAGE_CACHE) > PAGE_MAX:
            _PAGE_CACHE.popitem(last=False)
    return out


def jobbank(search, skills, progress, days=30, per_role=12, max_reads=30, workers=4, budget=40):
    """Live Job Bank search for each role. Canada only."""
    if "Canada" not in search["countries"]:
        progress("Job Bank skipped (Canada not ticked)")
        return []
    today = datetime.now(timezone.utc).date().toordinal()
    cards, seen = [], set()
    for role in search["roles"][:5]:
        try:
            recs = _search_jobbank(role)
        except Exception as e:
            progress(f"Job Bank is not answering right now ({type(e).__name__})")
            break
        kept = 0
        for r in recs:
            if r["job_id"] in seen or not JB._relevance_check(role, r["title"]):
                continue
            p = r.get("posted_at")
            if p and datetime.fromisoformat(p[:10]).toordinal() < today - days:
                continue
            if T._senior_simple(r["title"]):
                continue
            seen.add(r["job_id"])
            cards.append(r)
            kept += 1
            if kept >= per_role:
                break
        getattr(progress, "scanned", lambda n: None)(len(recs))
        progress(f"Job Bank: {kept} fresh postings for '{role}'")
    if not cards:
        return []
    # Job Bank is slow at times (a page can take 10s+), so postings are read 4 at
    # a time within a time budget. Anything not read in time is left out: nothing
    # is shown unchecked. Pages read late are kept for the next search.
    todo = cards[:max_reads]
    progress(f"Job Bank: reading {len(todo)} postings (up to {budget}s)")
    pool = ThreadPoolExecutor(workers)
    futs = {pool.submit(_read_jobbank_posting, r["apply_url"]): r for r in todo}
    done, _ = wait(futs, timeout=budget)
    pool.shutdown(wait=False, cancel_futures=True)
    got = {}
    for f in done:
        if not f.exception():
            got[futs[f]["job_id"]] = f.result()
    if len(got) < len(cards):
        progress(f"Job Bank: read {len(got)} of {len(cards)} postings; the rest are left out until they can be checked")
    pages = [(r, got.get(r["job_id"])) for r in cards]

    jobs = []
    for r, page in pages:
        if page is None or page["closed"] or trust.problem(r.get("company") or "Employer on Job Bank", r["title"], page["desc"]):
            continue
        if page["minYears"] is not None and page["minYears"] > T.ENTRY_MAX_LOWER:
            continue
        if page["mode"] not in search["modes"] or page["type"] not in search["types"]:
            continue
        text = r["title"] + " " + page["desc"]
        jobs.append({
            "id": "jobbank:" + r["job_id"],
            "company": (r.get("company") or "Employer on Job Bank").title() if (r.get("company") or "").isupper() else (r.get("company") or "Employer on Job Bank"),
            "title": r["title"][:1].upper() + r["title"][1:],
            "location": r.get("location") or "Canada",
            "url": r["apply_url"], "posted": r.get("posted_at"),
            "countries": ["Canada"], "mode": page["mode"], "type": page["type"],
            "minYears": page["minYears"],
            "checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),   # its own page was just read
            "labels": (["French required"] if page["french"] else []) + (["Salary: " + r["salary"]] if r.get("salary") else []),
            "skills": [n for n, rx in skills if rx.search(text)],
            "source": "Job Bank",
        })
    progress(f"Job Bank: {len(jobs)} postings passed the checks")
    return jobs


# ----------------------------------------------------------- remote boards ----
# Free public APIs of remote-job boards. Every job links to the board's own
# posting page and is labelled with the board's name (their attribution rule).
# Responses are cached for CACHE_TTL so a busy site never hammers them. The cache is kept
# compressed and under CACHE_BYTES, because visitors choose the search words and so the URLs.

import json as _json
import crawl as _crawl   # noqa: E402  (shared record builder + gates)

CACHE_TTL = 3 * 3600
CACHE_BYTES = 24 * 1024 * 1024
_JSON_CACHE = OrderedDict()   # url -> (time, compressed JSON), newest last
_BOARD_CTX = None


def _board_json(url, timeout=20):
    global _BOARD_CTX
    hit = _JSON_CACHE.get(url)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return _json.loads(zlib.decompress(hit[1]))
    if _BOARD_CTX is None:
        try:
            import certifi
            _BOARD_CTX = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            _BOARD_CTX = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (EntryLevelJobFinder)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=_BOARD_CTX) as r:
        text = r.read().decode("utf-8", "replace")
    data = _json.loads(text)
    packed = zlib.compress(text.encode())
    with _CACHE_LOCK:
        _JSON_CACHE.pop(url, None)
        _JSON_CACHE[url] = (time.time(), packed)
        size = sum(len(v[1]) for v in _JSON_CACHE.values())
        while size > CACHE_BYTES and len(_JSON_CACHE) > 1:
            size -= len(_JSON_CACHE.popitem(last=False)[1][1])
    return data


_ROLE_STOP = {"a", "an", "the", "of", "and", "for", "to", "in", "junior", "jr", "entry", "level", "associate", "remote"}


def _role_hit(role, title):
    rw = [w for w in re.findall(r"[a-z0-9+#]+", role.lower()) if w not in _ROLE_STOP]
    tw = set(re.findall(r"[a-z0-9+#]+", (title or "").lower()))
    tw |= {w[:-1] for w in tw if w.endswith("s")}
    if not rw:
        return False
    need = len(rw) if len(rw) <= 2 else 2
    return sum(1 for w in rw if w in tw) >= need


def _clean_loc(loc):
    loc = re.sub(r"\b(only|remote|anywhere in)\b", " ", loc or "", flags=re.I)
    return re.sub(r"\s+", " ", loc).strip(" ,;-") or "Worldwide"


WORLD_TEXT = re.compile(r"\b(?:work from anywhere|anywhere in the world|worldwide|any (?:country|location)|no location restrictions?|all time ?zones|globally remote)\b", re.I)


def _unsaid_loc(loc, text):
    """Remote OK often gives no place. That is not the same as "anywhere": the advert has to say so."""
    if (loc or "").strip():
        return _clean_loc(loc)
    return "Worldwide" if WORLD_TEXT.search(text) else ""


def _iso(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            return datetime.fromtimestamp(int(v), timezone.utc).date().isoformat()
        return str(v)[:10]
    except Exception:
        return None


def _salary(lo, hi, cur="", per=""):
    try:
        lo = float(lo or 0); hi = float(hi or 0)
    except (TypeError, ValueError):
        return ""
    if not lo and not hi:
        return ""
    f = lambda v: f"{v/1000:.0f}k" if v >= 1000 else f"{v:g}"
    rng = f(lo) if not hi or hi == lo else (f(hi) if not lo else f"{f(lo)}–{f(hi)}")
    per = {"annual": "/yr", "year": "/yr", "yearly": "/yr", "hourly": "/hr", "hour": "/hr", "monthly": "/mo", "month": "/mo"}.get(str(per).lower(), "")
    return f"{(cur or '').upper()} {rng}{per}".strip()


def _with_salary(rec, sal):
    rec["salary"] = sal
    return rec


_SENIOR_LEVELS = {"senior", "director", "manager", "lead", "executive", "principal", "vp", "head"}


def _expired(v):
    try:
        return bool(v) and int(v) < time.time()
    except (TypeError, ValueError):
        return bool(_iso(v)) and _iso(v) < datetime.now(timezone.utc).date().isoformat()


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


REGION_NAMES = {"Worldwide", "Not stated", "Europe", "Asia-Pacific", "Latin America", "North America"}
JOBICY_GEO = {"United States": "usa", "Canada": "canada", "United Kingdom": "uk", "Germany": "germany", "France": "france",
              "Spain": "spain", "Netherlands": "netherlands", "Ireland": "ireland", "India": "india", "Brazil": "brazil",
              "Mexico": "mexico", "Philippines": "philippines", "Australia": "australia", "Poland": "poland",
              "Portugal": "portugal", "Italy": "italy", "Sweden": "sweden", "Argentina": "argentina", "Colombia": "colombia",
              "Europe": "europe", "Asia-Pacific": "apac", "Latin America": "latam"}
HIMALAYAS_COUNTRY = {"United States": "United States", "Canada": "Canada", "United Kingdom": "United Kingdom",
                     "India": "India", "Ireland": "Ireland", "Germany": "Germany", "Australia": "Australia"}


def _from_himalayas(role, countries=()):
    # Entry-level results per ticked country, two pages each, plus one unfiltered page.
    urls = []
    # Himalayas filters by plain country names, so any ticked country works (regions are skipped)
    picks = [c for c in countries if c not in REGION_NAMES][:4]
    for c in picks:
        for page in (1, 2):
            urls.append(f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(role)}"
                        f"&country={urllib.parse.quote(c)}&seniority=Entry-level&page={page}")
    urls.append("https://himalayas.app/jobs/api/search?q=" + urllib.parse.quote(role))
    jobs, errs = [], 0
    with ThreadPoolExecutor(3) as pool:
        for res in pool.map(lambda u: _safe(lambda: _board_json(u).get("jobs", [])), urls):
            if res is None:
                errs += 1
            else:
                jobs += res
    if errs == len(urls):
        raise RuntimeError("Himalayas did not answer")
    for j in jobs:
        if _expired(j.get("expiryDate")):
            continue
        lv = {x.lower().split("-")[0] for x in (j.get("seniority") or [])}
        if lv and lv <= _SENIOR_LEVELS | {"mid"} and not lv & {"entry", "junior", "mid"}:
            continue
        locs = j.get("locationRestrictions") or []
        yield _crawl._rec(j.get("companyName"), j.get("title"), " / ".join(locs) or "Worldwide",
                          j.get("applicationLink") or j.get("guid") or "",  # Himalayas terms: apply link passed through unchanged
                          _iso(j.get("pubDate")), W._strip_html(j.get("description") or j.get("excerpt") or ""),
                          "himalayas", j.get("guid"), ctry=locs, mode="remote", typ=j.get("employmentType", "")) | {
                          "salary": _salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod"))}, "Himalayas"


def _from_jobicy(role, countries=()):
    # latest feed plus Jobicy's own country filter for each ticked country (cached, so roles share calls)
    urls = ["https://jobicy.com/api/v2/remote-jobs?count=100"]
    urls += [f"https://jobicy.com/api/v2/remote-jobs?count=50&geo={JOBICY_GEO[c]}" for c in countries if c in JOBICY_GEO][:4]
    seen, jobs = set(), []
    for u in urls:
        try:
            for j in _board_json(u, timeout=12 if "geo=" in u else 20).get("jobs", []):
                if j.get("id") not in seen:
                    seen.add(j.get("id")); jobs.append(j)
        except Exception:
            continue
    for j in jobs:
        if str(j.get("jobLevel") or "").lower() in _SENIOR_LEVELS:
            continue
        typ = " ".join(j.get("jobType") or []) if isinstance(j.get("jobType"), list) else str(j.get("jobType") or "")
        yield _crawl._rec(j.get("companyName"), j.get("jobTitle"), _clean_loc(j.get("jobGeo")), j.get("url"),
                          _iso(j.get("pubDate")), W._strip_html(j.get("jobDescription") or j.get("jobExcerpt") or ""),
                          "jobicy", j.get("id"), mode="remote", typ=typ) | {
                          "salary": _salary(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"), j.get("salaryPeriod"))}, "Jobicy"


def _from_remoteok(role, countries=()):
    d = _board_json("https://remoteok.com/api")
    for j in d[1:] if isinstance(d, list) else []:
        text = W._strip_html(html.unescape(j.get("description") or ""))
        yield _crawl._rec(j.get("company"), j.get("position"), _unsaid_loc(j.get("location"), text), j.get("url"),
                          _iso(j.get("date")), text, "remoteok", j.get("id"),
                          mode="remote") | {"salary": _salary(j.get("salary_min"), j.get("salary_max"), "USD", "annual")}, "Remote OK"


# Remotive is left out on purpose: its terms forbid use on sites that gate jobs
# behind sign-up, and its free feed is only ~13 jobs (research/sources.md).
# Himalayas is switched off (11 Dec 2026): it answers 403 to every link check, so its links cannot be verified,
# and it carries fake and commission-only adverts. To bring it back, add _from_himalayas here.
BOARDS = [_from_jobicy, _from_remoteok]


def remote_boards(search, skills, progress, days=30, budget=25):
    """Remote-job boards (Himalayas, Jobicy, Remote OK), searched per role."""
    if "remote" not in search["modes"]:
        progress("Remote job boards skipped (Remote not ticked)")
        return []
    today = datetime.now(timezone.utc).date().toordinal()
    roles = search["roles"][:5]

    def one(task):
        b, role = task
        try:
            return role, list(b(role, search["countries"])), None
        except Exception as e:
            return role, [], f"{b.__name__[6:]}: {type(e).__name__}"

    # every (board, role) pair runs side by side within a time budget; anything still
    # running after it keeps going in the background and fills the cache for next time
    pool = ThreadPoolExecutor(8)
    futs = [pool.submit(one, (b, r)) for r in roles for b in BOARDS]
    done, late = wait(futs, timeout=budget)
    pool.shutdown(wait=False)
    results = [f.result() for f in done]
    if late:
        progress(f"Remote job boards: {len(late)} slow lookups skipped this time (cached for the next search)")

    jobs, seen, errors, scanned = [], set(), set(), 0
    floods = trust.floods([r for _, recs, _ in results for r, _ in recs])   # one advert pasted under many towns
    if True:
        for role, recs, err in results:
            if err:
                errors.add(err)
            for r, board in recs:
                scanned += 1
                if not _role_hit(role, r["title"]) or r["source"] + ":" + r["job_id"] in floods or len(r["desc"]) < 200:
                    continue
                p = r["posted"]
                if p:
                    try:
                        if datetime.fromisoformat(p[:10]).toordinal() < today - days:
                            continue
                    except ValueError:
                        pass
                job = _crawl.build(r, skills)
                if not job:
                    continue
                key = (job["company"].lower(), job["title"].lower())
                if key in seen:
                    continue
                if not (job["type"] in search["types"] and
                        any(c in search["countries"] or c == "Worldwide" for c in job["countries"])):  # worldwide remote fits anyone
                    continue
                seen.add(key)
                job["source"] = board
                if r.get("salary"):
                    job["salary"] = r["salary"]
                jobs.append(job)
    jobs = links_ok(jobs)
    for e in sorted(errors):
        progress(f"Remote boards: {e} did not answer")
    getattr(progress, "scanned", lambda n: None)(scanned)
    progress(f"Remote job boards: {len(jobs)} matching roles from {scanned} scanned (Jobicy, Remote OK)")
    return jobs


# ------------------------------------------------- national job services ----
# Sweden's public employment service (Arbetsförmedlingen) JobSearch API.
# Ads are licensed CC0 (research/national_sources.md). Recruiter contact details
# in "application_contacts" are never copied.

SWEDISH_RX = re.compile(r"\b(och|vi|du|för|med|erfarenhet|söker|arbete|tjänst|kunskap)\b", re.I)


def sweden(search, skills, progress, days=30):
    if not ({"Sweden", "Europe"} & set(search["countries"])):
        progress("Sweden (Arbetsförmedlingen) skipped (Sweden not ticked)")
        return []
    since = (datetime.now(timezone.utc).date().toordinal() - days)
    since_iso = datetime.fromordinal(since).date().isoformat() + "T00:00:00"
    hits, seen = [], set()
    for role in search["roles"][:5]:
        for extra in ("", "&experience=false"):
            url = ("https://jobsearch.api.jobtechdev.se/search?limit=100&q=" + urllib.parse.quote(role)
                   + "&published-after=" + since_iso + extra)
            try:
                d = _board_json(url, timeout=15)
            except Exception as e:
                progress(f"Sweden (Arbetsförmedlingen) did not answer ({type(e).__name__})")
                continue
            for h in d.get("hits", []):
                if h.get("id") not in seen:
                    seen.add(h.get("id")); hits.append(h)
    getattr(progress, "scanned", lambda n: None)(len(hits))
    jobs = []
    for h in hits:
        title = h.get("headline") or ""
        if not _role_hit(next((r for r in search["roles"] if _role_hit(r, title)), ""), title):
            continue
        addr = h.get("workplace_address") or {}
        wm = ((h.get("workplace_model") or {}).get("label") or "").lower()
        mode = "remote" if "distans" in wm or "remote" in wm else "hybrid" if "hybrid" in wm else "onsite"
        et = ((h.get("employment_type") or {}).get("label") or "").lower()
        dur = ((h.get("duration") or {}).get("label") or "").lower()
        perm = not (re.search(r"sommar|behov|säsong|feriejobb", et) or re.search(r"månad|vecka|dag|\d", dur))
        desc = ((h.get("description") or {}).get("text") or "")
        app = (h.get("application_details") or {}).get("url") or h.get("webpage_url")
        rec = _crawl._rec((h.get("employer") or {}).get("name") or "Employer", title,
                          ", ".join(x for x in (addr.get("city") or addr.get("municipality"), "Sweden") if x),
                          app, (h.get("publication_date") or "")[:10], desc, "sweden", h.get("id"),
                          ctry=["Sweden"], mode=mode, typ="permanent" if perm else "temporary")
        job = _crawl.build(rec, skills)
        if not job or job["mode"] not in search["modes"] or job["type"] not in search["types"]:
            continue
        if h.get("experience_required") is False and job["minYears"] is None:
            job["minYears"] = 0
        if SWEDISH_RX.search(title + " " + desc[:500]):
            job["labels"].append("Swedish-language posting")
        job["source"] = "Arbetsförmedlingen"
        job["spare"] = h.get("webpage_url")
        jobs.append(job)
    good = {j["id"] for j in links_ok(jobs)}
    for j in jobs:   # the employer's own page would not open: link to the service's page for the same job
        spare = j.pop("spare", None)
        if j["id"] not in good and spare:
            j["url"] = spare
    jobs = [j for j in jobs if j["id"] in good or BOARD_SITES.search((urllib.parse.urlparse(j["url"]).hostname or "").lower())]
    progress(f"Sweden (Arbetsförmedlingen): {len(jobs)} matching roles from {len(hits)} scanned")
    return jobs


SOURCES = [("Remote job boards", remote_boards), ("Job Bank", jobbank), ("Sweden (Arbetsförmedlingen)", sweden)]
