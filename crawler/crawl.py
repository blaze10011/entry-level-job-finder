#!/usr/bin/env python3
"""
Daily crawler for the candidate website.

Polls every employer in employers.json through its ATS's public JSON feed and
labels each fresh, entry-level role with three things the candidate filters on:

    countries  where the role can be done ("Canada", "United States", "Worldwide"...)
    mode       remote | hybrid | onsite
    type       permanent | temporary  (contract, fixed-term, internship, seasonal)

It keeps only roles that hold for ANY candidate: posted in the window, not a
senior title, lower bound of years required <= 3, not an aggregator repost.
Rules that depend on the person (travel, French,
students only) become labels the site shows instead of drops. Skills are
matched against site/skills.json, the same list the page uses, so the JD body
never ships to the browser.

    python3 crawl.py --out ../site/jobs.json            # default 30-day window
    python3 crawl.py --days 14 --workers 16

Stdlib only. Run it once a day (cron, GitHub Actions, a scheduled task).
"""
import argparse
import hashlib
import html
import json
import os
import re
import sys
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import linkcheck       # noqa: E402
import trust           # noqa: E402
import watchlist as W  # noqa: E402  (HTTP and text helpers)
import triage as T     # noqa: E402  (title and years rules)

SKILLS_PATH = os.path.join(HERE, "..", "site", "skills.json")

# ------------------------------------------------------------- countries ----

COUNTRY_NAMES = {
    "Canada": ["canada", "ca", "can"],
    "United States": ["united states", "united states of america", "usa", "us", "u.s", "u.s.a"],
    "United Kingdom": ["united kingdom", "uk", "gb", "great britain", "england", "scotland", "wales"],
    "Ireland": ["ireland", "ie"], "Germany": ["germany", "de", "deutschland"],
    "France": ["france", "fr"], "Netherlands": ["netherlands", "nl", "the netherlands"],
    "Spain": ["spain", "es"], "Portugal": ["portugal", "pt"], "Poland": ["poland", "pl"],
    "Italy": ["italy", "it"], "Sweden": ["sweden", "se"], "Switzerland": ["switzerland", "ch"],
    "India": ["india", "in"], "Singapore": ["singapore", "sg"], "Australia": ["australia", "au"],
    "New Zealand": ["new zealand", "nz"], "Japan": ["japan", "jp"], "South Korea": ["korea", "south korea", "kr"],
    "China": ["china", "cn"], "Hong Kong": ["hong kong", "hk"], "Philippines": ["philippines", "ph"],
    "Israel": ["israel", "il"], "United Arab Emirates": ["united arab emirates", "uae", "ae"],
    "Brazil": ["brazil", "brasil", "br"], "Mexico": ["mexico", "mx"], "Argentina": ["argentina", "ar"],
    "Colombia": ["colombia", "co"], "Chile": ["chile", "cl"], "Peru": ["peru"],
    "Belgium": ["belgium", "be"], "Austria": ["austria", "at"], "Denmark": ["denmark", "dk"],
    "Norway": ["norway", "no"], "Finland": ["finland", "fi"], "Czechia": ["czechia", "czech republic", "cz"],
    "Romania": ["romania", "ro"], "Hungary": ["hungary", "hu"], "Bulgaria": ["bulgaria", "bg"],
    "Greece": ["greece", "gr"], "Turkey": ["turkey", "türkiye", "tr"], "Serbia": ["serbia", "rs"],
    "Ukraine": ["ukraine", "ua"], "Estonia": ["estonia", "ee"], "Lithuania": ["lithuania", "lt"],
    "Indonesia": ["indonesia", "id"], "Malaysia": ["malaysia", "my"], "Thailand": ["thailand", "th"],
    "Vietnam": ["vietnam", "viet nam", "vn"], "Taiwan": ["taiwan", "tw"], "Pakistan": ["pakistan", "pk"],
    "Bangladesh": ["bangladesh"], "Sri Lanka": ["sri lanka", "lk"], "Saudi Arabia": ["saudi arabia", "ksa"],
    "Egypt": ["egypt", "eg"], "Nigeria": ["nigeria", "ng"], "Kenya": ["kenya", "ke"],
    "South Africa": ["south africa", "za"], "Costa Rica": ["costa rica", "cr"], "Uruguay": ["uruguay", "uy"],
    "Luxembourg": ["luxembourg", "lu"], "Latvia": ["latvia", "lv"], "Croatia": ["croatia", "hrvatska", "hr"],
    "Slovenia": ["slovenia", "si"], "Slovakia": ["slovakia"], "Cyprus": ["cyprus", "cy"], "Malta": ["malta"],
    "Iceland": ["iceland"], "Albania": ["albania"], "Kosovo": ["kosovo", "xk"], "Morocco": ["morocco"],
    "Ghana": ["ghana", "gh"], "Ivory Coast": ["ivory coast", "côte d'ivoire", "cote d'ivoire"],
    "Qatar": ["qatar", "qa"], "Kuwait": ["kuwait", "kw"], "Bahrain": ["bahrain", "bh"], "Jordan": ["jo"],
    "Kazakhstan": ["kazakhstan", "kz"], "Azerbaijan": ["azerbaijan"], "Cambodia": ["cambodia", "kh"],
    "North Macedonia": ["north macedonia"], "Zimbabwe": ["zimbabwe"], "Myanmar": ["myanmar"], "Trinidad and Tobago": ["trinidad and tobago", "trinidad"], "Armenia": ["armenia"], "Algeria": ["algeria"], "Brunei": ["brunei", "brunei darussalam"],
    "Guernsey": ["guernsey"], "Monaco": ["monaco"], "Guadeloupe": ["guadeloupe"], "Martinique": ["martinique"],
    "Bolivia": ["bolivia", "bo"], "Ecuador": ["ecuador", "ec"], "Panama": ["panama"], "Dominican Republic": ["dominican republic"],
}
# codes that are also a US state or Canadian province: trusted only in a feed's own country field
FIELD_CODE = {"pe": "Peru", "sk": "Slovakia", "mt": "Malta", "al": "Albania", "ma": "Morocco", "az": "Azerbaijan",
              "pa": "Panama", "bd": "Bangladesh", "do": "Dominican Republic", "is": "Iceland", "sa": "Saudi Arabia"}
CODE = {}
for _c, _alts in COUNTRY_NAMES.items():
    for _a in _alts:
        CODE[_a] = _c
CITIES = {
    "Canada": "toronto|vancouver|montr[eé]al|calgary|ottawa|edmonton|waterloo(?!\\W+au)|kitchener|mississauga|halifax|winnipeg|victoria(?!\\W+au)|quebec city|markham|burnaby",
    "United States": "new york|nyc|san francisco|seattle|austin|chicago|boston|denver|los angeles|atlanta|miami|dallas|houston|washington,? d\\.?c|bay area|silicon valley|portland|philadelphia|salt lake|phoenix|nashville|raleigh|pittsburgh|minneapolis",
    "United Kingdom": "london(?!,? on)|manchester|edinburgh|glasgow|bristol|cardiff|leeds|belfast|cambridge, uk",
    "Ireland": "dublin|cork", "Germany": "berlin|munich|hamburg|frankfurt", "France": "paris",
    "Netherlands": "amsterdam|rotterdam", "Spain": "madrid|barcelona", "Portugal": "lisbon|porto",
    "Poland": "warsaw|krak[oó]w|wroc[lł]aw", "India": "bangalore|bengaluru|mumbai|pune|hyderabad|gurugram|gurgaon|delhi|chennai|noida",
    "Singapore": "singapore", "Australia": "sydney|melbourne|brisbane|perth|adelaide|parramatta", "Japan": "tokyo|osaka|東京|大阪",
    "Germany": "berlin|munich|m[uü]nchen|hamburg|frankfurt|k[oö]ln|cologne|d[uü]sseldorf|stuttgart|leipzig|dresden|hannover|n[uü]rnberg|nuremberg|karlsruhe|bremen|essen|dortmund|bonn|mannheim",
    "Austria": "vienna|wien|graz|linz|salzburg|innsbruck", "Switzerland": "zurich|z[uü]rich|geneva|gen[eè]ve|basel|bern|lausanne|zug",
    "Spain": "madrid|barcelona|valencia|sevilla|seville|m[aá]laga|bilbao", "Netherlands": "amsterdam|rotterdam|utrecht|eindhoven|the hague|den haag",
    "Sweden": "stockholm|gothenburg|g[oö]teborg|malm[oö]|uppsala", "Denmark": "copenhagen|k[oø]benhavn|aarhus", "Norway": "oslo|bergen|trondheim",
    "Finland": "helsinki|espoo|tampere", "Estonia": "tallinn|tartu", "Lithuania": "vilnius|kaunas", "Latvia": "riga",
    "Poland": "warsaw|warszawa|krak[oó]w|wroc[lł]aw|gda[nń]sk|pozna[nń]", "Portugal": "lisbon|lisboa|porto|braga",
    "France": "paris|lyon|marseille|toulouse|bordeaux|lille|nantes", "Ireland": "dublin|cork|galway|limerick",
    "Indonesia": "jakarta|bali", "Malaysia": "kuala lumpur|putrajaya|penang", "Belgium": "brussels|antwerp|ghent",
   
    "Czechia": "prague|brno", "Romania": "bucharest|cluj", "Greece": "athens", "Turkey": "istanbul",
    "Italy": "milan|rome", "South Korea": "seoul", "Taiwan": "taipei",
    "South Africa": "cape town|johannesburg", "Nigeria": "lagos", "Kenya": "nairobi", "Colombia": "bogot[aá]|medell[ií]n",
    "Chile": "santiago", "Argentina": "buenos aires", "Hungary": "budapest", "Bulgaria": "sofia|plovdiv", "Ukraine": "kyiv|lviv", "Peru": "lima", "Hong Kong": "hong kong", "China": "shanghai|beijing|shenzhen",
    "Israel": "tel aviv", "Philippines": "manila|makati|taguig|quezon", "Brazil": "s[aã]o paulo|rio de janeiro|curitiba|belo horizonte|florian[oó]polis|recife",
    "Mexico": "mexico city|guadalajara|monterrey", "United Arab Emirates": "dubai|abu dhabi",
}
_MORE_CITIES = {
    "New Zealand": "(?<!bishop )auckland|wellington(?! place)|christchurch|dunedin|tauranga|queenstown",
    "Australia": "hobart|canberra|darwin|gold coast|geelong|townsville|cairns|rockhampton|wagga wagga",
    "United Kingdom": "oxford|birmingham|motherwell|coventry|leicester|swansea|dundee|liverpool|sheffield|nottingham|southampton|brighton|warrington|milton keynes|aberdeen|newcastle upon tyne",
    "United States": "charlotte|cleveland|palo alto|sunnyvale|mountain view|santa clara|santa monica|menlo park|milwaukee|st\\. louis|la jolla|san diego|orlando|tampa|detroit|cincinnati|indianapolis|las vegas|sacramento|baltimore",
    "France": "orl[eé]ans|strasbourg|rennes|montpellier|grenoble", "Spain": "gran canaria|mallorca|zaragoza|granada|ibiza|figueres|ribadeo",
    "Germany": "kassel|bielefeld|münster|augsburg", "Austria": "klagenfurt", "Poland": "katowice|[lł][oó]d[zź]|lublin",
    "Croatia": "zagreb", "Serbia": "belgrade", "Slovakia": "bratislava", "Slovenia": "ljubljana", "Cyprus": "nicosia|limassol|larnaca",
    "Ivory Coast": "abidjan", "Israel": "herzliya|jerusalem|haifa", "Italy": "turin|torino|milano|roma|napoli|bologna", "Morocco": "casablanca|rabat",
    "Egypt": "cairo", "Ghana": "accra", "Pakistan": "karachi|lahore|islamabad", "India": "kolkata|ahmedabad|jaipur|kochi|coimbatore", "Vietnam": "ho chi minh|hanoi",
    "Zimbabwe": "harare", "Myanmar": "yangon", "Romania": "bukarest|bucure[sș]ti", "Chile": "curic[oó]|la serena|concepci[oó]n, chile", "Brazil": "vit[oó]ria", "Thailand": "bangkok", "Saudi Arabia": "riyadh|jeddah", "Qatar": "doha", "Uruguay": "montevideo", "Ecuador": "quito|guayaquil",
    "North Macedonia": "skopje|bitola|ohrid", "Armenia": "yerevan", "Algeria": "algiers", "Brunei": "bandar seri begawan", "Jersey": "saint helier|st helier", "Guernsey": "saint peter port|st peter port",
}
for _c, _p in _MORE_CITIES.items():
    CITIES[_c] = CITIES[_c] + "|" + _p if _c in CITIES else _p
CITY_RX = [(c, re.compile(r"\b(" + p + r")\b", re.I)) for c, p in CITIES.items()]
REGIONS = [
    ("Worldwide", re.compile(r"\b(global|worldwide|anywhere|work from anywhere)\b", re.I)),
    ("North America", re.compile(r"\b(north america|americas|amer)\b", re.I)),
    ("Europe", re.compile(r"\b(europe|european union|emea|eu|dach|nordics|benelux)\b", re.I)),
    ("Asia-Pacific", re.compile(r"\b(apac|apj|asia|asia[- ]pacific|anz)\b", re.I)),
    ("Latin America", re.compile(r"\b(latam|latin america|south america)\b", re.I)),
]
US_STATE = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
CA_PROV = set("ON QC BC AB MB SK NS NB NL PE YT NT NU".split())
CA_PROV_NAMES = re.compile(r"\b(ontario|quebec|qu[eé]bec|british columbia|alberta|manitoba|saskatchewan|nova scotia|new brunswick|newfoundland|prince edward island)\b", re.I)


def country_from_value(v):
    v = (v or "").strip().lower().rstrip(".")
    return CODE.get(v)


US_STATE_NAMES = re.compile(r",\s*(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|west virginia|wisconsin|wyoming)\b", re.I)
# "Texas" or "Remote - New Jersey": a state and nothing else. Not Georgia, which is also a country.
US_STATE_ONLY = re.compile(r"^(?:remote\W*)?(?:north (?:&|and) south carolina|" + re.search(r"\(([^()]*)\)", US_STATE_NAMES.pattern).group(1) + r")(?:\W*remote)?$", re.I)
EU_PREFIX = re.compile(r"^(AT|BE|DE|DK|ES|FI|FR|IT|NL|PL|PT|RO|SE) (?=[A-ZÄÖÜ][^|]*\d)")   # Auto1's "DE Celle 604 | ..."
STREET_RX = re.compile(r"\b[\w']+ (?:avenue|street|road|boulevard)\b", re.I)   # "7701 France Avenue" is not in France


def _countries_in(text, known=()):
    """Countries and regions named in one piece of text. `known`: countries the feed
    states outright, which settle codes that are also US states ("Rostock, DE")."""
    found = []

    def add(c):
        if c and c not in found:
            found.append(c)
    text = re.sub(r"\bnorthern ireland\b", "United Kingdom", text or "", flags=re.I)
    text = re.sub(r"\bnew south wales\b", "Australia", text, flags=re.I)   # not Wales
    text = STREET_RX.sub(" ", text)
    text = re.sub(r"\b(United)-(States|Kingdom)\b", r"\1 \2", text)   # "Remote-United-States"
    text = re.sub(r",\s*CRI\b", ", Costa Rica", text)
    low = text.lower()
    if US_STATE_ONLY.match(text.strip()):
        add("United States")
    m = EU_PREFIX.match(text.strip())
    if m:
        add(country_from_value(m.group(1)))
    for part in re.split(r"[;|/()\n]| or | and |·|–|—| - ", text):
        p = part.strip()
        if not p:
            continue
        add(country_from_value(p))
        segs = [x.strip() for x in p.split(",")]
        tail = segs[-1]
        for seg in segs[:-1]:   # "UK, Warrington"
            if seg in ("UK", "US", "USA", "UAE"):
                add(country_from_value(seg))
        m = re.match(r"remote\W+([A-Z]{2,3}|U\.S\.A?\.?)$", p, re.I)   # "Remote DE", "Remote, U.S."
        if m:
            add(country_from_value(m.group(1)))
        # "San Francisco, CA" is California and "Ottawa, ON" is Ontario: a two-letter
        # tail after a comma is read as a state/province before a country code.
        city_country = next((c for c, rx in CITY_RX if rx.search(p)), None)
        tail_country = country_from_value(tail)
        if tail_country and tail_country in known:
            add(tail_country)
        elif len(segs) > 2 and tail.upper() == "CA" and segs[-2].upper() in CA_PROV:
            add("Canada")       # "Red Deer, AB, CA"
        elif "," in p and tail.upper() in US_STATE and city_country in (None, "United States"):
            add("United States")
        elif city_country and city_country != "United States" and tail.upper() in US_STATE:
            add(city_country)   # "Bengaluru, KA, IN" is India, not Indiana
        elif city_country and tail_country == city_country:
            add(city_country)   # "Amsterdam, NL" is not Newfoundland
        elif "," in p and tail.upper() in CA_PROV:
            add("Canada")
        else:
            add(tail_country)
    for name, alts in COUNTRY_NAMES.items():
        for a in alts:
            if len(a) > 3 and re.search(r"\b" + re.escape(a) + r"\b", low):
                add(name)
    if CA_PROV_NAMES.search(low):
        add("Canada")
    us_state = US_STATE_NAMES.search(low)
    if us_state:
        add("United States")
    if re.search(r"東京|大阪", text):   # no word breaks in Japanese
        add("Japan")
    if re.search(r"\bU\.?K\b", text):   # "Remote within the UK"
        add("United Kingdom")
    if re.search(r"\bUSA?\b", text):     # "US-Remote"
        add("United States")
    for c, rx in CITY_RX:
        # "Dublin, Ohio" and "Athens, Georgia" are not in Europe
        if any(not (US_STATE_NAMES.match(low[m.end():]) or low[m.end():].startswith(", georgia")) or c == "United States"
               for m in rx.finditer(low)):
            add(c)
    for c, rx in REGIONS:
        if rx.search(low):
            if c == "North America":
                add("Canada")
                add("United States")
            else:
                add(c)
    return found


def countries_of(location, structured=(), title=""):
    """Every country (or region) a posting can be done in, most specific first.
    The feed's own country field wins, then the location text; the title is only
    read when neither says anything ("Account Executive, France" / "Remote")."""
    known = []
    for v in structured:
        c = FIELD_CODE.get(str(v or "").strip().lower()) or country_from_value(v)
        if c and c not in known:
            known.append(c)
    if len(known) == 1 and not re.search(r"[;/|&]| and | or ", location or ""):
        # one place, country stated: nothing left to guess but "Europe" or "Americas"
        regions = {n for n, _ in REGIONS} | ({"Canada", "United States"} if REGIONS[1][1].search(location or "") else set())
        return known + [c for c in _countries_in(location, known) if c in regions and c not in known]
    found = known + [c for c in _countries_in(location, known) if c not in known]
    return found or _countries_in(title) or ["Not stated"]


# A posting that names no place ("Remote") often says where the person must be, or offers a benefit only one country has.
DESC_PLACE = [
    ("United States", re.compile(r"\b401 ?\(?k\)?|\bE-Verify\b|\b(?:based|located|reside|live|work) (?:and work )?(?:in|within|from|anywhere in) the (?:continental )?(?:U\.?S\.?A?\b|United States)|\bauthori[sz]ed to work in the (?:U\.?S|United States)")),
    ("United Kingdom", re.compile(r"\b(?:based|located|reside|live) (?:in|within) the (?:UK|United Kingdom)\b|\bright to work in the (?:UK|United Kingdom)\b")),
    ("Australia", re.compile(r"\bsuperannuation\b|\b(?:based|located) in Australia\b")),
    ("New Zealand", re.compile(r"\bKiwiSaver\b|\b(?:based|located) in New Zealand\b")),
    ("Canada", re.compile(r"\bRRSP\b|\b(?:based|located) in Canada\b")),
    ("India", re.compile(r"\b(?:based|located) in India\b|₹\s?\d")),
]


def country_from_text(desc):
    """The one country a posting's own text points to, or None."""
    hits = [c for c, rx in DESC_PLACE if rx.search(desc or "")]
    return hits[0] if len(hits) == 1 else None


def home_countries(jobs, least=8, share=.95):
    """{company: country} for employers whose jobs are all but entirely in one country, for a job that names no place at all."""
    seen = {}
    for j in jobs:
        for c in j["countries"]:
            if c != "Not stated":
                seen.setdefault(j["company"], {}).setdefault(c, 0)
                seen[j["company"]][c] += 1
    best = {k: max(v.items(), key=lambda x: x[1]) for k, v in seen.items()}
    return {k: c for k, (c, n) in best.items() if n >= least and n >= share * sum(seen[k].values())}

# ------------------------------------------------------- work mode / type ----


HYBRID_RX = re.compile(r"\bhybrid\b|\b\d\s*(?:-|to)?\s*\d?\s*days? (?:a|per|each) week (?:in|at) (?:the|our) (?:office|studio|hq)|in[- ]office \d", re.I)
REMOTE_TEXT_RX = re.compile(r"\b(fully remote|100% remote|remote[- ]first|this (?:role|position) is remote|work from home|wfh)\b", re.I)
TEMP_TITLE_RX = re.compile(r"\b(contract(?:or)?|temporary|temp|fixed[- ]term|intern(?:ship)?|co-?op|seasonal|maternity|parental leave|\d+[- ]months?)\b", re.I)
TEMP_DESC_RX = re.compile(r"\b(fixed[- ]term|this is a (?:\d+[- ]month )?(?:contract|temporary)|(?:contract|temporary) (?:role|position) (?:of|for|lasting)|\d+[- ]month contract|maternity (?:leave )?(?:cover|coverage|replacement))\b", re.I)


def mode_of(structured, location, title, desc):
    s = (structured or "").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if s == "remote":
        return "remote"
    if s == "hybrid":
        return "hybrid"
    if s in ("onsite", "inoffice", "office", "inperson"):
        return "onsite"
    loc = f"{location} {title}".lower()
    if "hybrid" in loc:
        return "hybrid"
    if "remote" in loc or "work from home" in loc:
        return "remote"
    if HYBRID_RX.search(desc or ""):
        return "hybrid"
    if REMOTE_TEXT_RX.search(desc or ""):
        return "remote"
    return "onsite"


# Titles that mean temporary even when the feed says "Full time" (hours, not contract length)
SURE_TEMP_RX = re.compile(r"\b(freelance\w*|sessional|casual|intern(?:s|ship)?|co-?op|fixed[- ]term|ftc|temporary|seasonal|maternity|parental leave|working student|werkstudent\w*|studentische\w*|studentermedarbejder|student position|summer 20\d\d(?! grad)|praktikum|praktikant\w*|praktikplads\w*|\w*vikar(?:er)?|est[aá]gio|estagi[aá]ri[oa]|becari[oa]|pr[aá]cticas|stagiaire|stagiair|alternance|alternant\w*|tirocinio|reemplazo|(?<!\()cdd|dur[ée]e d[ée]termin[ée]e|befristet|1099|contractor|tempor[aá]ri[oa]|apprentice(?:ship)?|summer analyst|\d+[- ]months?)\b|\(contract\)|, contract\)|year contract|^stage\b|[-–] ?stage\b(?! [a-z])", re.I)


def type_of(structured, title, desc):
    if SURE_TEMP_RX.search(title or ""):
        return "temporary"
    s = (structured or "").strip().lower()
    if s:
        if re.search(r"contract|temp|intern|seasonal|fixed|freelance|co-?op|volunteer", s):
            return "temporary"
        if re.search(r"full|part|permanent|regular", s):
            return "permanent"
    if TEMP_TITLE_RX.search(title or "") or TEMP_DESC_RX.search(desc or ""):
        return "temporary"
    return "permanent"

# ------------------------------------------------------------- fetchers ----
# Each returns (status, [raw records], error). A raw record carries the fields
# watchlist.py drops: structured country, workplace and job type.


def _rec(company, title, location, url, posted, desc, src, jid, ctry=(), mode="", typ=""):
    return {"company": company, "title": title or "", "location": location or "",
            "url": url or "", "posted": posted, "desc": desc or "", "source": src,
            "job_id": str(jid), "ctry": [c for c in ctry if c], "mode": mode or "", "type": typ or ""}


def f_greenhouse(e):
    st, d = W._get(f"https://boards-api.greenhouse.io/v1/boards/{e['slug']}/jobs?content=true")
    out = []
    for j in d.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        offices = [o.get("name", "") for o in (j.get("offices") or [])]
        typ = ""
        for m in j.get("metadata") or []:
            if re.search(r"employment|job type|worker type", m.get("name") or "", re.I):
                typ = str(m.get("value") or "")
        out.append(_rec(e["company"], j.get("title"), loc, j.get("absolute_url"),
                        W._iso_date(j.get("first_published") or j.get("updated_at")),
                        # this feed's HTML arrives escaped, so it is unescaped before the tags are taken out
                        W._strip_html(html.unescape(j.get("content") or "")), "greenhouse:" + e["slug"], j.get("id"),
                        ctry=[] if _countries_in(loc) else offices, typ=typ))
    return st, out, None


def f_lever(e):
    st, d = W._get(f"https://api.lever.co/v0/postings/{e['slug']}?mode=json")
    out = []
    for j in d:
        c = j.get("categories") or {}
        locs = c.get("allLocations") or [c.get("location", "")]
        wt = j.get("workplaceType")
        out.append(_rec(e["company"], j.get("text"), " / ".join(x for x in locs if x), j.get("hostedUrl"),
                        W._iso_from_ms(j.get("createdAt")),
                        # the requirements ("5+ years...") are in "lists", apart from the description
                        W._strip_html(" ".join([j.get("descriptionPlain") or j.get("description") or ""]
                                               + [f"{x.get('text', '')} {x.get('content', '')}" for x in j.get("lists") or []]
                                               + [j.get("additionalPlain") or ""])),
                        "lever:" + e["slug"], j.get("id"), ctry=[j.get("country")],
                        mode=wt if wt != "unspecified" else "", typ=c.get("commitment", "")))
    return st, out, None


def f_ashby(e):
    st, d = W._get(f"https://api.ashbyhq.com/posting-api/job-board/{e['slug']}")
    out = []
    for j in d.get("jobs", []):
        sec = j.get("secondaryLocations") or []
        locs = [j.get("location", "")] + [s.get("location", "") for s in sec]
        ctry = [((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")]
        ctry += [((s.get("address") or {}).get("postalAddress") or {}).get("addressCountry") for s in sec]
        # workplaceType is authoritative; isRemote is set on hybrid reqs
        mode = j.get("workplaceType") or ("Remote" if j.get("isRemote") else "")
        out.append(_rec(e["company"], j.get("title"), " / ".join(x for x in locs if x),
                        j.get("jobUrl") or j.get("applyUrl"),
                        W._iso_date(j.get("publishedAt") or j.get("publishedDate")),
                        W._strip_html(j.get("descriptionPlain") or j.get("descriptionHtml", "")),
                        "ashby:" + e["slug"], j.get("id"), ctry=ctry, mode=mode, typ=j.get("employmentType", "")))
    return st, out, None


SR_PACE = 0.2          # seconds between SmartRecruiters requests, all workers together (its limit is 10 a second)
SR_MAX_PAGES = 30      # 3,000 postings per employer
_SR_LOCK, _SR_NEXT = threading.Lock(), [0.0]


def _sr_get(path):
    with _SR_LOCK:
        time.sleep(max(0, _SR_NEXT[0] - time.time()))
        _SR_NEXT[0] = time.time() + SR_PACE
    return W._get("https://api.smartrecruiters.com/v1/companies/" + path)


def f_smartrecruiters(e, wanted=lambda r: True, read_before=None):
    """Every page of an employer's postings, then the job text of each posting that passes
    `wanted` (fresh, entry-level title, known country). `read_before` maps posting id -> the job
    built from its text in an earlier crawl, or None if the text ruled it out: not read again."""
    postings, offset, st = {}, 0, None
    for _ in range(SR_MAX_PAGES):
        st, d = _sr_get(f"{e['slug']}/postings?limit=100&offset={offset}")
        page = d.get("content", [])
        for j in page:
            postings[str(j.get("id"))] = j   # a posting added mid-read shifts the pages; the id keeps it single
        offset += len(page)
        if not page or offset >= int(d.get("totalFound") or 0):
            break
    out, blocked = [], False
    for jid, j in postings.items():
        loc = j.get("location") or {}
        locstr = ", ".join(x for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if x)
        mode = "remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else ""
        r = _rec(e["company"], j.get("name"), locstr, f"https://jobs.smartrecruiters.com/{e['slug']}/{jid}",
                 W._iso_date(j.get("releasedDate")), "", "smartrecruiters:" + e["slug"], jid,
                 ctry=[loc.get("country")], mode=mode, typ=(j.get("typeOfEmployment") or {}).get("id", ""))
        out.append(r)
        if (j.get("experienceLevel") or {}).get("id") in ("director", "executive") or not wanted(r):
            r["drop"] = True
            continue
        if read_before and r["source"] + ":" + jid in read_before:
            r["built"] = read_before[r["source"] + ":" + jid]
            continue
        if blocked:
            continue   # kept on its title alone, and read next time
        try:
            secs = ((_sr_get(f"{e['slug']}/postings/{jid}")[1].get("jobAd") or {}).get("sections") or {})
        except urllib.error.HTTPError as ex:
            blocked = ex.code == 429
            r["drop"] = ex.code in (404, 410)   # closed since the list was read
            continue
        except Exception:
            continue
        # companyDescription is left out: "25 years of experience" there is the employer's, not the candidate's
        r["desc"] = W._strip_html(" ".join((secs.get(k) or {}).get("text") or "" for k in
                                           ("jobDescription", "qualifications", "additionalInformation")))
        r["text_read"] = True
    return st, out, None


def f_workable(e):
    st, d = W._get(f"https://apply.workable.com/api/v1/widget/accounts/{e['slug']}?details=true")
    out = []
    for j in d.get("jobs", []):
        locs = j.get("locations") or [{"city": j.get("city"), "region": j.get("state"), "country": j.get("country")}]
        locstr = " / ".join(", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x) for l in locs)
        wp = (j.get("workplace") or "").lower()
        mode = ("remote" if j.get("telecommuting") or wp == "remote" else "hybrid" if wp == "hybrid"
                else "onsite" if wp in ("on_site", "onsite") else "")
        out.append(_rec(e["company"], j.get("title"), locstr, j.get("url") or j.get("shortlink"),
                        W._iso_date(j.get("published_on") or j.get("created_at")),
                        W._strip_html(j.get("description", "")), "workable:" + e["slug"], j.get("shortcode"),
                        ctry=[l.get("country") for l in locs], mode=mode, typ=j.get("employment_type", "")))
    return st, out, None


def f_recruitee(e):
    st, d = W._get(f"https://{e['slug']}.recruitee.com/api/offers/")
    out = []
    for j in d.get("offers", []):
        mode = "remote" if j.get("remote") else "hybrid" if j.get("hybrid") else "onsite" if j.get("on_site") else ""
        out.append(_rec(e["company"], j.get("title"), j.get("location") or j.get("city", ""),
                        j.get("careers_url") or j.get("careers_apply_url"), W._iso_date(j.get("published_at")),
                        W._strip_html((j.get("description") or "") + " " + (j.get("requirements") or "")),
                        "recruitee:" + e["slug"], j.get("id"),
                        ctry=[j.get("country"), j.get("country_code")], mode=mode,
                        typ=j.get("employment_type_code", "")))
    return st, out, None


def _wd_ctx():
    # Workday's bot protection answers TLS 1.3 clients (Python 3.14, curl) with
    # HTTP 429 but serves TLS 1.2 normally; same pattern as Job Bank.
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


WD_CTX = _wd_ctx()
WD_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
              "Content-Type": "application/json", "Accept": "application/json"}
WD_KEYWORDS = ["analyst", "associate", "representative", "coordinator", "specialist",
               "advisor", "customer", "graduate", "junior", "intern"]


def _wd(url, payload=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode() if payload is not None else None,
                                 method="POST" if payload is not None else "GET", headers=WD_HEADERS)
    with urllib.request.urlopen(req, timeout=25, context=WD_CTX) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def f_workday(e, days=30, max_details=40):
    """Keyword searches for entry-level titles, then a detail read of each fresh,
    non-senior posting (real start date, remote type, time type, country, body)."""
    tenant, dc, site = [p for p in e["slug"].split("/") if p]
    base = f"https://{tenant}.{dc}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"
    cards = {}
    for kw in WD_KEYWORDS:
        d = _wd(base + "/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": kw})
        for j in d.get("jobPostings", []):
            ext = j.get("externalPath")
            if not ext or ext in cards or T._senior_simple(j.get("title", "")):
                continue
            posted = W._workday_posted(j.get("postedOn", ""))
            if posted and (datetime.now(timezone.utc).date() - datetime.fromisoformat(posted).date()).days > days:
                continue
            cards[ext] = j
        time.sleep(0.4)
    out = []
    for ext, j in list(cards.items())[:max_details]:
        try:
            info = _wd(base + ext).get("jobPostingInfo", {})
        except Exception:
            continue
        time.sleep(0.3)
        if info.get("canApply") is False:
            continue
        locs = [info.get("location") or j.get("locationsText", "")] + list(info.get("additionalLocations") or [])
        ctry = [(info.get("country") or {}).get("descriptor")]
        out.append(_rec(e["company"], info.get("title") or j.get("title"), " / ".join(x for x in locs if x),
                        info.get("externalUrl") or f"https://{tenant}.{dc}.myworkdayjobs.com/en-US/{site}{ext}",
                        info.get("startDate") or W._workday_posted(j.get("postedOn", "")),
                        W._strip_html(info.get("jobDescription", "")), f"workday:{tenant}", info.get("jobReqId") or ext,
                        ctry=ctry, mode=info.get("remoteType") or j.get("remoteType") or "",
                        typ=info.get("timeType", "")))
    return 200, out, None


# ---- hiring platforms common outside North America -------------------------

def _get_text(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (EntryLevelJobFinder)"})
    with urllib.request.urlopen(req, timeout=timeout, context=W._CTX) as r:
        return r.status, r.read().decode("utf-8", "replace")


# Personio "yearsOfExperience" bands -> lower bound in years
PERSONIO_YEARS = {"lt-1": 0, "1-2": 1, "2-5": 2, "5-7": 5, "7+": 7, "gt-7": 7}
GERMAN_RX = re.compile(r"\(m/w/d\)|\(w/m/d\)|\b(und|wir|deine?|für|mit|erfahrung|kenntnisse|aufgaben)\b", re.I)


def f_personio(e):
    """Personio XML feed (very common with German, Austrian and Spanish employers)."""
    import xml.etree.ElementTree as ET
    st, text = None, None
    for dom in ("jobs.personio.de", "jobs.personio.com"):
        try:
            st, text = _get_text(f"https://{e['slug']}.{dom}/xml")
            base = f"https://{e['slug']}.{dom}"
            break
        except Exception:
            continue
    if not text:
        return 404, [], "no Personio feed"
    out = []
    for p in ET.fromstring(text).findall("position"):
        g = lambda k: (p.findtext(k) or "").strip()
        if g("seniority") in ("executive",) or PERSONIO_YEARS.get(g("yearsOfExperience"), 0) > 3:
            continue
        offices = [g("office")] + [o.text or "" for o in p.findall("additionalOffices/office")]
        desc = W._strip_html(g("jobDescriptionCombined") or " ".join(d.findtext("value") or "" for d in p.findall("jobDescriptions/jobDescription")))
        yrs = PERSONIO_YEARS.get(g("yearsOfExperience"))
        if yrs is not None:
            desc = f"{yrs}+ years of experience. " + desc   # lets the shared years gate read the band
        rec = _rec(e["company"], g("name"), " / ".join(x for x in offices if x), f"{base}/job/{g('id')}",
                   W._iso_date(g("createdAt")), desc, "personio:" + e["slug"], g("id"),
                   ctry=[e.get("country", "")], typ=g("employmentType") + " " + g("seniority"))
        rec["german"] = bool(GERMAN_RX.search(g("name") + " " + desc[:600]))
        out.append(rec)
    return st, out, None


def f_teamtailor(e):
    """Teamtailor RSS feed (common in the Nordics and the UK)."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    st, text = _get_text(f"https://{e['slug']}.teamtailor.com/jobs.rss")
    ns = {"tt": "https://teamtailor.com/locations"}
    out = []
    for it in ET.fromstring(text).iter("item"):
        g = lambda k: (it.findtext(k) or "").strip()
        locs = it.findall("tt:locations/tt:location", ns)
        cities = [(l.findtext("tt:city", "", ns) or l.findtext("tt:name", "", ns)) for l in locs]
        countries = [l.findtext("tt:country", "", ns) for l in locs]
        try:
            posted = parsedate_to_datetime(g("pubDate")).date().isoformat()
        except Exception:
            posted = None
        rs = g("remoteStatus").lower()
        mode = "remote" if rs in ("fully", "remote", "temporary") else "hybrid" if rs == "hybrid" else "onsite" if rs in ("none", "onsite") else ""
        out.append(_rec(e["company"], g("title"), " / ".join(", ".join(x for x in (c, k) if x) for c, k in zip(cities, countries)),
                        g("link"), posted, W._strip_html(g("description")), "teamtailor:" + e["slug"], g("guid"),
                        ctry=countries, mode=mode))
    return st, out, None


def f_breezy(e):
    """Breezy HR public JSON feed."""
    st, d = W._get(f"https://{e['slug']}.breezy.hr/json")
    out = []
    for j in d if isinstance(d, list) else []:
        loc = j.get("location") or {}
        country = (loc.get("country") or {}).get("name", "")
        city = loc.get("city") or loc.get("name") or ""
        out.append(_rec(e["company"], j.get("name"), ", ".join(x for x in (city, country) if x), j.get("url"),
                        W._iso_date(j.get("published_date")), "", "breezy:" + e["slug"], j.get("id"),
                        ctry=[country], mode="remote" if loc.get("is_remote") else "",
                        typ=(j.get("type") or {}).get("name", "")))
    return st, out, None


# Workable blocks for about 30 minutes after about 25 requests, so each crawl reads the WORKABLE_BATCH
# employers that have waited longest. The others keep their last good rows for up to WORKABLE_KEEP_DAYS.
WORKABLE_PAUSE = 6
WORKABLE_BATCH = 20
WORKABLE_KEEP_DAYS = 3
KEEP_HOURS = 48   # an employer whose feed does not answer keeps its last good rows this long; one whose feed is gone (404) does not

FETCH = {"greenhouse": f_greenhouse, "lever": f_lever, "ashby": f_ashby, "smartrecruiters": f_smartrecruiters,
         "workable": f_workable, "recruitee": f_recruitee, "workday": f_workday,
         "personio": f_personio, "teamtailor": f_teamtailor, "breezy": f_breezy}

# ---------------------------------------------------------------- gates ----


_NUM = r"(\d{1,3}(?:[,.]\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d+)?\s?[kK]|\d{2,3}(?:\.\d{2})?)"
_CUR = r"(CAD|USD|GBP|EUR|INR|C\$|CA\$|US\$|\$|£|€|₹)"
SALARY_RX = re.compile(_CUR + r"\s?" + _NUM + r"\s*(?:-|–|—|to)\s*" + _CUR + r"?\s?" + _NUM
                       + r"(\s*(?:/|per|an|a)\s*(?:hour|hr|year|yr|annum|month|mo))?", re.I)


def _amount(v):
    v = v.replace(" ", "").lower()
    if v.endswith("k"):
        return float(v[:-1]) * 1000
    if re.search(r"[,.]\d{3}", v):
        return float(re.sub(r"[,.](?=\d{3})", "", v).split(",")[0])
    return float(v)


def salary_of(text):
    """First plausible pay range in a posting, e.g. 'CAD 65k–80k/yr' or '$22–26/hr'."""
    for m in SALARY_RX.finditer(text or ""):
        try:
            lo, hi = _amount(m.group(2)), _amount(m.group(4))
        except ValueError:
            continue
        if not lo or hi < lo or hi > lo * 3:
            continue
        per = (m.group(5) or "").lower()
        hourly = "h" in per or hi < 200
        if hourly and not (8 <= lo <= 150):
            continue
        if not hourly and not (15000 <= lo <= 400000):
            continue
        cur = m.group(1).upper().replace("C$", "CAD").replace("CA$", "CAD").replace("US$", "USD")
        cur = {"$": "$", "£": "£", "€": "€", "₹": "₹"}.get(cur, cur + " ")
        fmt = (lambda v: f"{v:g}") if hourly else (lambda v: f"{v/1000:.0f}k")
        return f"{cur}{fmt(lo)}–{fmt(hi)}{'/hr' if hourly else '/yr'}"
    return ""


JUNK_TITLE = re.compile(r"\b(initiativ\s*bewerb\w*|initiativbewerbung|open application|general application|unsolicited|spontaneous application|talent (pool|pipeline|community|network)|youth panel|discover capula|(?:job|default) template|test (?:job|posting|template)|do not apply|dummy|future opportunit\w+|expressions? of interest|register your (?:cv|interest)|evergreen|banco de talentos|base de talentos|bolsa de (?:trabajo|empleo)|vivier de|candidature spontan\w+|employee #\d+|open position|position title|don[’']?t see what you(?:[’']re| are) looking for|come work with us|\w* ?waitlist|temuduga terbuka|walk[- ]in interview)\b|^copy of\b", re.I)


# Senior titles triage.py's English rule misses: other languages, levels, bank grades
SENIOR_EXTRA = re.compile(r"\b(s[eê]nior|s[eé]nior|pleno|plena|avp|iii|iv|team ?leader|teamleit\w+|leiter(?:in)?|gerente|jef[ea] de"
                          r"|mid[- ]level|mid[- ]senior|experienced|supervisora?|superviseu\w+|l[ií]der|encargad[oa]|coordenador\w*"
                          r"|directeur\w*|directrice|direttore|direktor|financial controller)\b|\bhead\b|\bleader\b|\b(?:engineer|developer|sde)[ -]?[3-9]\b|\|\s*mid\s*\|", re.I)
JUNIOR_RX = re.compile(r"\b(j[uú]nior|jr|trainee|graduate|intern|apprentice|academy|early careers?)\b", re.I)
# Jobs that need a licence or years behind them whatever the advert says
HARD_SENIOR = re.compile(r"\b(rvp|princ|managing consultant|gesch[aä]ftsf[uü]hrer\w*|(?:standort|team|filial|abteilungs)leitung|\w{3,}leiter(?:in|:in|\*in)?|regional head"
                         r"|money laundering reporting officer|mlro|data protection officer|information security officer"
                         r"|physician|psychiatrist|\w*psychologist|(?:mental health|licensed|marriage|family)\b.{0,30}\btherapist|lcsw|lmft|nurse practitioner"
                         r"|dentist|pharmacist|veterinarian|surgeon|optometrist|\w*clinician)\b|\b(?:analyst|security)\W+3$", re.I)
# Usually asks for more than three years: kept only when the posting itself says it takes less
SOFT_SENIOR = re.compile(r"\b(midweight|middleweight|intermediate|(?:strategic|enterprise|named|major|key) (?:key )?account executive|founding account executive|mid[- ]?market account executive|account executive\b.{0,20}\bmid[- ]?market|(?:talent|people|people operations|total rewards|insight) partner|counsel|lecturer|"
                         r"(?:control|hr|people|finance|commercial|talent|talent acquisition|enablement|data protection|technology) business partner|subject matter expert|l3)\b", re.I)


# "N years" that is not experience asked for: the candidate's age, or the employer's own history.
# The scanner in watchlist.py reads every "N years" as experience, which hid shop jobs that only said
# "you must be 18 years of age", and anything from an employer "voted best for 10+ years running".
NOT_EXPERIENCE = re.compile(
    r"\b(?:1[4-9]|2\d|[3-9]\d|\d{3})\s*\+?\s*years?(?:'|’)?\s*(?:of age|old|and (?:over|above|older)|or (?:over|above|older))"
    r"|\b1[678]\s*\+?\s*years?\b"                                            # 16, 17, 18: an age
    r"|\b(?:[2-9]\d|\d{3})\s*\+?\s*years?\b"                                # 20 and up: a firm's history
    r"|\b\d+\s*\+?\s*(?:consecutive )?years?\s*(?:running(?=\s*(?:[,.;)!]|$))|in a row|ago|in business|from now)\b"
    r"|\b\d+\s*\+?\s*consecutive years?\b"
    r"|\b\d+\s*\+?\s*years?(?:'|’)?\s*(?:old|of age|(?:of )?(?:service|tenure))\b"           # perks: "after 5 years service"
    r"|\b\d+\s*\+?\s*years? (?:from (?:our|the) last|of (?:existence|employment))\b|\bwith (?:us|[A-Z]\w+) for \d+\s*\+?\s*years?\b"   # how long data is kept, perks
    r"|\b(?:after|every|under)\s+\d+\s*\+?\s*years?\b(?!.{0,25}experience)"
    r"|\b(?:last|past|next|first|coming|previous)\s+\d+\s*\+?\s*years?\b"
    r"|\bfor (?:over|more than|almost|nearly) \d+\s*\+?\s*years?\b(?!.{0,30}experience)", re.I)


# triage.py reads "5 years". These turn the other ways of saying it into that, so a job asking for "five (5) years",
# "5+ yrs" or "5 Jahre Berufserfahrung" is not taken for one that states nothing.
_NUMS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split(), 1)}
_NUMS.update({"zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5,
              "dos": 2, "tres": 3, "três": 3, "cuatro": 4, "quatro": 4, "cinco": 5, "due": 2, "tre": 3, "twee": 2, "drie": 3, "vijf": 5})
_W = "|".join(_NUMS)
_YRS = r"(?:years?|yrs?|jahren?|ans|ann[ée]es|años?|anos?|anni|jaar|lata|lat)"
_EXPW = r"(?:experience|exp\b|\w*erfahrung|exp[ée]rience|experi[eê]ncia|esperienza|ervaring|do[śs]wiadczenia)"
_YEAR_RULES = [
    (re.compile(rf"\b(?:{_W})\s*\(\s*(\d{{1,2}})\s*\+?\s*\)", re.I), r"\1"),                     # five (5) years
    (re.compile(rf"\b(\d{{1,2}}\+?)\s*\(\s*(?:{_W})\s*\)", re.I), r"\1"),                        # 5 (five) years
    (re.compile(rf"\b({_W})(?=\s*(?:\+|plus|or more)?\s*(?:(?:to|-|–|bis|à|a)\s*\w+\s+)?{_YRS}\b[^.;\n]{{0,60}}?{_EXPW})", re.I),
     lambda m: str(_NUMS[m.group(1).lower()])),                                                  # eight years of experience
    (re.compile(r"(\d\s*\+?)\s*(?:yrs?|yoe)\b\.?", re.I), r"\1 years"),                             # 5+ yrs
    (re.compile(rf"(\d\s*\+?)\s*{_YRS}(?=\W[^.;\n]{{0,45}}?{_EXPW})", re.I), r"\1 years"),            # 5 Jahre Berufserfahrung
    (re.compile(rf"({_EXPW}[^.;\n\d]{{0,30}}\d{{1,2}}\s*\+?)\s*{_YRS}\b", re.I), r"\1 years"),       # expérience de 5 ans
    (re.compile(r"(\d)\s*(?:bis|à|hasta|tot)\s*(\d)", re.I), r"\1-\2"),                              # 2 bis 3
    # "minimum 16 years of relevant experience" is a requirement; a bare "18 years" or "25 years" is an age or a firm's history
    (re.compile(r"\b(?:minimum(?: of)?|at least|min\.?)\s+(?:1[678]|[2-9]\d)\s*\+?\s*years?(?!\s+(?:of age|old))(?=\s+(?:of\s+)?(?:[\w/-]+\s+){0,4}experience)", re.I), "15 years"),
    (re.compile(r"\b\d\s*[- ]\s*years?\s+(?:college|university|institution|bachelor\S*|undergraduate|degree|diploma|accredited|post-?secondary|program(?:me)?)\b", re.I), " "),  # 4-year degree
]


def years_text(desc):
    for rx, new in _YEAR_RULES:
        desc = rx.sub(new, desc)
    return NOT_EXPERIENCE.sub(" ", desc)


# Which of the "N years" in an advert is the one asked for. The lowest is wrong when it says "5+ years in finance ... 2 years
# with SQL", and the highest is wrong when the 5 is "preferred" or is how long the team has been going.
_ASKS = re.compile(r"experience|erfahrung|exp[ée]rience|experi[eê]nci|esperienza|ervaring|background|track record|worked|working|hands-on|in an? |in (?:the )?\w+ (?:role|industry|sector|field)|post[- ]qualif|pqe|\bas an? ", re.I)
_EXTRA = re.compile(r"prefer|nice[- ]to[- ]have|bonus|ideal|advantage|desirable|of existence|of growth|for lead level|an? (?:big )?plus\b|plus point|would be|welcome", re.I)
_NOT_YOU = re.compile(r"\b(?:I|we|we[’']ve|our|us|founded|company|founders?|team (?:has|have|with|brings?)|combined|collective|clients?|customers?|has (?:been|over|more))\b[^.!?]{0,45}$", re.I)


ALL_LEVELS = re.compile(r"\ball levels\b|\bmultiple levels\b|\bvarious levels\b", re.I)   # one advert for juniors and seniors alike


def asked_years(desc):
    """Years of experience a posting asks for, or None when no figure in it reads as a requirement.
    Takes text already put through years_text(). build() uses it on top of triage.py's lowest figure."""
    found = []   # (start, end, lowest years in the phrase)
    for m in W._EXP.finditer(desc):
        b = T.parse_exp_phrase(m.group(0))
        if not b or b[0] > 20:
            continue
        before, after = desc[max(0, m.start() - 70):m.start()], desc[m.end():m.end() + 80]
        if not (_ASKS.search(after) or re.search(r"experience|erfahrung|minimum|at least|require", before[-45:], re.I)):
            continue
        if _NOT_YOU.search(before) or _EXTRA.search(before[-40:]) or _EXTRA.search(re.split(r"\d|[.;]", after[:70])[0]):
            continue
        found.append((m.start(), m.end(), b[0]))
    need, prev_end, group = 0, None, None
    for a, z, low in found:
        # "2 years with a degree or 5 years without": either will do
        between = desc[prev_end:a] if prev_end is not None else ""
        if prev_end is not None and a - prev_end < 160 and re.search(r"\bor\b|degree|diploma|do not (?:possess|have)|without", between, re.I):
            group = min(group, low)
        else:
            need = max(need, group or 0)
            group = low
        prev_end = z
    return max(need, group or 0) if found else None


def clean_title(r):
    return re.sub(r"\s+", " ", html.unescape(r["title"] or "")).strip()


def title_ok(r):
    title = clean_title(r)
    if T.is_aggregator(r["company"]) or T._senior_simple(title):
        return False
    if (SENIOR_EXTRA.search(title) or HARD_SENIOR.search(title)) and not JUNIOR_RX.search(title):
        return False
    return not JUNK_TITLE.search(title)   # "Open application", "Initiativbewerbung", "Talent pool"...


OPEN_BOARDS = {"himalayas", "jobicy", "remoteok"}   # anyone can post there, so the rules are stricter
SCREENED = {}   # why a posting was left out as fake, pyramid selling or pay-to-work -> how many, this crawl


# The language a posting is written in, told by its commonest small words.
_SMALL = {
    "English": "the and to of for with you our we are is will your this as",
    "German": "und der die das mit für wir sie ist auf eine du dich nicht bei zu dein im den von",
    "French": "et les des une vous pour dans nous avec sur votre est aux du la le au que",
    "Spanish": "y los las una para con del que por nuestro tu el la se como nuestra más",
    "Portuguese": "e os as uma para com do da que não você nossa dos das ao seu são mais",
    "Italian": "e il di che per con una della sono nel gli le dei alla del un la",
    "Dutch": "en de het een van voor je met ons bij jij wij aan ook zijn jouw",
    "Polish": "w z na do oraz się dla jest nie i od jako lub nas że",
    "Swedish": "och att för med som är vi av du till ett på har din",
    "Danish": "og at til for med som vi du det på er af en din",
    "Norwegian": "og å til for med som vi du det på er av en din",
    "Czech": "a se na v pro s je co jsme nebo máš tě do ti že",
    "Hungarian": "és a az hogy egy vagy nem van is meg csapat",
    "Romanian": "și pentru în din este sunt sau vei cu care ce fi",
}
_SMALL = {k: frozenset(v.split()) for k, v in _SMALL.items()}


def language_of(desc):
    """"German", "French"... for a posting not written in English; "" for English, or when it is too short to tell."""
    words = re.findall(r"[^\W\d_]+", (desc or "").lower())[:600]
    if len(words) < 60:
        return ""
    share = {k: sum(w in v for w in words) / len(words) for k, v in _SMALL.items()}
    best = max(share, key=share.get)
    return best if best != "English" and share[best] >= .15 and share[best] >= 2 * share["English"] else ""


def build(r, skills):
    title = clean_title(r)
    desc = r["desc"]
    if not title_ok(r):
        return None
    why = trust.problem(r["company"], title, desc, open_board=r["source"] in OPEN_BOARDS)
    if why:
        SCREENED[why] = SCREENED.get(why, 0) + 1
        return None
    exp = W._scan_experience(years_text(desc)) if desc else None
    if not T.exp_verdict(exp)[0]:
        return None
    kind, low = T.parse_exp_years(exp)
    asked = asked_years(years_text(desc)) if desc else None
    if asked is not None and not ALL_LEVELS.search(title):
        if asked > T.ENTRY_MAX_LOWER:
            return None
        if kind == "stated":
            low = max(low, asked)
    if kind != "stated" and SOFT_SENIOR.search(title) and not JUNIOR_RX.search(title):
        return None
    labels = []
    if T.travel_verdict(desc or None)[0] in ("drop", "flag"):
        labels.append("Travel required")
    bv = T.bilingual_verdict(title, desc or None)[0]
    if bv in ("drop", "flag"):
        labels.append("French required" if bv == "drop" else "French helpful")
    if T.student_only_verdict(title, desc or None)[0] == "drop":
        labels.append("Students only")
    if T.exp_conflict(exp):
        labels.append("Check years required")
    lang = "German" if r.get("german") else language_of(desc)
    if lang and not (lang == "French" and "French required" in labels):
        labels.append(lang + "-language posting")
    text = title + " " + desc
    countries = countries_of(r["location"], r["ctry"], title)
    if countries == ["Not stated"] and country_from_text(desc):
        countries = [country_from_text(desc)]
    return {
        "id": r["source"] + ":" + r["job_id"],
        "company": re.sub(r"\s+", " ", html.unescape(r["company"] or "")).strip(), "title": title,
        "location": r["location"] or "Not stated",
        "url": r["url"], "posted": r["posted"],
        "countries": countries,
        "mode": mode_of(r["mode"], r["location"], title, desc),
        "type": type_of(r["type"], title, desc),
        "minYears": low if kind == "stated" else None,
        "labels": labels,
        "skills": [n for n, rx in skills if rx.search(text)],
        "salary": salary_of(desc),
    }


def load_skills(path=SKILLS_PATH):
    return [(n, re.compile(p, re.I)) for n, p in json.load(open(path))]


def _code_mark():
    """Changes whenever the rules do, so rows kept from an earlier crawl are never older than the rules."""
    h = hashlib.sha1()
    for p in (__file__, T.__file__, W.__file__, trust.__file__, SKILLS_PATH):
        with open(p, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:12]


def looks_broken(new, old):
    """A crawl that found under half of the last one's jobs met a network fault, not a job market."""
    return len(new["jobs"]) < len((old or {}).get("jobs") or []) / 2


def workable_order(emps, seen):
    """Never tried first, then longest since the last try."""
    return sorted(emps, key=lambda e: (seen.get(e["slug"]) or {}).get("tried") or "")


def run(days=30, workers=12, employers_path=os.path.join(HERE, "employers.json"), log=lambda m: None, previous=None):
    """Crawl every employer feed once and return the index dict (what jobs.json holds).
    `previous` is the last index: Workable rows and SmartRecruiters job texts carry over from it."""
    skills = load_skills()
    SCREENED.clear()
    emps = W.load_employers(employers_path).get("employers", [])
    started = datetime.now(timezone.utc)
    today = started.date().toordinal()
    stamp = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    previous = previous or {"jobs": []}
    state = previous.get("state") or {}

    def fresh(posted):
        try:
            return not posted or datetime.fromisoformat(posted[:10]).toordinal() >= today - days
        except ValueError:
            return True

    def keep(r):
        if r.get("drop"):
            return None
        if "built" in r:
            return r["built"]
        return build(r, skills) if fresh(r["posted"]) else None

    # SmartRecruiters: postings whose text an earlier crawl already read, under these same rules
    mark = _code_mark()
    sr_now, sr_before = {}, {}
    if state.get("rules") == mark:
        rows = {j["id"]: j for j in previous["jobs"] if j["id"].startswith("smartrecruiters:")}
        for jid, kept in (state.get("smartrecruiters") or {}).items():
            if not kept:
                sr_before[jid] = None
            elif jid in rows:
                sr_before[jid] = rows[jid]

    def sr_wanted(r):
        return fresh(r["posted"]) and title_ok(r) and countries_of(r["location"], r["ctry"], r["title"]) != ["Not stated"]

    # Workable: the last time each employer was read, taken from the old rows the first time round
    old_wk, wk = {}, {}
    for j in previous["jobs"]:
        if j["id"].startswith("workable:"):
            old_wk.setdefault(j["id"].split(":")[1], []).append(j)
    wk = {k: dict(v) for k, v in (state.get("workable") or {}).items()}
    if "workable" not in state and previous.get("generated"):
        wk = {k: {"read": previous["generated"], "tried": previous["generated"], "n": len(v)} for k, v in old_wk.items()}

    def one(e):
        # -> employer, HTTP status, postings read, jobs kept, error. Postings are filtered here,
        # feed by feed, so 37,000 descriptions are never in memory at once (small hosts have 512 MB).
        fn = FETCH.get(e.get("ats"))
        if not fn:
            return e, None, 0, [], "unsupported ats"
        sr = e["ats"] == "smartrecruiters"
        try:
            st, recs, err = fn(e, sr_wanted, sr_before) if sr else fn(e)
            kept = []
            for r in recs:
                j = keep(r)
                if j:
                    kept.append(j)
                if sr and (r.get("text_read") or "built" in r):
                    sr_now[r["source"] + ":" + r["job_id"]] = int(bool(j))
            return e, st, len(recs), kept, err
        except urllib.error.HTTPError as ex:
            return e, ex.code, 0, [], f"HTTPError: {ex.code}"
        except Exception as ex:  # one dead feed never stops the crawl
            return e, None, 0, [], f"{type(ex).__name__}: {ex}"

    # Three platforms rate-limit bursts (HTTP 429) across all their employers, so each
    # gets its own slow lane; SmartRecruiters paces itself because it reads job texts.
    # Everything else runs wide. The lanes run side by side.
    slow = {"workday": (3, 0), "workable": (1, WORKABLE_PAUSE), "personio": (2, 0.8), "smartrecruiters": (3, 0)}   # workers, pause after each
    lanes = {k: [e for e in emps if e.get("ats") == k] for k in slow}
    all_wk = lanes["workable"]
    lanes["workable"] = workable_order(all_wk, wk)[:WORKABLE_BATCH]
    rest = [e for e in emps if e.get("ats") not in slow]
    log(f"polling {len(rest)} employer feeds, plus " + ", ".join(f"{len(v)} {k}" for k, v in lanes.items())
        + f" at a slower pace ({len(all_wk)} Workable employers take turns)")

    def paced(kind, pause):
        blocked = []

        def fn(e):
            if len(blocked) >= (1 if kind == "workable" else 2):   # blocked: stop knocking until the next refresh
                return e, None, 0, [], "rate-limited"
            r = one(e)
            if "429" in str(r[4] or ""):
                if kind == "workable":   # its block lasts far longer than a crawl should wait
                    blocked.append(e["company"])
                    return e, None, 0, [], "rate-limited"
                time.sleep(90)   # wait out the limit and try once more
                r = one(e)
                if "429" in str(r[4] or ""):
                    blocked.append(e["company"])
            time.sleep(pause)
            return r
        return fn

    pools, pending = [], []
    for k, (n, pause) in slow.items():
        pools.append(ThreadPoolExecutor(n))
        pending.append(pools[-1].map(paced(k, pause), lanes[k]))
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, rest))
        again = [r[0] for r in results if r[4] and r[1] not in (403, 404, 410, 429)]   # a slip of the network: ask once more
        if again:
            time.sleep(5)
            second = {id(r[0]): r for r in pool.map(one, again)}
            results = [second.get(id(r[0]), r) for r in results]
    for k, lane, pool in zip(slow, pending, pools):
        got = list(lane)
        pool.shutdown()
        if k != "workable":
            results += got
            continue
        byslug = {r[0]["slug"]: r for r in got}
        for e in all_wk:   # every Workable employer, whether or not its turn came
            r, mem = byslug.get(e["slug"]), wk.get(e["slug"]) or {}
            if r and r[4] != "rate-limited":
                mem["tried"] = stamp()
                if not r[4]:
                    mem.update(read=mem["tried"], n=r[2])
                elif r[1] in (404, 410):   # account closed: its old jobs go now, not in three days
                    mem.pop("read", None)
                wk[e["slug"]] = mem
            if r and not r[4]:
                results.append(r)
                continue
            read = mem.get("read")
            if read and (started - datetime.fromisoformat(read)).total_seconds() <= WORKABLE_KEEP_DAYS * 86400:
                rows = [dict(j, seen=read) for j in old_wk.get(e["slug"], []) if fresh(j["posted"]) and title_ok(j)
                        and not trust.problem(j["company"], j["title"])]
                results.append((e, 200, mem.get("n", 0), rows, None))
            else:
                results.append(r or (e, None, 0, [], "not read yet"))
        live = {e["slug"] for e in all_wk}
        wk = {k2: v for k2, v in wk.items() if k2 in live}
        log(f"Workable: read {sum(not r[4] for r in got)} of {len(all_wk)} employers this time"
            + (", then it blocked us" if any(r[4] == "rate-limited" for r in got) else ""))

    was = {}
    for j in previous["jobs"]:
        was.setdefault(j["id"].rsplit(":", 1)[0], []).append(j)

    def last_good(e, st):
        """The rows an employer had last time, when its feed failed for a reason that will likely pass."""
        if st in (404, 410) or e.get("ats") == "workable":
            return []
        rows = []
        for j in was.get(f"{e['ats']}:{e['slug'].split('/')[0]}", []):
            at = j.get("seen") or previous.get("generated")
            if at and (started - datetime.fromisoformat(at)).total_seconds() <= KEEP_HOURS * 3600 and fresh(j["posted"]) \
                    and title_ok(j) and not trust.problem(j["company"], j["title"]):
                rows.append(dict(j, seen=at))
        return rows

    jobs, seen, by_id, failed, raw = [], set(), {}, [], 0
    for e, st, n, kept, err in results:
        if err:
            kept = kept or last_good(e, st)
        if err or (not n and st not in (200, None)):
            failed.append(e["company"])
        raw += n
        for job in kept:
            key = (job["company"].lower(), job["title"].lower(), job["location"].lower())
            if key in seen:
                continue
            seen.add(key)
            if job["id"] in by_id:   # a feed can repeat a posting once per location
                first = by_id[job["id"]]
                both = list(dict.fromkeys(first["countries"] + job["countries"]))
                first["countries"] = [c for c in both if c != "Not stated"] or both
                if job["location"] not in first["location"].split(" / "):
                    first["location"] += " / " + job["location"]
                continue
            by_id[job["id"]] = job
            jobs.append(job)

    home = home_countries(jobs)
    for j in jobs:
        if j["countries"] == ["Not stated"]:
            again = countries_of(j["location"], (), j["title"])   # rows carried over were placed by older rules
            j["countries"] = again if again != ["Not stated"] else [home.get(j["company"], "Not stated")]

    # "added": when a job first showed up here, so the page can say what is new since someone's last visit
    generated = stamp()
    before = {j["id"]: j for j in previous["jobs"]}
    for j in jobs:
        old = before.get(j["id"])
        if old and old.get("checked") and old["url"] in (j["url"], linkcheck._fallback(j)):
            j["url"], j["checked"] = old["url"], old["checked"]   # opened and found good in an earlier crawl
        j["added"] = (old.get("added") or old.get("posted") or previous.get("generated")) if old else generated if before else j["posted"] or generated

    # nothing is shown until its link has been opened and found to lead to the job
    found = len(jobs)
    jobs, bad_links = linkcheck.check_jobs(jobs, log=log)
    log(f"links: {found - len(jobs)} jobs left out {bad_links}; fake or pay-to-work: {SCREENED}")

    jobs.sort(key=lambda j: j["posted"] or "", reverse=True)
    return {"generated": generated, "windowDays": days, "employers": len(emps), "employersOk": len(emps) - len(failed),
            "failed": failed, "rolesScanned": raw,
            "leftOut": {"links": bad_links, "untrusted": dict(SCREENED)},
            "state": {"rules": mark, "workable": wk, "smartrecruiters": sr_now}, "jobs": jobs}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--employers", default=os.path.join(HERE, "employers.json"))
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--out", default=os.path.join(HERE, "..", "site", "jobs.json"))
    ap.add_argument("--force", action="store_true", help="write the result even if it has under half of the last one's jobs")
    a = ap.parse_args()
    try:
        with open(a.out) as f:
            previous = json.load(f)
    except (FileNotFoundError, ValueError):
        previous = None
    out = run(a.days, a.workers, a.employers, log=lambda m: print(m, file=sys.stderr), previous=previous)
    if looks_broken(out, previous) and not a.force:
        sys.exit(f"only {len(out['jobs'])} jobs found against {len(previous['jobs'])} last time; "
                 f"kept the old {a.out} (use --force to replace it)")
    with open(a.out + ".tmp", "w") as f:
        json.dump(out, f, separators=(",", ":"))
    os.replace(a.out + ".tmp", a.out)
    from collections import Counter
    jobs = out["jobs"]
    print(json.dumps({k: v for k, v in out.items() if k not in ("jobs", "state")} | {
        "kept": len(jobs),
        "mode": Counter(j["mode"] for j in jobs), "type": Counter(j["type"] for j in jobs),
        "countries": Counter(c for j in jobs for c in j["countries"]).most_common(25)}, indent=1))


if __name__ == "__main__":
    main()
