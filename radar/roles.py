"""What kind of role a posting is: tech or not, a real internship or not, remote and for whom."""
from __future__ import annotations

import re

from .util import detect_region

# a strong tech signal wins over a soft non-tech word ("Software Engineer Intern, Manufacturing")
STRONG_TECH = re.compile(
    r"software|machine learning|\bml\b|\bai\b|\ba\.i\.|artificial intelligence|deep learning|computer vision|\bnlp\b|\bllm|"
    r"data scien|data engineer|backend|back-end|front-?end|full[- ]?stack|devops|devsecops|\bsre\b|site reliability|"
    r"firmware|embedded|electrical|electronic|hardware|fpga|asic|vlsi|\brf\b|\bdsp\b|signal processing|robot|mechatronic|"
    r"controls? (engineer|intern|systems)|perception|autonomy|platform engineer|infrastructure|cloud|cyber|security engineer|"
    r"\bquant\b|quantitative|\balgo|algorithm|photonic|quantum|\bchip|silicon|semiconductor|\bswe\b|sdet|"
    r"member of technical staff|forward deployed engineer|\bhpc\b|compiler|\bios\b|android|developer|programm|\brust\b|"
    r"python|c\+\+|golang|blockchain|smart contract|computer science|computer engineer|information technology|"
    r"\bit (services|support|security|intern)|softwareentwicklung|informatik|entwickler",
    re.I,
)
WEAK_TECH = re.compile(
    r"engineer|engineering|research|technical|\btech\b|systems|data analy|analytics|\bqa\b|quality assurance|"
    r"test(ing)? engineer|automation|builder|ingenieur",
    re.I,
)
# never tech, even next to a strong word ("AI Marketing Strategist", "Pre-Sales Builder / AI")
HARD_NONTECH = re.compile(
    r"sales|marketing|\bgtm\b|go-to-market|business development|\bbdr?\b|account exec|finance|financial|accounting|"
    r"accountant|legal|\blaw\b|paralegal|counsel|\bhr\b|human resources|recruit|talent|people (ops|operations|team|strategy)|"
    r"^people|content|social media|copywrit|communications|public relations|pharmacy|clinical|"
    r"customer (care|success|service|support)|kundenservice|vertrieb",
    re.I,
)
SOFT_NONTECH = re.compile(
    r"strateg|operations|\bops\b|bizops|compliance|privacy|community|client experience|founder|ceo office|coo office|"
    r"chief of staff|entrepreneur in residence|special projects|\bmba\b|credit|fund admin|brokerage|chemi|biolog|"
    r"microbio|synthetic bio|electrolyte|mechanical|manufactur|process engineer|packaging|supply chain|procurement|"
    r"carpent|workplace|office|assistant|launch|growth|partner|equipment|assessment|product manag|product operations|"
    r"project manag|design artist|visual design|product design|graphic|video|editor|writer|integrity|policy",
    re.I,
)
INTERNSHIP_RE = re.compile(
    r"\bintern(ship)?s?\b|\bco-?op\b|working student|werkstudent|praktik|\bstage\b|\bstagiaire|placement year|"
    r"\bplacement\b|summer (student|analyst|engineer)|apprentice",
    re.I,
)
DEGREE_GATED = re.compile(r"\bph\.?d\b|doctoral|\bmba\b|skillbridge", re.I)

REMOTE_RE = re.compile(r"\bremote\b|anywhere|worldwide|work from home|\bwfh\b|\bdistributed\b|fully online|telecommut", re.I)
TECH_CATEGORIES = re.compile(r"software|developer|engineer|data|machine|\bai\b|\bml\b|hardware|quant|devops|security|it\b|qa", re.I)


def is_tech(title: str | None, category: str | None = None) -> bool:
    """Tech internship? `category` is a source's own label (e.g. Simplify 'AI/ML/Data'), used as a weak signal."""
    t = title or ""
    if HARD_NONTECH.search(t):
        return False
    if STRONG_TECH.search(t):
        return True
    if SOFT_NONTECH.search(t):
        return False
    return bool(WEAK_TECH.search(t) or (category and TECH_CATEGORIES.search(category)))


def is_internship(title: str | None) -> bool:
    """A real internship / co-op / working-student role, not a full-time new-grad job."""
    return bool(INTERNSHIP_RE.search(title or ""))


def degree_gated(title: str | None) -> bool:
    """PhD / MBA / military-program roles an undergraduate cannot take."""
    return bool(DEGREE_GATED.search(title or ""))


def remote_scope(location: str | None, title: str | None = None) -> str:
    """'' when on-site, else who may work remotely: 'Remote (anywhere)', 'Remote (India)', 'Remote (US)', ..."""
    text = f"{location or ''} | {title or ''}"
    if not REMOTE_RE.search(text):
        return ""
    low = text.lower()
    if re.search(r"anywhere|worldwide|\bglobal\b|international", low):
        return "Remote (anywhere)"
    if "india" in low:
        return "Remote (India)"
    if re.search(r"\b(apac|asia)\b", low):
        return "Remote (APAC)"
    if "canada" in low:
        return "Remote (Canada)"
    if re.search(r"united states|\busa?\b|u\.s\.|america", low):
        return "Remote (US)"
    for part in re.split(r"\bor\b|;|\|", location or ""):
        r = detect_region(part)
        if r in ("US", "EU", "UK"):
            return f"Remote ({r})"
    rest = re.sub(r"\b(remote|fully|work from home|wfh|distributed|hybrid|opportunity|in|or|and)\b|[()\[\],;/|\-]|100%", " ", location or "", flags=re.I)
    rest = re.sub(r"\s+", " ", rest).strip()
    return f"Remote ({rest[:30]})" if rest else "Remote"
