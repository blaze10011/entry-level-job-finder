"""Reads Job Bank (Canada) search results."""
import html
import re
from datetime import datetime


UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'


BASE = 'https://www.jobbank.gc.ca/jobsearch/jobsearch'


HOST = 'https://www.jobbank.gc.ca'


def _clean(s):
    return re.sub('\\s+', ' ', html.unescape(re.sub('<[^>]+>', ' ', s or ''))).strip()


def _parse_date(s):
    s = _clean(s)
    for fmt in ('%B %d, %Y', '%b %d, %Y'):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


_ITEM = re.compile('<a\\s+href="([^"]+)"[^>]*class="resultJobItem">(.*?)</ul>', re.S | re.I)


_NOCTITLE = re.compile('<span class="noctitle">(.*?)</span>', re.S | re.I)


_DATE = re.compile('<li class="date">(.*?)</li>', re.S | re.I)


_BUSINESS = re.compile('<li class="business">(.*?)</li>', re.S | re.I)


_LOCATION = re.compile('<li class="location">(.*?)</li>', re.S | re.I)


_SALARY = re.compile('<li class="salary">(.*?)</li>', re.S | re.I)


_JOBNO = re.compile('/jobposting[a-z]*/(\\d+)', re.I)


def _clean_url(href):
    path = href.split(';')[0].split('?')[0]
    if path.startswith('/'):
        return HOST + path
    return path


def parse(html):
    out = []
    for href, block in _ITEM.findall(html):
        title = _clean(_NOCTITLE.search(block).group(1)) if _NOCTITLE.search(block) else ''
        date_raw = _DATE.search(block)
        posted = _parse_date(date_raw.group(1)) if date_raw else None
        company = _clean(_BUSINESS.search(block).group(1)) if _BUSINESS.search(block) else ''
        location = _clean(_LOCATION.search(block).group(1)) if _LOCATION.search(block) else ''
        location = location.replace('Location', '').strip()
        salary = _clean(_SALARY.search(block).group(1)).replace('Salary', '').strip() if _SALARY.search(block) else None
        jobno = _JOBNO.search(href)
        out.append({'source': 'jobbank', 'job_id': jobno.group(1) if jobno else None, 'title': title, 'company': company, 'location': location, 'remote': None, 'needs_body_check': 'remote', 'apply_url': _clean_url(href), 'posted_at': posted, 'salary': salary})
    return out


_STOPWORDS = {'a', 'an', 'the', 'of', 'for', 'and', 'or', 'in', 'on', 'to', 'with'}


def _tokenize(s):
    s = s.lower().replace('-', '')
    return {w for w in re.split('\\W+', s) if w}


def _relevance_check(keyword, title):
    kw_words = _tokenize(keyword) - _STOPWORDS
    title_words = _tokenize(title or '')
    return bool(kw_words & title_words)
