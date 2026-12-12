"""Reads an advert's title and text: seniority, years asked, travel, French, students only."""
import re


ENTRY_MAX_LOWER = 3


_INT = re.compile('\\d+')


_EXP_PHRASE = re.compile('\\d+\\s*\\+?\\s*(?:to|-|–|—|through)?\\s*\\d*\\s*\\+?\\s*years?', re.I)


def parse_exp_phrase(phrase):
    if not phrase:
        return None
    nums = [int(n) for n in _INT.findall(phrase)]
    if not nums:
        return None
    has_plus = '+' in phrase
    if len(nums) == 1:
        return (nums[0], None if has_plus else nums[0])
    return (min(nums), max(nums))


def parse_exp_years(exp):
    if exp is None:
        return ('unknown', None)
    if isinstance(exp, str):
        phrases = [m.group(0) for m in _EXP_PHRASE.finditer(exp)]
    elif isinstance(exp, (list, tuple)):
        phrases = []
        for item in exp:
            phrases.extend((m.group(0) for m in _EXP_PHRASE.finditer(str(item))))
    else:
        return ('unknown', None)
    lows = []
    for p in phrases:
        b = parse_exp_phrase(p)
        if b:
            lows.append(b[0])
    if not lows:
        return ('unstated', None)
    return ('stated', min(lows))


_AGGREGATOR_COMPANIES = {'jobgether', 'jobright.ai', 'jobright', 'alignerr', 'campus4tech'}


def is_aggregator(company):
    c = re.sub('[^a-z0-9]', '', (company or '').lower())
    for name in _AGGREGATOR_COMPANIES:
        if re.sub('[^a-z0-9]', '', name) == c:
            return company
    return None


def exp_verdict(exp):
    kind, low = parse_exp_years(exp)
    if kind == 'stated':
        if low <= ENTRY_MAX_LOWER:
            return (True, f'min {low}yr <= {ENTRY_MAX_LOWER}')
        return (False, f'min {low}yr > {ENTRY_MAX_LOWER}')
    if kind == 'unstated':
        return (True, 'years unstated in body')
    return (True, 'years unknown (no body scanned) — confirm on body-read')


EXP_CONFLICT_SPREAD = 3


def exp_conflict(exp):
    kind, _ = parse_exp_years(exp)
    if kind != 'stated':
        return None
    phrases = []
    items = exp if isinstance(exp, (list, tuple)) else [exp]
    for item in items:
        phrases.extend((m.group(0) for m in _EXP_PHRASE.finditer(str(item))))
    lows = [b[0] for b in (parse_exp_phrase(p) for p in phrases) if b]
    if len(lows) < 2:
        return None
    lo, hi = (min(lows), max(lows))
    if hi - lo >= EXP_CONFLICT_SPREAD and hi > ENTRY_MAX_LOWER:
        return f'conflicting years signals in body ({lo}yr vs {hi}yr) — the gate used {lo}yr; confirm the REQUIREMENT (perks/tenure text is often mis-scanned as experience)'
    return None


_TRAVEL_PCT = re.compile('(\\d{1,3})\\s*%\\s*(?:of\\s+(?:the\\s+)?time\\s+)?travel|travel[^.\\n]{0,40}?(\\d{1,3})\\s*%', re.I)


_TRAVEL_SOFT = re.compile('\\b(extensive|frequent|significant|regular|considerable)\\s+travel\\b|\\btravel\\s+(?:is\\s+)?required\\b|\\bwilling(?:ness)?\\s+to\\s+travel\\b', re.I)


TRAVEL_DROP_PCT = 25


def travel_verdict(description):
    jd = description or ''
    if not jd.strip():
        return ('ok', 'no body scanned')
    worst = 0
    for m in _TRAVEL_PCT.finditer(jd):
        pct = next((int(g) for g in m.groups() if g), 0)
        if pct <= 100:
            worst = max(worst, pct)
    if worst >= TRAVEL_DROP_PCT:
        return ('drop', f'requires ~{worst}% travel')
    if worst:
        return ('flag', f'mentions ~{worst}% travel')
    if _TRAVEL_SOFT.search(jd):
        return ('flag', 'mentions a travel expectation without a percentage')
    return ('ok', 'no travel signal')


_STUDENT_ONLY = re.compile('(?:\\bcurrently\\s+(?:enrolled|pursuing|attending|registered|studying)\\b|\\b(?:enrolled|registered)\\s+(?:in|at|with)\\s+(?:an?\\s+)?(?:accredited\\s+)?(?:post-?secondary|university|college|degree|diploma|bachelor\\w*|master\\w*|ph\\.?d)|\\bpursuing\\s+(?:an?\\s+|your\\s+)?(?:bachelor\\w*|master\\w*|ph\\.?d|degree|diploma|post-?secondary|undergraduate|graduate\\s+degree)|\\b(?:must|should)\\s+be\\s+(?:an?\\s+)?(?:current\\s+|full-?time\\s+)?(?:student|enrolled)\\b|\\breturning\\s+(?:to\\s+)?(?:school|university|college|your\\s+studies)\\b|\\bstudent\\s+status\\b|\\bco-?op\\s+(?:work\\s+term|program\\s+requirement)\\b)', re.I)


_STUDENT_NEG = re.compile('\\b(?:not|no|without)\\b[^.\\n]{0,30}$', re.I)


_INTERN_TITLE = re.compile('\\b(interns?|internships?|co-?ops?|summer student|student (?:position|role|program))\\b', re.I)


def student_only_verdict(title, description):
    jd = description or ''
    if jd.strip():
        for m in _STUDENT_ONLY.finditer(jd):
            if _STUDENT_NEG.search(jd[max(0, m.start() - 35):m.start()]):
                continue
            snippet = jd[max(0, m.start() - 20):m.end() + 30].replace('\n', ' ').strip()
            return ('drop', f'students only: "{snippet}"')
    if _INTERN_TITLE.search(title or '') and (not jd.strip()):
        return ('flag', 'internship/co-op title, body not scanned — confirm it is not student-only before treating as apply-ready')
    return ('ok', 'no student-only signal')


_BILINGUAL_SOFT = re.compile('\\b(?:bilingual(?:ism)?|french|biling(?:ue|uisme)?|fran[çc]ais)\\b(?:[^.\\n]{0,40}?)\\b(?:an?\\s+asset|a\\s+plus|nice[-\\s]to[-\\s]have|preferred|considered\\s+an\\s+asset|not\\s+required|optional|un\\s+atout)\\b', re.I)


_BILINGUAL_HARD = re.compile('\\bbilingual\\b|\\bbiling(?:ue|uisme)\\b|\\bbiling(?:ual(?:ism)?)\\b[^.\\n]{0,40}?\\brequired\\b|\\bfrench\\b\\s*[:\\-]?\\s*\\(?\\s*required\\s*\\)?|\\brequire[sd]?\\b[^.\\n]{0,30}\\bfrench\\b|\\bmust\\s+(?:be\\s+)?(?:fluent|proficient)\\s+in\\s+french\\b|\\bfluent\\b[^.\\n]{0,15}\\bfrench\\b|\\benvironnement\\s+(?:complètement\\s+|100%\\s+)?bilingue\\b|\\bfran[çc]ais\\s+(?:requis|exig[ée]|obligatoire)\\b', re.I)


_FRENCH_TELLS = re.compile('\\b(?:vous|nous|[êe]tes|sommes|recherchons|notre|votre|[ée]quipe|soci[ée]t[ée]|chez|cette|tr[èe]s|travailler|poste|d[ée]veloppement|ventes|repr[ée]sentant|entreprise|joindre|dynamique|passionn[ée]e?)\\b', re.I)


FRENCH_TELL_MIN = 6


def bilingual_verdict(title, description=None):
    title = title or ''
    body = description or ''
    blob = f'{title} {body}'
    if not blob.strip():
        return ('ok', 'no title/body text')
    if _BILINGUAL_SOFT.search(blob):
        return ('flag', 'mentions bilingual/French as a preference, not a stated requirement — confirm on body')
    if _BILINGUAL_HARD.search(blob):
        return ('drop', 'bilingual/French required')
    if body and len(_FRENCH_TELLS.findall(body)) >= FRENCH_TELL_MIN:
        return ('drop', 'job description is written primarily in French — French fluency required')
    return ('ok', 'no bilingual/French requirement signal')


def _senior_simple(title):
    t = title or ''
    return bool(re.search('\\b(senior|sr\\.?|staff|principal|lead|director|manager|mgr|head of|head,|vp|vice[-\\s]?president|chief|architect)\\b', t, re.I))
