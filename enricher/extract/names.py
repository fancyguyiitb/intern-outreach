"""Name normalisation, email templates, pattern inference and candidate generation.

Name parsing is ported from coldreach `generate/patterns.py` (MIT, (c) 2024 Dhruv Mojila) with Indian
additions: honorifics (Dr, CA, Er, Adv, Prof, Shri...), leading initials ("R. Karthik"), single-token names.
Shape-only inference (`shape_pattern`) and companion formats come from coldreach `generate/learner.py`."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

HONORIFICS = frozenset(
    "mr mrs ms miss dr prof er ca cs adv shri smt sri sir madam capt col lt maj wg cdr brig gen hon".split()
)
SUFFIXES = frozenset("jr sr ii iii iv phd md esq mba cfa frcs mbbs pmp".split())

# template -> (ordered) placeholders: first, last, f (first initial), l (last initial)
TEMPLATES: list[str] = [
    "{first}", "{first}.{last}", "{first}{last}", "{f}{last}", "{f}.{last}", "{first}{l}", "{first}.{l}",
    "{first}_{last}", "{first}-{last}", "{last}.{first}", "{last}{f}", "{last}",
]
PRIOR_STARTUP = ["{first}", "{first}.{last}", "{f}{last}"]
PRIOR_LARGE = ["{first}.{last}", "{f}{last}", "{first}"]
COMPANIONS: dict[str, list[str]] = {
    "{first}.{last}": ["{f}{last}"],
    "{f}{last}": ["{first}.{last}"],
    "{f}.{last}": ["{first}.{last}"],
    "{first}": ["{first}.{last}"],
}


def strip_accents(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text)
    return "".join(c for c in nfd if unicodedata.category(c) != "Mn")


def _clean_token(tok: str) -> str:
    return re.sub(r"[^a-z]", "", strip_accents(tok).lower())


@dataclass(frozen=True)
class ParsedName:
    first: str
    last: str
    tokens: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return bool(self.first)

    @property
    def splittable(self) -> bool:
        return bool(self.first and self.last)

    @property
    def f(self) -> str:
        return self.first[:1]

    @property
    def l(self) -> str:  # noqa: E741
        return self.last[:1]


def parse_name(full_name: str) -> ParsedName:
    """'Dr. Priya S. Sharma' -> first=priya last=sharma; 'R. Karthik' -> first=karthik last='';
    'Mary-Jane Watson' -> first=maryjane last=watson; 'Aarav' -> first=aarav last=''."""
    if not full_name:
        return ParsedName("", "", ())
    raw = re.sub(r"\(.*?\)", " ", full_name)  # drop parenthesised nicknames
    raw = raw.split(",")[0]  # "Sharma, Priya" is rare on Indian sites; treat the comma as a credential separator
    tokens: list[str] = []
    for part in raw.replace("/", " ").split():
        hyph = part.replace("-", "")
        tok = _clean_token(hyph)
        if not tok:
            continue
        if tok in HONORIFICS or tok in SUFFIXES:
            continue
        tokens.append(tok)
    if not tokens:
        return ParsedName("", "", ())
    # initials are not names: single letters, and two-letter tokens without a vowel ("RK", "SK")
    words = [t for t in tokens if len(t) > 2 or (len(t) == 2 and any(v in t for v in "aeiouy"))]
    if not words:
        return ParsedName("", "", tuple(tokens))
    first = words[0]
    last = words[-1] if len(words) > 1 else ""
    return ParsedName(first, last, tuple(tokens))


def apply_template(template: str, name: ParsedName) -> str | None:
    if not name.ok:
        return None
    needs_last = "{last}" in template or "{l}" in template
    if needs_last and not name.last:
        return None
    local = template.format(first=name.first, last=name.last, f=name.f, l=name.l)
    return local if local and "{" not in local else None


def candidates(name: ParsedName, domain: str, *, pattern: str | None, pattern_confidence: float,
               company_type: str | None, max_candidates: int = 3) -> list[tuple[str, str, float]]:
    """[(email, template, confidence)] in priority order, deduplicated."""
    out: list[tuple[str, str, float]] = []
    seen: set[str] = set()

    def push(tpl: str, conf: float) -> None:
        local = apply_template(tpl, name)
        if local:
            e = f"{local}@{domain}"
            if e not in seen:
                seen.add(e)
                out.append((e, tpl, round(conf, 3)))

    if pattern:
        push(pattern, pattern_confidence)
        if pattern_confidence < 0.8:
            for c in COMPANIONS.get(pattern, []):
                push(c, pattern_confidence * 0.6)
    else:
        prior = PRIOR_STARTUP if company_type in (None, "startup", "unknown") else PRIOR_LARGE
        for i, tpl in enumerate(prior):
            push(tpl, 0.4 - 0.1 * i)
    return out[:max_candidates]


def infer_pattern(examples: list[tuple[str, str]]) -> tuple[str | None, float, int]:
    """From [(email, full_name)] at one domain, pick the template explaining the most examples.
    Returns (template, confidence = explained / usable examples, explained)."""
    usable = 0
    counts: Counter[str] = Counter()
    for email, full_name in examples:
        name = parse_name(full_name or "")
        if not name.ok or "@" not in email:
            continue
        local = email.split("@", 1)[0].lower()
        usable += 1
        for tpl in TEMPLATES:
            if apply_template(tpl, name) == local:
                counts[tpl] += 1
    if not counts or usable == 0:
        return None, 0.0, 0
    tpl, n = counts.most_common(1)[0]
    # prefer the more specific template on ties (e.g. {first}.{last} over {first} when both explain 1 example)
    best = [t for t, c in counts.items() if c == n]
    if len(best) > 1:
        tpl = sorted(best, key=lambda t: (-len(t), TEMPLATES.index(t)))[0]
    return tpl, round(n / usable, 3), n


def shape_pattern(local_parts: list[str]) -> str | None:
    """Guess a template from the shape of personal local parts alone (no owner names). Weak evidence."""
    counts: Counter[str] = Counter()
    for local in local_parts:
        local = local.lower()
        if not re.match(r"^[a-z][a-z._-]*$", local) or local.isdigit():
            continue
        if "." in local:
            a, b = local.split(".", 1)
            if len(a) == 1:
                counts["{f}.{last}"] += 1
            elif len(b) == 1:
                counts["{first}.{l}"] += 1
            else:
                counts["{first}.{last}"] += 1
        elif "_" in local:
            counts["{first}_{last}"] += 1
        elif "-" in local:
            counts["{first}-{last}"] += 1
        elif len(local) <= 6:
            counts["{first}"] += 1
        else:
            counts["{first}"] += 1  # could also be {f}{last}; both unprovable from shape alone
    if not counts:
        return None
    return counts.most_common(1)[0][0]


# ---------------------------------------------------------------------------------------------
# titles -> role buckets
# ---------------------------------------------------------------------------------------------
_BUCKET_RULES: list[tuple[str, re.Pattern]] = [
    ("recruiter", re.compile(r"\b(recruit|talent|hr\b|hrbp|hrd\b|ta\b|human resources|human resource|people (ops|operations|partner)|hiring manager|campus|chro|chief people|chief human)", re.I)),
    ("cto", re.compile(r"\b(cto|chief (technology|technical|product|ai|data|information) officer)\b", re.I)),
    ("founder", re.compile(r"\b(co-?founder|founder|ceo|chief executive|managing director|md\b|promoter)", re.I)),
    ("eng_head", re.compile(r"\b(head of (engineering|technology|tech|ai|ml|data|platform|product engineering)|director(,| of)? (engineering|technology|ai|ml|data)|engineering (head|director)|chief architect|(vp|vice president|svp|evp),? (of )?(engineering|technology|ai|ml|data|product|platform))\b", re.I)),
    ("eng_manager", re.compile(r"\b(engineering manager|em\b|team lead|technical manager|development manager|manager,? (engineering|technology|software))", re.I)),
    ("tech_lead", re.compile(r"\b(tech(nical)? lead|lead (engineer|developer|data scientist|ml)|staff engineer|principal engineer|architect|senior engineering lead)", re.I)),
]


NON_TARGET = re.compile(
    r"\b(media|marketing|sales|finance|financial|legal|counsel|communications?|public relations|\bpr\b|brand|content|"
    r"designer|accounts?|accountant|investor relations|business development|partnerships?|supply chain|procurement|"
    r"customer success|customer support|administration|admin\b|secretary|receptionist|office manager|compliance|audit|tax|"
    r"treasury|facilities|logistics|merchandis|retail|store|editor|journalist|advisor|adviser|board member|independent director|"
    r"non-executive|chairman|chairperson|investor|intern\b)",
    re.I,
)


def bucket_for_title(title: str | None) -> str:
    if not title:
        return "other"
    if NON_TARGET.search(title) and not re.search(r"\b(cto|ceo|founder|engineering|technology|recruit|talent|hr\b|human resource)", title, re.I):
        return "other"
    for bucket, rx in _BUCKET_RULES:
        if rx.search(title):
            return bucket
    return "other"


_NOT_A_NAME = frozenset(
    "digital health executive team media relations global solutions data cloud product marketing sales office support "
    "customer success services group india technologies technology labs admin hr careers career jobs contact info about "
    "company board leadership management engineering department center centre hub studio partner partners investor "
    "investors press news blog founder founders director head manager officer lead chief president vice senior junior "
    "associate assistant intern interns staff member members welcome hello hiring apply join our the and of for with in "
    "at by to ai ml analytics security finance legal operations strategy innovation research development foundation "
    "academy university college school institute private limited ltd pvt inc llp corporate corporation business "
    "developer developers engineer engineers backend frontend fullstack full stack software web mobile android ios devops qa "
    "tester designer analyst consultant specialist scientist coordinator representative trainee writer accountant "
    "recruiter recruiters executive executives sde sre human resources resource time collection collections ceo cto coo cfo cpo cio cmo chro md vp evp svp avp".split()
)


def plausible_person_name(full_name: str, company: str | None = None) -> bool:
    """Reject headings and roles extracted as names ("Digital Health Executive", "Our Team", "Galytix CEO")."""
    if company:
        comp = {w for w in re.findall(r"[a-z0-9]+", strip_accents(company).lower()) if len(w) > 2}
        if comp & {w.lower() for w in re.findall(r"[A-Za-z0-9]+", full_name or "")}:
            return False
    toks = re.findall(r"[A-Za-z][A-Za-z'\-.]*", full_name or "")
    if not (2 <= len(toks) <= 5) or any(ch.isdigit() for ch in full_name or ""):
        return False
    words = [t.strip(".").lower() for t in toks if len(t.strip(".")) > 1]
    if len(words) < 1:
        return False
    hits = sum(1 for w in words if w in _NOT_A_NAME)
    return hits == 0


_TITLE_WORDS = frozenset(
    "software engineering engineer senior sr junior jr lead principal staff associate assistant asst head chief vice president "
    "director manager founder co-founder cofounder co ceo cto coo cfo cpo cio cmo cro chro cdo cso cdso evp svp vp avp global regional "
    "india apac emea group deputy executive general managing technical tech product data ai ml hr talent people human recruitment "
    "recruiter ta campus platform cloud devops qa frontend backend full stack mobile android ios site reliability team sde sre "
    "member and & of the for a an operating officer technology information growth business customer chief's machine learning "
    "research science scientist architect architecture security infrastructure infra solutions acquisition resources partner "
    "development developer design designer analytics analyst intern program project delivery quality firmware hardware embedded "
    "systems system network networks web full-stack devsecops strategy strategic transformation digital innovation operations "
    "marketing sales finance legal content brand media relations communications".split()
)
_ROLE_CORE = frozenset("officer manager director head lead engineer president founder cofounder co-founder chief vp evp svp avp "
                       "architect recruiter scientist developer analyst designer partner principal ceo cto coo cfo cpo cio cmo chro".split())
_UNIT_WORDS = frozenset("team teams group division unit platform org organization organisation business bu squad pod lab labs".split())
_ELSEWHERE = re.compile(r"\b(ex|ex-|former|formerly|previously|retired|emeritus|investor|angel|board member|board of|advisor|adviser|"
                        r"mentor|venture|fund|capital|limited partner|general partner|independent director|non-executive)\b", re.I)


def title_elsewhere(title: str | None, company: str) -> bool:
    """True when the title describes a role at ANOTHER organisation, a past role, or an investor/board seat
    ("Salesforce CEO", "CEO & Co-Founder of Zerodha", "Cofounder ex CEO", "Managing Director, SVC Angel")."""
    if not title:
        return False
    t = title.strip()
    if _ELSEWHERE.search(t):
        return True
    comp = {w for w in re.findall(r"[a-z0-9]+", strip_accents(company).lower()) if len(w) > 1}
    comp_joined = "".join(re.findall(r"[a-z0-9]+", strip_accents(company).lower()))

    def is_company(words: list[str]) -> bool:
        j = "".join(words)
        return bool(words) and (all(w in comp for w in words) or (len(j) >= 3 and (j in comp_joined or comp_joined in j)))

    # "... of/at/@ <Org>" where <Org> is not a function word and not this company
    for m in re.finditer(r"\b(?:of|at|@)\s+([A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*)*)", t):
        words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", m.group(1))]
        if words and not all(w in _TITLE_WORDS for w in words) and not is_company(words):
            return True
    # "<Org> CEO": the title starts with a word that is neither a role word nor this company
    first = re.findall(r"[A-Za-z0-9&\-]+", t)
    if len(first) >= 2:
        w0 = first[0].lower()
        if w0 not in _TITLE_WORDS and not is_company([w0]) and not re.match(r"^(dr|mr|ms|mrs)$", w0):
            return True
    # "..., Chief People Officer, Crunchbase": a comma-separated part that is an organisation, not a role.
    # A part with a role word ("Chief People & Places Officer") or naming an internal unit ("QuickBooks Team") is fine.
    parts = re.split(r"[,|]", t)
    if len(parts) > 1:
        for part in parts:
            words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", part)]
            if not words or not part.strip()[:1].isupper():
                continue
            if any(w in _ROLE_CORE for w in words) or words[-1] in _UNIT_WORDS:
                continue
            if not all(w in _TITLE_WORDS for w in words) and not is_company(words):
                return True
    # "Managing Director, <Fund>" / "Partner, <Firm>"
    m = re.match(r"^(managing director|director|partner|general partner|principal)\s*[,|–-]\s*(.+)$", t, re.I)
    if m:
        words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", m.group(2))]
        if words and not all(w in _TITLE_WORDS for w in words) and not is_company(words):
            return True
    return False
