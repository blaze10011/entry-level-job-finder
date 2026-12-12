"""Small helpers for reading job feeds: fetch, dates, plain text, years mentioned."""
import json
import os
import re
import ssl
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta


UA = 'Mozilla/5.0 (EntryLevelJobFinder)'


TIMEOUT = 12


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    if os.path.exists('/etc/ssl/cert.pem'):
        return ssl.create_default_context(cafile='/etc/ssl/cert.pem')
    return ssl.create_default_context()


_CTX = _ssl_context()


def now():
    return datetime.now(timezone.utc)


def _get(url):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_CTX) as r:
        return (r.status, json.loads(r.read().decode('utf-8')))


def _iso_from_ms(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except Exception:
        return None


def _iso_date(s):
    if not s:
        return None
    s = str(s).replace('Z', '+00:00')
    try:
        return datetime.fromisoformat(s).date().isoformat()
    except Exception:
        return s[:10] if len(s) >= 10 else None


def _strip_html(s):
    if not s:
        return ''
    s = re.sub('<[^>]+>', ' ', s)
    s = re.sub('&[a-z#0-9]+;', ' ', s)
    return re.sub('\\s+', ' ', s).strip()


_EXP = re.compile('\\d+\\s*\\+?\\s*(?:to|-|–|—)?\\s*\\d*\\s*\\+?\\s*years?', re.I)


def _scan_experience(text):
    if not text:
        return None
    hits = []
    for m in _EXP.finditer(text):
        phrase = re.sub('\\s+', ' ', m.group(0)).strip()
        if re.search('\\d', phrase) and phrase.lower() not in (h.lower() for h in hits):
            hits.append(phrase)
    return hits[:6]


def _workday_posted(s):
    s = (s or '').lower()
    today = now().date()
    if 'today' in s:
        return today.isoformat()
    if 'yesterday' in s:
        return (today - timedelta(days=1)).isoformat()
    m = re.search('(\\d+)\\s*\\+?\\s*day', s)
    if m:
        return (today - timedelta(days=int(m.group(1)))).isoformat()
    m = re.search('(\\d+)\\s*\\+?\\s*month', s)
    if m:
        return (today - timedelta(days=30 * int(m.group(1)))).isoformat()
    return None


def load_employers(path):
    if not os.path.exists(path):
        return {'employers': []}
    with open(path) as f:
        return json.load(f)
