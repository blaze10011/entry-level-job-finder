"""
Keeps fake jobs, pyramid (MLM) selling and pay-to-work adverts off the site.

    problem(company, title, text) -> a short reason to leave the posting out, or ""
    floods(records)               -> ids of copy-paste adverts: one firm, one advert, many towns

The rules look for what the posting itself says. A warning against scams ("we will never ask
for a fee", "we do not interview over Telegram") is the opposite of one, so a phrase counts
only when no denial or warning stands next to it.

Leaving a company out is a choice about what this site lists. It is not a claim about the company.
"""
import re
from collections import defaultdict

# Direct selling and network marketing, where most people are paid for sales or recruits, not a wage,
# and firms that mainly advertise commission-only or pay-to-train "opportunities".
NOT_LISTED = {re.sub(r"[^a-z0-9]", "", n.lower()) for n in """
Amway|Herbalife|Herbalife Nutrition|Mary Kay|Nu Skin|doTERRA|Young Living|Arbonne|Monat|Rodan + Fields|LuLaRoe|Scentsy
Pampered Chef|Shaklee|USANA|Melaleuca|Forever Living|Forever Living Products|Juice Plus|Isagenix|Younique|Color Street|Immunotec|Enagic
4Life|DXN|QNET|Vestige|Vestige Marketing|Modicare|Mi Lifestyle|Oriflame|Utility Warehouse|ACN|Ambit Energy|LegalShield
Team National|World Financial Group|Primerica|PHP Agency|Family First Life|Symmetry Financial Group|Equis Financial
American Income Life|Vector Marketing|Cutco|Appco|Credico|Smart Circle|Cydcor|IM Mastery Academy|Stella & Dot|Jeunesse|Plexus|It Works
Hillside Assets Limited|Noventra Group Europe|Tower Trophies|Siegen HR Solutions, Inc.|RISENLEAD Coaching Academy|Millennial Assistants, LLC.|Pranam Recruiters
""".replace("\n", "|").split("|") if n.strip()}

DENIAL = re.compile(r"\b(never|not|cannot|\w*n[’']t|no|without|neither|beware|avoid|warning|scams?|scammers?|fraud\w*|fake|phishing|impersonat\w+|legitimate|report (?:it|any))\b", re.I)

RULES = [(why, re.compile(rx, re.I)) for why, rx in [
    ("pyramid selling", r"\bmulti[- ]?level marketing\b|\bnetwork marketing\b|\bMLM\b|\byour downline\b|\bbuild (?:your|a) downline\b"
                        r"|\brecruit (?:your own|other) (?:distributors|sellers|partners) and earn\b"
                        r"|\b(?:become|as) an independent (?:distributor|beauty consultant|wellness (?:coach|consultant))\b"),
    ("no wage, commission only", r"\bcommission[- ]only\b|\b100% commission\b|\bonly commission\b|\bcommission[- ]based only\b|\b(?:there is )?no (?:fixed|base|basic) salary\b"
                                 r"|\bunpaid (?:internship|role|position|trial)\b|\bthis is an unpaid\b|\bfisso mensile:? non previsto\b|\bsolo provvigion\w+|\b100% comis\w+|\bs[oó]lo comisi\w+|\buniquement (?:à la )?commission\b"),
    ("asks the applicant for money", r"\b(?:you|candidates?|applicants?|trainees?) (?:must|will|need to|have to|should|are required to)\s+(?:first )?(?:pay|buy|purchase|deposit)\b.{0,50}\b(?:fees?|charges?|deposit|kit|training|course)\b"
                                     r"|\b(?:registration|enrol?lment|joining|training|security) (?:fees?|charges?|deposit)\b.{0,40}\b(?:refundable|before joining|is required|applicable|payable|rs\.?|inr|₹)"
                                     r"|\brefundable deposit\b.{0,40}\bjoining\b|\bpay after placement\b|\bstarter (?:kit|pack) (?:fee|cost|purchase)\b"),
    ("asks to move money or parcels", r"\byour (?:own|personal) bank account\b.{0,60}\b(?:transfer|receive|payment|deposit)|\breshipp?ing\b.{0,40}\bhome\b|\bmoney transfer agent\b|\bpayment processing agent\b"
                                      r"|\bdeposit (?:the |a )?che(?:ck|que)s?\b.{0,40}\b(?:account|keep)"),
    ("hires over a chat app", r"\b(?:message|text|contact|dm|reach|add|apply|interview\w*|chat)\b.{0,30}\b(?:on|via|over|through|by)\s+(?:telegram|whatsapp|signal|google hangouts)\b.{0,60}(?:\+?\d[\d\s-]{7,}|@\w{4,}|t\.me/|wa\.me/)"
                              r"|\bt\.me/\w+|\bwa\.me/\d+"),
    ("too good to be true", r"\bbe your own boss\b|\bget rich quick\b|\bwork from your phone\b"
                            r"|\bearn (?:up to )?[$£€₹]\s?[\d,]+\+?\s*(?:a|per|every|/)\s*day\b|\b(?:like|liking) (?:and subscribe|youtube videos)\b|\bsimple online tasks\b|\bquick cash\b"),
    ("trading with no experience", r"\b(?:no (?:prior |previous )?(?:\w+ )?experience (?:is )?(?:required|needed|necessary)|full training|training and guidance are provided|from scratch)\b[\s\S]{0,1500}\b(?:digital assets?|crypto\w*|forex|trading (?:process|platform|signal|solution)\w*|price charts?)\b"
                                   r"|\b(?:digital assets?|crypto\w*|forex|data-driven trading)\b[\s\S]{0,1500}\b(?:no (?:prior |previous )?(?:\w+ )?experience (?:is )?(?:required|needed|necessary)|full training)\b"),
    ("asks for a private email", r"\b(?:send|email|mail|forward|submit)\b.{0,60}\b[\w.+-]+@(?:gmail|yahoo|hotmail|outlook|proton|protonmail|aol)\.(?:com|co\.uk|co\.in|me|in)\b"),
]]

BAD_TITLE = re.compile(r"\bvirtual employment\b|\bcommission[- ](?:only|based)\b|\bearn (?:up to )?[$£€₹]|[$£€₹]\s?\d[\d,]*\s*(?:a|per|/)\s*day\b|\bspare time\b|\bside hustle\b|\bwork from home\b.{0,25}\bno experience\b"
                       r"|\bno experience\b.{0,25}\bwork from home\b|\bbe your own boss\b|\bbusiness opportunity\b|\bindependent (?:distributor|beauty consultant)\b|\bmystery shopper\b|\bvolunteers?\b(?! (?:coordinator|manager|engagement|programme|program|recruit))|\bpackage handler from home\b|\bp\.? ?iva\b|\bprocacciatore\b|\bagente di commercio\b|\bhandelsvertreter\b|\bcommercial\b.*\bind[ée]p(?:endant|\b)|\bsales partner \(wfh\)", re.I)
NO_EMPLOYER = re.compile(r"^(?:confidential|anonymous|hiring company|private (?:company|employer)|a company|company name|n/?a|unknown|test|demo|employer)?$", re.I)
# Fee warnings and "we do not interview over WhatsApp" sit close by; look this far either side.
NEAR = 110


def _said(rx, text):
    """The first match that is an offer rather than a denial or a warning."""
    for m in rx.finditer(text):
        if not DENIAL.search(text[max(0, m.start() - NEAR):m.start()]) and not DENIAL.search(text[m.end():m.end() + 50]):
            return m.group(0)
    return ""


# Fine from an employer's own careers feed (Auto1 really does take applicants over WhatsApp), but on an
# open job board, where anyone can post, these are how a fake recruiter works.
OPEN_BOARD_ONLY = {"hires over a chat app", "asks for a private email", "trading with no experience"}


def problem(company, title, text="", open_board=False):
    name = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    if NO_EMPLOYER.match((company or "").strip()):
        return "no employer named"
    if name in NOT_LISTED:
        return "company not listed"
    if BAD_TITLE.search(title or ""):
        return "title"
    for why, rx in RULES:
        if why in OPEN_BOARD_ONLY and not open_board:
            continue
        if _said(rx, f"{title}. {text or ''}"):
            return why
    return ""


def floods(records, limit=5):
    """Copy-paste adverts: the same firm posting the same advert under `limit` or more different
    titles that differ only in the place ("Kent Customer Support Agent | Work from Home...")."""
    groups = defaultdict(set)
    for r in records:
        words = re.findall(r"[a-z0-9]+", (r.get("title") or "").lower())
        if len(words) >= 5:
            groups[(r.get("company") or "").lower(), " ".join(words[-4:])].add(r["id"] if "id" in r else r["source"] + ":" + r["job_id"])
    return {i for ids in groups.values() if len(ids) >= limit for i in ids}
