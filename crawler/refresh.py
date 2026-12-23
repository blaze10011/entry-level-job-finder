#!/usr/bin/env python3
"""
The whole job list in one go, for the free version of the site, which has no search server.

    python3 crawler/refresh.py --previous https://example.github.io/site/jobs.json --out site/jobs.json

Crawls the employers (crawl.py), then asks the live job boards (server/sources.py) for common entry-level
roles, since nobody can ask them at search time. A crawl that looks broken changes nothing and exits with 1.
Stdlib only.
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "server")]
import crawl      # noqa: E402
import sources    # noqa: E402
import watchlist as W  # noqa: E402

ROLES = [  # asked of Job Bank and Sweden's job service, five at a time
    "data analyst", "business analyst", "financial analyst", "customer service representative", "administrative assistant",
    "software developer", "web developer", "it support", "quality assurance", "network technician",
    "accounting clerk", "bookkeeper", "payroll clerk", "marketing coordinator", "sales representative",
    "project coordinator", "human resources assistant", "recruiter", "office administrator", "receptionist",
    "graphic designer", "lab technician", "engineering technician", "logistics coordinator", "legal assistant"]
MODES = {"remote", "hybrid", "onsite"}
TYPES = {"permanent", "temporary"}
BOARD_NAMES = {"Jobicy", "Remote OK", "Job Bank", "Arbetsförmedlingen"}
KEEP_HOURS = 36   # a board that does not answer keeps its last rows this long


class Everywhere(list):
    """A list of countries that says yes to any country."""
    def __contains__(self, x):
        return True


def five(xs):
    return [xs[i:i + 5] for i in range(0, len(xs), 5)]


def remote_boards(skills, log):
    """Every entry-level job on Jobicy and Remote OK, whatever its role."""
    rows, scanned = {}, {}
    geos = list(sources.JOBICY_GEO)
    for i in range(0, len(geos), 4):
        for fn in sources.BOARDS:
            if i and fn is sources._from_remoteok:
                continue
            try:
                for r, board in fn("", geos[i:i + 4]):
                    scanned[r["source"] + r["job_id"]] = 1
                    rows[r["source"] + ":" + r["job_id"]] = (r, board)
            except Exception as e:
                log(f"{fn.__name__}: {type(e).__name__}")
    floods = sources.trust.floods([r for r, _ in rows.values()])
    oldest = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
    jobs = []
    for jid, (r, board) in rows.items():
        if jid in floods or len(r["desc"]) < 200 or (r["posted"] or "9") < oldest:
            continue
        j = crawl.build(r, skills)
        if j and j["countries"] != ["Not stated"]:
            j["source"] = board
            if r.get("salary"):
                j["salary"] = r["salary"]
            jobs.append(j)
    return sources.links_ok(jobs, budget=300), len(scanned)


def collect(log):
    """(jobs from the boards, postings looked at)"""
    skills, jobs, total = crawl.load_skills(), [], 0

    class Progress:
        def __call__(self, msg):
            log(msg)

        def scanned(self, n):
            nonlocal total
            total += n
    say = Progress()
    try:
        got, n = remote_boards(skills, log)
        jobs += got
        total += n
        log(f"Remote job boards: {len(got)} jobs from {n} postings")
    except Exception as e:
        log(f"Remote job boards failed: {type(e).__name__}")
    links_ok = sources.links_ok
    sources.links_ok = lambda js, budget=10: links_ok(js, budget=120)   # nobody is waiting, so links get the time they need
    try:
        for roles in five(ROLES):
            search = {"roles": roles, "countries": Everywhere(["Canada", "Sweden"]), "types": TYPES, "modes": MODES}
            for fn, extra in ((sources.jobbank, {"max_reads": 60, "budget": 150}), (sources.sweden, {})):
                try:
                    jobs += fn(search, skills, say, **extra)
                except Exception as e:
                    log(f"{fn.__name__} failed: {type(e).__name__}")
    finally:
        sources.links_ok = links_ok
    return jobs, total


def merge(out, board_jobs, previous, now):
    """Adds the boards' jobs to a crawl. An employer's own advert wins over a board's copy of it."""
    key = lambda j: (j["company"].lower().strip(), j["title"].lower().strip())
    have, ids = {key(j) for j in out["jobs"]}, {j["id"] for j in out["jobs"]}
    before = {j["id"]: j for j in previous.get("jobs", [])}
    answered = {j["source"] for j in board_jobs}
    since = (now - timedelta(hours=KEEP_HOURS)).isoformat()
    kept = [dict(j, seen=j.get("seen") or previous.get("generated")) for j in previous.get("jobs", [])
            if j.get("source") in BOARD_NAMES - answered and (j.get("seen") or previous.get("generated") or "") > since]
    stamp = now.isoformat(timespec="seconds")
    for j in board_jobs + kept:
        if j["id"] in ids or key(j) in have:
            continue
        ids.add(j["id"])
        old = before.get(j["id"])
        j["added"] = (old.get("added") or old.get("posted")) if old else stamp
        out["jobs"].append(j)
    out["jobs"].sort(key=lambda j: j["posted"] or "", reverse=True)
    return out


def read_previous(where, fallback):
    if where:
        try:
            # the host keeps copies for ten minutes; a new address each time gets the list as it is now
            fresh = f"{where}{'&' if '?' in where else '?'}t={int(datetime.now(timezone.utc).timestamp())}"
            req = urllib.request.Request(fresh, headers={"User-Agent": "EntryLevelJobFinder", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=60, context=W._CTX) as r:
                return json.loads(r.read())
        except Exception as e:
            print(f"no list at {where} yet ({type(e).__name__}); using {fallback}", file=sys.stderr)
    with open(fallback) as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--previous", default="", help="address of the list now on the site")
    ap.add_argument("--out", default=os.path.join(HERE, "..", "site", "jobs.json"))
    ap.add_argument("--keep", action="store_true", help="fetch the list now on the site and stop: no crawl")
    a = ap.parse_args()
    log = lambda m: print(m, file=sys.stderr, flush=True)
    previous = read_previous(a.previous, a.out)
    if a.keep:
        out = previous
    else:
        own = dict(previous, jobs=[j for j in previous["jobs"] if j.get("source") not in BOARD_NAMES])
        out = crawl.run(log=log, previous=own)
        if crawl.looks_broken(out, own):
            sys.exit(f"only {len(out['jobs'])} jobs found against {len(own['jobs'])} last time; nothing published")
        board_jobs, n = collect(log)
        out["rolesScanned"] += n
        merge(out, board_jobs, previous, datetime.now(timezone.utc))
    with open(a.out + ".tmp", "w") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(a.out + ".tmp", a.out)
    log(f"{len(out['jobs'])} jobs, {out['employersOk']} of {out['employers']} employers, made {out['generated']}")


if __name__ == "__main__":
    main()
