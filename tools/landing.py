"""
Plain pages that search engines can read: one per kind of job and country, one per country, and a list of them all.

The search itself runs in the browser, so without these a search engine sees a single page. Each page is made from
the list at build time and says something of its own: how many jobs, who is hiring, which skills come up, and the jobs.

Only adverts from employers' own feeds are used. The job boards' terms do not allow their adverts to be passed to
Google's job search, so there is no JobPosting markup here either. A page with too few jobs stays at its address,
so old links keep working, but asks search engines to leave it out. Stdlib only.
"""
import html
import json
import re
from collections import Counter
from datetime import datetime

LEAST = 5        # jobs a page needs before search engines are asked to list it
SHOWN = 40       # jobs listed on a page

# address part, name in a sentence, what the search box gets, titles that belong
ROLES = [
    ("analyst", "analyst", "analyst", r"\banalyst\b"),
    ("data-analyst", "data analyst", "data analyst", r"\bdata\b.{0,20}\banalyst|\banalyst\b.{0,8}\bdata\b"),
    ("business-analyst", "business analyst", "business analyst", r"\bbusiness\b.{0,14}\banalyst"),
    ("financial-analyst", "financial analyst", "financial analyst", r"\bfinanc\w+\b.{0,14}\banalyst|\bfp ?& ?a\b"),
    ("software-engineer", "software engineer", "software engineer", r"\bsoftware\b.{0,20}\b(?:engineer|developer)|\b(?:front-?end|back-?end|full[- ]?stack|web|java|python|mobile|ios|android)\b.{0,14}\b(?:engineer|developer)"),
    ("data-science-ai", "data science and AI", "data scientist,machine learning engineer,data engineer", r"\bdata (?:scien|engineer)|\bmachine learning\b|\bai engineer"),
    ("customer-service", "customer service", "customer service", r"\bcustomer (?:service|support|care|experience|success)\b"),
    ("sales", "sales", "sales", r"\bsales\b|\bbusiness development\b|\baccount executive\b"),
    ("marketing", "marketing", "marketing", r"\bmarketing\b|\bsocial media\b|\bseo\b"),
    ("accounting", "accounting and payroll", "accountant,bookkeeper,payroll", r"\baccount(?:ant|ing|s)\b|\bbookkeep|\bpayroll\b"),
    ("hr-recruitment", "HR and recruitment", "hr,recruiter", r"\bhuman resources\b|\bhr\b|\brecruit|\btalent\b|\bpeople op"),
    ("it-support", "IT support", "it support", r"\bit (?:support|technician)\b|\bhelp ?desk\b|\bservice desk\b|\bdesktop support\b|\btechnical support\b"),
    ("admin", "admin and office", "administrator,receptionist", r"\badministrat(?:or|ive)\b|\breceptionist\b|\boffice (?:assistant|coord)"),
    ("project-coordinator", "project and operations coordinator", "project coordinator,operations coordinator", r"\b(?:project|program\w*|operations) (?:coordinator|assistant|associate|analyst)\b"),
    ("design", "design", "designer", r"\bdesigner\b"),
    ("graduate", "graduate", "new grad", r"\bgraduate\b|\bnew grad|\btrainee\b|\bearly careers?\b(?! (?:partner|recruit|manager|lead|team))"),
    ("internship", "internship", "internship", r"\bintern(?:ship)?s?\b|\bco-?op\b|\bworking student\b"),
    ("remote", "remote", "", ""),
]
COUNTRIES = [  # address part, name in the list, name in a sentence
    ("united-kingdom", "United Kingdom", "the UK"), ("united-states", "United States", "the United States"), ("canada", "Canada", "Canada"),
    ("india", "India", "India"), ("australia", "Australia", "Australia"), ("new-zealand", "New Zealand", "New Zealand"),
    ("ireland", "Ireland", "Ireland"), ("singapore", "Singapore", "Singapore"), ("germany", "Germany", "Germany"),
    ("netherlands", "Netherlands", "the Netherlands"), ("spain", "Spain", "Spain"), ("malaysia", "Malaysia", "Malaysia"),
    ("philippines", "Philippines", "the Philippines"),
]
MODES = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}
# only things an advert names on purpose: words such as "recruiting" and "reporting" turn up in the small print of most adverts
TOOLS = set("""SQL Python Excel Tableau R SAS SPSS Snowflake Java JavaScript TypeScript React Node.js C# C++ Go Rust Ruby PHP Kotlin Swift AWS Azure GCP Docker Kubernetes
Terraform Linux Git Salesforce HubSpot Zendesk Jira Confluence SAP Figma NetSuite QuickBooks Xero Looker dbt Airflow Spark Alteryx VBA Workday ServiceNow Photoshop
Illustrator Intercom Marketo Selenium BigQuery""".split()) | {"Power BI", "Google Analytics", "Google Ads", "Google Sheets", "Power Automate", "Active Directory", "Adobe Creative Suite", ".NET"}
esc = lambda s: html.escape(str(s or ""), quote=True)


def _place(job):
    """A short place from a feed's own wording: 'DE Bamberg 220|Street 1|...' -> 'Bamberg'."""
    parts = [p.strip() for p in job["location"].split(" / ") if p.strip()]
    first = re.sub(r"^[A-Z]{2} (?=[A-Z][a-z])", "", (parts or [""])[0].split("|")[0])
    first = re.sub(r"\s+\d[\d ]*(?:SULTAN.*)?$", "", first)
    bits = [b.strip() for b in first.split(",") if b.strip()]
    bits = [b for b in bits if b not in job["countries"]] or bits[:1]
    if len(bits) > 1 and (re.fullmatch(r"[A-Z]{2,3}", bits[-1]) or bits[-1] in job["countries"]) and not (bits[-1] in STATES and "United States" in job["countries"]):
        bits.pop()
    text = ", ".join(dict.fromkeys(bits[:2]))[:48] or "Not stated"
    return text + (f" +{len(parts) - 1}" if len(parts) > 1 else "")


STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())


def _once(jobs):
    """One row per job at an employer, however many towns it is listed in, newest first."""
    seen, out = set(), []
    for j in sorted(jobs, key=lambda j: j["posted"] or "", reverse=True):
        k = (j["company"].lower(), re.sub(r"\W+", "", j["title"].lower()))
        if k not in seen:
            seen.add(k)
            out.append(j)
    return out


def _day(iso):
    d = datetime.fromisoformat(iso[:10])
    return f"{d.day} {d:%B %Y}"


def _short(iso):
    d = datetime.fromisoformat(iso[:10])
    return f"{d.day} {d:%b}"


def _table(jobs):
    rows = "".join(
        f'<tr><td><a href="{esc(j["url"])}" target="_blank" rel="noopener">{esc(j["title"])}</a><br><span class="fine">{esc(j["company"])}</span></td>'
        f'<td>{esc(_place(j))}</td><td>{MODES[j["mode"]]}</td><td>{"Not stated" if j["minYears"] is None else "None" if j["minYears"] == 0 else str(j["minYears"]) + "+ years"}</td>'
        f'<td class="nw">{_short(j["posted"]) if j["posted"] else ""}</td></tr>' for j in jobs[:SHOWN])
    return ('<div class="tw"><table><thead><tr><th scope="col">Job</th><th scope="col">Place</th><th scope="col">Work style</th>'
            f'<th scope="col">Experience asked</th><th scope="col">Posted</th></tr></thead><tbody>{rows}</tbody></table></div>')


def _facts(jobs):
    """What these adverts have in common, counted from the adverts themselves."""
    n, out = len(jobs), []
    who = Counter(j["company"] for j in jobs).most_common(5)
    if n >= LEAST and len(who) > 1:
        out.append(f"<li><b>Hiring now:</b> {', '.join(esc(c) + (f' ({k})' if k > 1 else '') for c, k in who)}.</li>")
    skills = [(s, k) for s, k in Counter(s for j in jobs for s in j["skills"] if s in TOOLS).most_common(6) if k >= max(2, n * .1)]
    if skills:
        out.append(f"<li><b>Tools and languages named most:</b> {', '.join(f'{esc(s)} ({k} of {n})' for s, k in skills)}.</li>")
    away = sum(j["mode"] != "onsite" for j in jobs)
    if away:
        out.append(f"<li><b>Remote or hybrid:</b> {away} of {n}.</li>")
    low = sum(j["minYears"] is not None and j["minYears"] <= 1 for j in jobs)
    if low:
        out.append(f"<li><b>Ask for one year of experience or less:</b> {low} of {n}. Many others do not state a number.</li>")
    return f"<h2>What these adverts have in common</h2><ul>{''.join(out)}</ul>" if out else ""


def _links(title, items):
    return f'<h2>{title}</h2><ul class="cols">{"".join(f"<li><a href={chr(34)}{u}{chr(34)}>{esc(t)}</a> <span class={chr(34)}fine{chr(34)}>{n}</span></li>" for u, t, n in items)}</ul>' if items else ""


def _page(shell, name, title, desc, h1, lede, body, crumbs, site, index=True):
    trail = " › ".join(f'<a href="{u}">{esc(t)}</a>' if u else esc(t) for t, u in crumbs)
    ld = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": t, "item": (site + ("/" if u == "../" else "/jobs/" + ("" if u == "./" else u)) if u else f"{site}/jobs/{name}")}
        for i, (t, u) in enumerate(crumbs, 1)]}
    head, foot = shell
    head = re.sub(r"<title>.*?</title>", f"<title>{esc(title)}</title>", head, flags=re.S)
    head = re.sub(r'<meta name="description" content="[^"]*">', f'<meta name="description" content="{esc(desc)}">' + ("" if index else '\n<meta name="robots" content="noindex,follow">'), head)
    head = head.replace("</head>", f'<script type="application/ld+json">{json.dumps(ld).replace("<", chr(92) + "u003c")}</script>\n</head>')
    return (f'{head}<main id="main"><div class="wrap wide">\n<p class="fine crumbs">{trail}</p>\n<h1>{esc(h1)}</h1>\n<p class="lede">{lede}</p>\n{body}\n</div></main>\n{foot}')


def make(data, shell, site):
    """{file name under jobs/: html}, [file names search engines should list]. `shell` is (head, foot) of an information page."""
    day = _day(data["generated"])
    jobs = [j for j in data["jobs"] if not j.get("source") and not any(l.endswith("-language posting") or l == "French required" for l in j["labels"])]
    got = {}   # (role, country) -> jobs
    for cs, cn, _ in COUNTRIES:
        here = _once(j for j in jobs if cn in j["countries"])
        got[None, cs] = here
        for rs, _, _, rx in ROLES:
            got[rs, cs] = [j for j in here if (re.search(rx, j["title"], re.I) if rx else j["mode"] == "remote")]
    pages, listed = {}, []
    link = lambda roles, cn: "../?" + "&amp;".join(x for x in ([f"roles={esc(roles.replace(' ', '+'))}"] if roles else []) + [f"in={cn.replace(' ', '+')}"] if x)
    count = lambda n: f"{n} {'job' if n == 1 else 'jobs'}"
    for cs, cn, said in COUNTRIES:
        here = got[None, cs]
        for rs, rn, search, _ in ROLES:
            js, name = got[rs, cs], f"{rs}-{cs}.html"
            h1 = f"{'Remote entry-level' if rs == 'remote' else 'Entry-level ' + rn if rs not in ('graduate', 'internship') else rn.capitalize() if rs == 'graduate' else 'Internship'} jobs in {said}"
            if rs == "internship":
                h1 = f"Internships in {said}"
            n = len(js)
            button = link(search, cn) if search else link("", cn).replace("in=", "roles=new+grad,assistant,associate&amp;style=remote&amp;in=")
            lede = (f"{count(n)} that {'does' if n == 1 else 'do'} not ask for more than three years of experience, posted in the last 30 days by the employers themselves. Updated {day}." if n
                    else f"No open adverts right now. The list was checked on {day} and is refreshed two or three times a day.")
            body = f'<p><a class="back" href="{button}">Search and filter these jobs</a></p>\n'
            if js:
                body += _facts(js) + f"<h2>{'The newest ' + str(SHOWN) if n > SHOWN else 'The jobs'}</h2>" + _table(js)
            body += _links(f"The same kind of job elsewhere", [(f"{rs}-{o}.html", f"{on}", len(got[rs, o])) for o, on, _ in COUNTRIES if o != cs and len(got[rs, o]) >= LEAST])
            body += _links(f"Other entry-level jobs in {said}", [(f"{r}-{cs}.html", m[0].upper() + m[1:], len(got[r, cs])) for r, m, _, _ in ROLES if r != rs and len(got[r, cs]) >= LEAST])
            ok = n >= LEAST
            pages[name] = _page(shell, name, f"{h1} ({day.split(' ', 1)[1]})", f"{count(n)}, none asking for more than 3 years of experience, straight from employers. Free, no account. Updated {day}.",
                                h1, lede, body, [("Home", "../"), ("Jobs by country", "./"), (cn, f"{cs}.html"), (rn[0].upper() + rn[1:], "")], site, ok)
            if ok:
                listed.append(name)
        h1 = f"Entry-level jobs in {said}"
        body = (f'<p><a class="back" href="{link("new grad", cn)}">Search jobs in {esc(said)}</a></p>\n'
                + _links("By kind of job", [(f"{r}-{cs}.html", m[0].upper() + m[1:], len(got[r, cs])) for r, m, _, _ in ROLES if len(got[r, cs]) >= LEAST])
                + _facts(here) + f"<h2>The newest {min(SHOWN, len(here))}</h2>" + _table(here))
        pages[f"{cs}.html"] = _page(shell, f"{cs}.html", f"{h1}: {len(here):,} open now", f"{len(here):,} jobs in {said}, none asking for more than 3 years of experience, posted by employers in the last 30 days. Free, no account.",
                                    h1, f"{len(here):,} jobs that do not ask for more than three years of experience, posted in the last 30 days by the employers themselves. Updated {day}.", body,
                                    [("Home", "../"), ("Jobs by country", "./"), (cn, "")], site, len(here) >= LEAST)
        if len(here) >= LEAST:
            listed.append(f"{cs}.html")
    body = "".join(_links(cn, [(f"{cs}.html", "All entry-level jobs", len(got[None, cs]))] + [(f"{r}-{cs}.html", m[0].upper() + m[1:], len(got[r, cs])) for r, m, _, _ in ROLES if len(got[r, cs]) >= LEAST])
                   for cs, cn, _ in COUNTRIES if len(got[None, cs]) >= LEAST)
    pages["index.html"] = _page(shell, "", "Entry-level jobs by country and kind of job", "Browse jobs that do not ask for more than three years of experience, by country and kind of job. Free, no account, refreshed every day.",
                                "Entry-level jobs by country", f"No job here asks for more than three years of experience, and each was posted by the employer in the last 30 days. Updated {day}.", body,
                                [("Home", "../"), ("Jobs by country", "")], site)
    listed.insert(0, "")
    return pages, listed
