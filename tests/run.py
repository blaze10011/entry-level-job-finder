#!/usr/bin/env python3
"""Quick checks of the rules that decide which jobs are shown. Makes no requests.

    python3 tests/run.py
"""
import json
import os
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "server"), os.path.join(ROOT, "crawler")]
import app      # noqa: E402
import crawl    # noqa: E402

bad = n = 0


def check(what, got, want):
    global bad, n
    n += 1
    if got != want:
        bad += 1
        print(f"WRONG  {what}: got {got!r}, wanted {want!r}")


# years of experience: each is read as this many, or None when it is not a requirement
def years(text):
    exp = crawl.W._scan_experience(crawl.years_text(text))
    kind, low = crawl.T.parse_exp_years(exp)
    return low if kind == "stated" else None


for text, want in [("Requires five (5) years of experience in sales.", 5), ("5+ yrs experience with SQL", 5), ("Mindestens 5 Jahre Berufserfahrung", 5),
                   ("at least 2 years of experience", 2), ("You must be 18 years of age or over", None), ("Voted best employer 10 years running", None)]:
    check(f"years in {text!r}", years(text), want)

# senior titles are left out
for title, want in [("Data Analyst", True), ("Senior Data Analyst", False), ("Head of Sales", False), ("Open application", False), ("Graduate Engineer", True)]:
    check(f"title kept {title!r}", bool(crawl.title_ok({"title": title, "company": "Acme"})), want)

# which figure is the one asked for, when an advert gives several
for text, want in [("You have 5+ years of experience in sales, and 2 years of experience with SQL.", 5), ("3+ years of experience required, 5+ years of experience preferred.", 3),
                   ("2 years of experience with a degree or 5 years of experience without.", 2), ("Our team has 20 years of experience.", None), ("I led teams at Acme for 5 years. You have 1-5 years of experience.", 1), ("3 to 5+ years of experience. Degree from a 4-year institution, or equivalent experience.", 3),
                   ("Your data may be kept for 2 years from our last exchange.", None)]:
    check(f"years asked in {text!r}", crawl.asked_years(crawl.years_text(text)), want)

# jobs that need a licence or years behind them, and adverts that are not a job
for title, want in [("Physician - Part Time", False), ("Nurse Practitioner", False), ("RVP Enterprise", False), ("Psychologist Assistant, Graduate", True), ("Spa Therapist", True),
                    ("Standortleiter (m/f/d)", False), ("Don't see what you are looking for?", False), ("Early Careers Waitlist 2027", False)]:
    check(f"title kept {title!r}", bool(crawl.title_ok({"title": title, "company": "Acme"})), want)

# adverts on open boards that sell trading, and places a board does not give
import sources  # noqa: E402
import trust    # noqa: E402
bait = "No prior professional experience is required, training and guidance are provided. Observe and support trading processes on digital asset markets."
check("trading bait on an open board", trust.problem("Acme", "Entry-Level Market Specialist", bait, open_board=True) != "", True)
check("the same words from an employer's own feed", trust.problem("Acme", "Market Specialist", bait), "")
check("a board that gives no place", sources._unsaid_loc("", "Join our team in sales."), "")
check("an advert that says anywhere", sources._unsaid_loc("", "Work from anywhere, all time zones."), "Worldwide")
check("company with an ampersand", sources.JB._clean("Windows &amp; Doors"), "Windows & Doors")

# an employer that misses one refresh keeps its jobs; one whose feed is gone does not
import datetime as _dt         # noqa: E402
import tempfile                # noqa: E402
import urllib.error            # noqa: E402
now = _dt.datetime.now(_dt.timezone.utc)
row = lambda i, slug: {"id": f"lever:{slug}:{i}", "company": slug, "title": "Data Analyst", "location": "London", "url": "https://jobs.lever.co/x/1", "posted": now.date().isoformat(),
                       "countries": ["United Kingdom"], "mode": "onsite", "type": "permanent", "minYears": None, "labels": [], "skills": [], "salary": "", "checked": now.isoformat()}
def _fails(e):
    raise urllib.error.HTTPError("u", {"gone": 404, "slip": 500}[e["slug"]], "", {}, None)
with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
    json.dump({"employers": [{"company": s, "ats": "lever", "slug": s} for s in ("gone", "slip")]}, f); f.flush()
    real, sleep, crawl.time.sleep = crawl.FETCH["lever"], crawl.time.sleep, lambda s: None
    crawl.FETCH["lever"] = _fails
    try:
        for hours, want in [(5, ["slip"]), (60, [])]:
            old = {"generated": (now - _dt.timedelta(hours=hours)).isoformat(), "jobs": [row(1, "gone"), row(2, "slip")]}
            check(f"rows kept {hours} h after the last answer", [j["company"] for j in crawl.run(employers_path=f.name, previous=old)["jobs"]], want)
    finally:
        crawl.FETCH["lever"], crawl.time.sleep = real, sleep
for title, want in [("Mid Market Account Executive", False), ("Talent Partner", False), ("Partner Support Advisor", True)]:
    r = dict(source="lever:x", job_id="1", company="Acme", title=title, location="London", url="https://x.co/1", posted="", desc="Join our team.", ctry=[], mode="", type="")
    check(f"unstated years, {title!r}", bool(crawl.build(r, [])), want)

# temporary, whatever the feed says
for title, want in [("SEO Specialist - Alternance", "temporary"), ("Risk Apprentice - Edinburgh", "temporary"), ("Account Executive, Early Stage - DACH", "permanent"),
                    ("Contract Management Advisor", "permanent"), ("Administrator, Credit Data (Contract)", "temporary")]:
    check(f"type of {title!r}", crawl.type_of("Full time", title, ""), want)

# where a job is
for loc, want in [("Texas - Remote", ["United States"]), ("Auckland", ["New Zealand"]), ("Bishop Auckland, England, GB", ["United Kingdom"]), ("DE Celle 604 | Wernerusstr. 29|Celle", ["Germany"]),
                  ("Armenia / Egypt", ["Armenia", "Egypt"]), ("Remote", ["Not stated"]), ("Remote-United-States", ["United States"]), ("Motherwell", ["United Kingdom"]), ("Escazu, CRI", ["Costa Rica"]), ("Bukarest", ["Romania"])]:
    check(f"countries in {loc!r}", crawl.countries_of(loc, (), "IT Engineer"), want)
check("country from the text", crawl.country_from_text("We offer dental cover and a 401(k) plan."), "United States")

# the language of a posting
en = "We are looking for an analyst to join our team in Berlin. You will work with the product managers and help us to understand our customers. " * 3
de = "Wir suchen für unser Team in Berlin einen Analysten. Du arbeitest mit den Produktmanagern und hilfst uns, die Kunden besser zu verstehen. " * 3
fr = "Nous recherchons un analyste pour notre équipe à Paris. Vous travaillerez avec les chefs de produit et vous aiderez les clients dans la ville. " * 3
for text, want in [(en, ""), (de, "German"), (fr, "French"), ("Kurz", "")]:
    check(f"language of {text[:30]!r}", crawl.language_of(text), want)

# the server: which postings are the same job, and what a search may ask for
key = lambda t: app.job_key({"company": "Acme", "title": t})
check("same job, other spelling", key("Data Analyst!"), key("data  analyst"))
check("two Japanese titles differ", key("営業担当") == key("人事担当"), False)
s = app.clean_search({"roles": ["Data Analyst"] * 50, "countries": ["Canada"], "types": ["permanent", "x"], "modes": ["remote"]})
check("a search has at most 6 roles", len(s["roles"]) <= 6, True)
check("unknown job types are dropped", s["types"], ["permanent"])
check("every source in the page's content rules", "default-src 'self'" in app.SECURITY["Content-Security-Policy"], True)

# the pages search engines read
sys.path.insert(0, os.path.join(ROOT, "tools"))
import landing  # noqa: E402
def _job(i, title="Data Analyst", **more):
    return dict({"id": f"lever:a:{i}", "company": f"Firm {i} <b>", "title": f"{title} {i}", "location": "London, England, GB", "url": "https://x.co/1", "posted": "2026-12-01", "countries": ["United Kingdom"],
                 "mode": "remote", "type": "permanent", "minYears": None, "labels": [], "skills": ["SQL", "Recruiting"]}, **more)
data = {"generated": "2026-12-24T00:00:00+00:00", "jobs": [_job(i) for i in range(6)] + [_job(9, "Board Data Analyst", source="Remote OK"), _job(8, "German Data Analyst", labels=["German-language posting"])]}
pages, listed = landing.make(data, ('<title>x</title><meta name="description" content="x"></head>', "<footer>"), "https://s.co")
uk = pages["data-analyst-united-kingdom.html"]
check("a page with enough jobs is offered to search engines", ("data-analyst-united-kingdom.html" in listed, "noindex" in uk), (True, False))
check("a page with none is not", ("sales-india.html" in listed, "noindex" in pages["sales-india.html"]), (False, True))
check("job boards' adverts and other languages stay out", ("Board Data" in uk, "German Data" in uk, "6 jobs that do not ask" in uk), (False, False, True))
check("adverts cannot add their own HTML", "Firm 1 <b>" in uk, False)
check("no markup for Google's job search", "JobPosting" in uk, False)
check("boilerplate is not called a skill", ("SQL (6 of 6)" in uk, "Recruiting" in uk), (True, False))

# the job list itself
with open(os.path.join(ROOT, "site", "jobs.json")) as f:
    jobs = json.load(f)["jobs"]
check("every job has its own id", len({j["id"] for j in jobs}), len(jobs))
check("every job links to a web address", [j["id"] for j in jobs if not j["url"].startswith("https://") and not j["url"].startswith("http://")], [])
check("no job asks for more than 3 years", [j["id"] for j in jobs if (j["minYears"] or 0) > 3], [])

print(f"crawler and server: {n - bad} of {n} right", flush=True)
node = shutil.which("node")
page = subprocess.run([node, os.path.join(HERE, "page.js")]).returncode if node else print("page: skipped, Node is not installed") or 0
sys.exit(1 if bad or page else 0)
