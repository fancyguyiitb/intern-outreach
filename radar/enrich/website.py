"""Crawl a company's own website: team/about pages -> people, emails, social links, ATS board, GitHub org."""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import urljoin, urlparse

import warnings

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from ..config import settings
from ..http import Fetcher
from ..util import EMAIL_RE, NAME_RE, clean_emails, domain_of, looks_like_fund

log = logging.getLogger("radar.website")

TEAM_PATHS = ["/team", "/about", "/about-us", "/people", "/company", "/our-team", "/leadership", "/founders", "/who-we-are", "/careers", "/jobs", "/join", "/join-us", "/contact"]
TEAM_LINK_RE = re.compile(r"(team|about|people|company|leadership|founders|who-we-are|our-story|careers|jobs|join|contact|work-with-us|hiring)", re.I)
ROLE_RE = re.compile(
    r"\b(CEO|CTO|COO|CFO|CPO|CMO|CRO|CSO|CDO|CIO|Chief|Founder|Co-?Founder|Founding|President|VP|Vice President|Head of|Director|Principal|Engineer|Developer|Scientist|Researcher|Designer|Manager|Partner|Advisor|Recruiter|Analyst|Architect|Intern|Fellow|Member of Technical Staff|Technical Staff|MTS|General Counsel|Lead|Officer|Chairman|Chairwoman|Executive|Associate|Specialist|Coordinator|Consultant|Professor|Investor|Operator|Owner|Strategist|Evangelist|Advocate|Expert)\b",
    re.I,
)
WEAK_ROLE_RE = re.compile(r"\b(Staff|Senior|Sr\.?|Engineering|Product|Operations|Growth|Marketing|Sales|Talent|People|Data|ML|AI|Software|Backend|Frontend|Full[- ]?stack|DevOps|Platform|Security|Hardware|Robotics|Design|Research|Finance|Legal|Ops|GTM|Infrastructure|Infra|Science)\b", re.I)
SENTENCE_CUT_RE = re.compile(r"(?<=[a-z\)\.])\s+(?=[A-Z][a-z]*\s+[a-z])")
STOP_NAMES = {
    "our team", "the team", "meet the team", "our story", "about us", "contact us", "privacy policy", "terms of service",
    "san francisco", "new york", "los angeles", "palo alto", "mountain view", "united states", "united kingdom",
    "read more", "learn more", "get started", "sign in", "sign up", "log in", "book a demo", "request demo",
    "open positions", "join us", "view all", "all rights", "machine learning", "artificial intelligence",
    "chief executive", "chief technology", "software engineer", "product manager", "data scientist",
    "general partner", "menlo park", "redwood city", "el segundo", "tel aviv", "hong kong", "new jersey",
    "north america", "south america", "customer success", "head office", "case studies", "trust center",
    "series a", "series b", "seed round", "venture capital", "y combinator", "general catalyst", "sequoia capital",
    "andreessen horowitz", "google ventures", "first round", "khosla ventures", "founders fund", "lightspeed venture",
}
ATS_TOKEN_RE = re.compile(r"(?:boards(?:-api)?\.greenhouse\.io/(?:v1/boards/|embed/job_board\?for=)?|job-boards\.greenhouse\.io/|jobs\.lever\.co/|api\.lever\.co/v0/postings/|jobs\.ashbyhq\.com/|api\.ashbyhq\.com/posting-api/job-board/|apply\.workable\.com/|jobs\.workable\.com/)([A-Za-z0-9\-_\.]{2,60})", re.I)
ATS_RE = re.compile(r"(boards\.greenhouse\.io|job-boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com|apply\.workable\.com|jobs\.workable\.com|\.recruitee\.com|jobs\.personio|\.bamboohr\.com|wellfound\.com/company|workatastartup\.com/companies|jobs\.polymer\.co|\.breezy\.hr|\.rippling-ats\.com|ats\.rippling\.com|dover\.com/jobs|app\.dover\.io|jobs\.gusto\.com|\.teamtailor\.com|\.join\.com|homerun\.co|\.pinpointhq\.com|\.applytojob\.com|notion\.site)", re.I)
INTERN_RE = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b|\bworking student\b|\bwerkstudent\b|\bstagiaire\b|\bpraktikum\b", re.I)


def _abs(base: str, href: str) -> str | None:
    try:
        u = urljoin(base, href.strip())
    except Exception:
        return None
    if not u.startswith("http"):
        return None
    return u.split("#")[0]


def _social(href: str) -> tuple[str, str] | None:
    h = href.lower()
    m = re.search(r"linkedin\.com/in/([\w\-%\.]+)", h)
    if m:
        return "linkedin", f"https://www.linkedin.com/in/{m.group(1).strip('/')}"
    m = re.search(r"linkedin\.com/company/([\w\-%\.]+)", h)
    if m:
        return "linkedin_company", f"https://www.linkedin.com/company/{m.group(1).strip('/')}"
    m = re.search(r"(?:twitter|x)\.com/([A-Za-z0-9_]{2,15})/?$", h)
    if m and m.group(1).lower() not in {"share", "intent", "home", "search", "i", "hashtag"}:
        return "twitter", f"https://x.com/{m.group(1)}"
    m = re.search(r"github\.com/([A-Za-z0-9\-]{2,39})/?(?:[A-Za-z0-9\-_\.]+/?)?$", h)
    if m and m.group(1).lower() not in {"features", "topics", "about", "pricing", "login", "join", "orgs", "sponsors", "marketplace", "apps", "settings", "explore", "collections", "events", "trending"}:
        return "github", m.group(1)
    return None


COMMON_WORDS = {
    "the", "a", "an", "and", "or", "of", "for", "to", "in", "on", "at", "by", "with", "from", "our", "your", "my", "we", "you",
    "home", "about", "team", "contact", "blog", "news", "pricing", "product", "products", "solutions", "solution", "platform",
    "system", "systems", "tools", "tool", "calendar", "popular", "workspace", "operating", "layer", "people", "quotes",
    "mystery", "original", "sim", "pick", "staff", "new", "get", "started", "learn", "more", "read", "sign", "log", "login",
    "book", "demo", "request", "free", "trial", "open", "positions", "join", "view", "all", "rights", "reserved", "privacy",
    "terms", "policy", "service", "services", "cookie", "cookies", "support", "help", "docs", "documentation", "api", "sdk",
    "app", "apps", "mobile", "web", "cloud", "data", "ai", "ml", "machine", "learning", "artificial", "intelligence",
    "software", "hardware", "engineering", "engineer", "design", "designer", "marketing", "sales", "growth", "security",
    "enterprise", "business", "company", "customers", "customer", "success", "stories", "story", "case", "studies", "study",
    "careers", "jobs", "hiring", "press", "media", "kit", "partners", "partner", "investors", "investor", "backed", "trusted",
    "built", "building", "build", "powered", "faster", "better", "smarter", "simple", "easy", "fast", "secure", "scale",
    "real", "time", "meeting", "minutes", "generator", "contract", "review", "good", "morning", "afternoon", "evening",
    "ask", "chat", "search", "find", "discover", "explore", "upload", "download", "install", "start", "stop", "run", "deploy",
    "integrations", "integration", "features", "feature", "benefits", "use", "cases", "resources", "community", "events",
    "webinar", "white", "paper", "guide", "report", "update", "updates", "changelog", "roadmap", "status", "health", "care",
    "medical", "clinical", "finance", "financial", "trades", "front", "office", "back", "general", "manager", "director",
    "chief", "officer", "founder", "founders", "founding", "lead", "head", "senior", "junior", "intern", "member", "advisor",
    "board", "university", "college", "school", "institute", "labs", "lab", "research", "science", "technology", "tech",
    "global", "international", "national", "united", "states", "america", "american", "europe", "european", "north", "south",
    "east", "west", "central", "san", "francisco", "york", "los", "angeles", "silicon", "valley", "bay", "area", "remote",
    "world", "worldwide", "today", "tomorrow", "yesterday", "week", "month", "year", "day", "night", "first", "last", "next",
    "previous", "one", "two", "three", "zero", "best", "top", "big", "small", "little", "great", "good", "bad", "high", "low",
    "no", "yes", "not", "only", "every", "any", "some", "most", "many", "much", "very", "just", "also", "even", "still",
    "frequently", "asked", "questions", "faq", "overview", "introduction", "summary", "conclusion", "example", "examples",
    "coming", "soon", "beta", "alpha", "early", "access", "waitlist", "newsletter", "subscribe", "follow", "share", "like",
    "copyright", "inc", "llc", "ltd", "gmbh", "corp", "co", "powered", "made", "love", "hidden", "kept", "she", "he", "they",
    "it", "this", "that", "these", "those", "what", "who", "how", "why", "when", "where", "which", "whom", "whose",
    "spotify", "google", "amazon", "microsoft", "apple", "meta", "facebook", "netflix", "openai", "anthropic", "nvidia",
    "linkedin", "twitter", "github", "youtube", "instagram", "tiktok", "slack", "discord", "notion", "figma", "stripe",
    "automation", "academy", "layout", "page", "pages", "size", "enterprise", "startup", "startups", "teams", "compare",
    "questionnaire", "formulas", "number", "body", "review", "pricing", "plans", "plan", "basic", "pro", "premium",
    "standard", "custom", "monthly", "annual", "yearly", "forever", "unlimited", "limited", "advanced", "essential",
    "overview", "dashboard", "settings", "account", "profile", "billing", "invoice", "workflow", "workflows", "pipeline",
    "model", "models", "agent", "agents", "assistant", "copilot", "chatbot", "engine", "framework", "library", "studio",
    "editor", "builder", "manager", "tracker", "monitor", "analytics", "insights", "reports", "metrics", "score",
    "calculator", "simulator", "generator", "converter", "scanner", "detector", "checker", "validator", "optimizer",
    "talent", "fee", "fees", "setup", "grow", "therapy", "associate", "specialist", "administration", "admin", "coordinator",
    "executive", "representative", "consultant", "contractor", "freelance", "volunteer", "ambassador", "evangelist", "by",
    "talk", "speak", "call", "schedule", "meet", "watch", "listen", "try", "buy", "order", "shop", "store", "cart", "checkout",
    "payment", "payments", "pay", "price", "prices", "cost", "costs", "budget", "revenue", "profit", "growth", "funding",
    "raised", "raise", "round", "seed", "series", "venture", "capital", "fund", "funds", "equity", "shares", "stock", "market",
    "markets", "trading", "trade", "trader", "traders", "exchange", "bank", "banking", "credit", "debit", "loan", "loans",
    "insurance", "tax", "taxes", "accounting", "payroll", "invoices", "expenses", "wealth", "asset", "assets", "portfolio",
    "scale", "clipboard", "central", "legal", "compliance", "audit", "risk", "safety", "quality", "performance", "speed",
    "latency", "uptime", "reliability", "availability", "backup", "recovery", "storage", "database", "server", "servers",
    "network", "networks", "internet", "online", "offline", "digital", "virtual", "physical", "hybrid", "onsite", "office",
    "remote", "location", "locations", "address", "phone", "email", "message", "messages", "inbox", "notification",
    "notifications", "alert", "alerts", "reminder", "reminders", "task", "tasks", "project", "projects", "program", "programs",
    "course", "courses", "class", "classes", "lesson", "lessons", "training", "tutorial", "tutorials", "certification",
    "certified", "verified", "approved", "pending", "active", "inactive", "enabled", "disabled", "public", "private",
    "internal", "external", "primary", "secondary", "default", "optional", "required", "recommended", "popular", "featured",
    "latest", "recent", "upcoming", "past", "future", "current", "legacy", "modern", "classic", "traditional", "innovative",
    "creative", "strategic", "tactical", "operational", "technical", "scientific", "academic", "professional", "personal",
    "individual", "family", "friends", "social", "community", "society", "culture", "values", "mission", "vision", "purpose",
    "goal", "goals", "objective", "objectives", "strategy", "strategies", "plan", "planning", "execution", "delivery",
    "launch", "release", "version", "edition", "generation", "level", "tier", "grade", "rank", "ranking", "rating", "ratings",
    "reviews", "testimonial", "testimonials", "quote", "feedback", "survey", "poll", "vote", "voting", "election",
    "patient", "patients", "doctor", "doctors", "nurse", "nurses", "clinic", "clinics", "hospital", "pharmacy", "drug", "drugs",
    "treatment", "diagnosis", "wellness", "fitness", "nutrition", "diet", "sleep", "mental", "behavioral", "cognitive",
    "robot", "robots", "drone", "drones", "vehicle", "vehicles", "car", "cars", "truck", "trucks", "fleet", "delivery",
    "shipping", "logistics", "supply", "chain", "warehouse", "inventory", "manufacturing", "factory", "production", "energy",
    "solar", "wind", "battery", "batteries", "grid", "power", "electric", "carbon", "climate", "sustainability", "green",
    "water", "food", "farm", "farming", "agriculture", "crop", "crops", "kitchen", "restaurant", "hotel", "travel", "trip",
    "flight", "flights", "booking", "reservation", "ticket", "tickets", "event", "conference", "summit", "meetup", "hackathon",
    "developer", "developers", "engineers", "designers", "founders", "operators", "creators", "makers", "builders", "leaders",
    "leadership", "management", "board", "advisors", "mentors", "experts", "specialists", "professionals", "students",
    "graduates", "alumni", "interns", "candidates", "applicants", "employees", "employers", "clients", "users", "members",
    "subscribers", "visitors", "guests", "hosts", "owners", "tenants", "landlords", "buyers", "sellers", "vendors", "suppliers",
    "faster", "quicker", "cheaper", "safer", "stronger", "smarter", "easier", "simpler", "cleaner", "greener", "brighter",
    "welcome", "thanks", "thank", "sorry", "please", "hello", "goodbye", "congratulations", "introducing", "announcing",
    "presenting", "meet", "say", "see", "look", "think", "know", "want", "need", "make", "take", "give", "keep", "let", "put",
    "turn", "bring", "move", "work", "works", "working", "play", "live", "life", "lives", "living", "grow", "growing", "ship",
    "shipped", "shipping", "code", "coding", "test", "testing", "debug", "fix", "bug", "bugs", "issue", "issues", "error",
    "errors", "warning", "warnings", "log", "logs", "trace", "traces", "span", "metric", "event", "events", "stream", "streams",
    "queue", "queues", "job", "jobs", "worker", "workers", "cluster", "clusters", "node", "nodes", "pod", "pods", "container",
    "containers", "image", "images", "video", "videos", "audio", "voice", "speech", "text", "texts", "document", "documents",
    "file", "files", "folder", "folders", "sheet", "sheets", "slide", "slides", "note", "notes", "form", "forms", "field",
    "fields", "table", "tables", "row", "rows", "column", "columns", "cell", "cells", "chart", "charts", "graph", "graphs",
    "map", "maps", "list", "lists", "item", "items", "card", "cards", "tab", "tabs", "menu", "menus", "button", "buttons",
    "link", "links", "icon", "icons", "logo", "logos", "brand", "brands", "theme", "themes", "color", "colors", "font", "fonts",
    "india", "china", "europe", "asia", "africa", "canada", "australia", "japan", "germany", "france", "spain", "italy",
    "london", "berlin", "paris", "boston", "austin", "seattle", "chicago", "denver", "miami", "atlanta", "toronto", "dublin",
}
NAME_WORD_RE = re.compile(r"^[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’\-\.]+(?:[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+)?$|^(?:de|van|von|der|den|da|di|le|la|du|del|bin|al)$")


def _clean_name(s: str) -> str | None:
    s = re.sub(r"\s+", " ", s or "").strip(" ,.-|•·")
    s = re.sub(r"^(Dr|Prof|Mr|Mrs|Ms|By|With|From|Meet)\.?\s+", "", s)
    s = re.sub(r",?\s+(PhD|MD|Ph\.D\.|MBA|CFA|Jr\.?|Sr\.?)$", "", s, flags=re.I)
    if not (4 <= len(s) <= 40):
        return None
    if s.lower() in STOP_NAMES:
        return None
    words = s.split(" ")
    if not (2 <= len(words) <= 3):
        return None
    if not all(NAME_WORD_RE.match(w) for w in words):
        return None
    if any(w.lower().strip(".'’") in COMMON_WORDS for w in words):
        return None
    if ROLE_RE.search(s) and not re.search(r"\b(Lead|Staff|Partner|Chief|Data|Product|Growth|People|Platform)\b", s):
        return None
    if ROLE_RE.fullmatch(words[0]) or ROLE_RE.fullmatch(words[-1]):
        return None
    return s


EXTERNAL_RE = re.compile(r"\b(?:at|@|formerly|previously|former)\s+[A-Z]|\bex-\s*[A-Z]|,\s*[A-Z][\w&\.]+(?:\s+[A-Z][\w&\.]+)?$|\b(advisor|investor|board member|angel|customer|client|user|partner at|professor|testimonial)\b", re.I)


def _trailing_org(title: str) -> str | None:
    """'Co-founder & CEO Keycard' -> 'Keycard'; 'Head of Algo' -> None; 'Director of Customer Assurance' -> None."""
    t = re.sub(r"\(.*?\)", "", title).strip(" ,")
    last = None
    for m in list(ROLE_RE.finditer(t)) + list(WEAK_ROLE_RE.finditer(t)):
        if last is None or m.end() > last:
            last = m.end()
    if last is None:
        return None
    rest = t[last:].strip(" ,")
    if not rest or re.match(r"^(of|for|at|@|and|&|to|in|on)\b", rest, re.I):
        return None
    toks = rest.split()
    if 1 <= len(toks) <= 2 and all(re.match(r"^[A-Z][\w&\.\-]*$", x) for x in toks):
        return " ".join(toks)
    return None


def is_external(title: str | None, company_hint: str | None) -> bool:
    if not title:
        return False
    ext = bool(EXTERNAL_RE.search(title))
    org = None
    m_org = re.search(r",\s*([A-Z][\w&\.]+(?:\s+[A-Z][\w&\.]+)?)$|\b(?:at|@)\s+([A-Z][\w&\.]+)", title)
    if m_org:
        org = m_org.group(1) or m_org.group(2)
    else:
        org = _trailing_org(title)
        if org:
            ext = True
    if ext and org and company_hint:
        o = re.sub(r"[^a-z0-9]", "", org.lower())
        if o and (o in company_hint or company_hint in o):
            return False
    if ext and not org and re.search(r"\b(co-?founder|ceo|cto|coo|founding|head of|vp|director)\b", title, re.I):
        return False
    return ext


def _jsonld_people(soup: BeautifulSoup, url: str, hint: str | None = None) -> list[dict]:
    out = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        stack = [data]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack.extend(x)
            elif isinstance(x, dict):
                t = x.get("@type")
                if t == "Person" or (isinstance(t, list) and "Person" in t):
                    n = _clean_name(x.get("name", ""))
                    if n:
                        jt = x.get("jobTitle") if isinstance(x.get("jobTitle"), str) else None
                        ext = is_external(jt, hint)
                        out.append({"name": n, "title": jt, "source": "website_mention" if ext else "website_jsonld", "source_url": url, "external": ext,
                                    "linkedin": next((u for u in (x.get("sameAs") or []) if isinstance(u, str) and "linkedin.com/in" in u), None)})
                for v in x.values():
                    if isinstance(v, (dict, list)):
                        stack.append(v)
    return out


def _block_people(soup: BeautifulSoup, url: str, company_hint: str | None = None) -> list[dict]:
    """Find small blocks that contain a name-like heading plus a role keyword."""
    out = []
    seen = set()
    for el in soup.find_all(["li", "article", "div", "section", "figure", "a"]):
        if not isinstance(el, Tag):
            continue
        text = el.get_text(" ", strip=True)
        if not text or len(text) > 400 or len(text.split()) > 60:
            continue
        if not ROLE_RE.search(text) and not WEAK_ROLE_RE.search(text):
            continue
        # candidate name: heading / strong / first short line
        cands = []
        for h in el.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "p", "span", "div"]):
            t = h.get_text(" ", strip=True)
            if 3 <= len(t) <= 40:
                cands.append(t)
        for c in cands:
            n = _clean_name(c)
            if not n:
                continue
            # title: text after the name within the block
            idx = text.find(c)
            rest = text[idx + len(c):] if idx >= 0 else ""
            rest = re.sub(r"https?://\S+|\b(LinkedIn|Twitter|GitHub|Email|X)\b(?=\s|$)", " ", rest)
            rest = re.sub(r"\s+", " ", rest).strip(" ,|-–•·:")
            title = None
            m = ROLE_RE.search(rest)
            if m and m.start() <= 30:
                title = rest[: m.end() + 45]
            else:
                m = WEAK_ROLE_RE.search(rest)
                if m and m.start() <= 12 and len(rest) <= 60:
                    title = rest[: m.end() + 30]
            if title:
                title = re.split(r"(?<=[a-z])\.\s|\s[|•·]\s", title)[0]
                title = SENTENCE_CUT_RE.split(title)[0]
                title = re.sub(r"\s+", " ", title).strip(" ,.-|")[:80]
            if not title or len(title) < 3 or title.lower() in {"sr", "sr.", "senior", "staff", "lead", "principal"}:
                continue
            if re.search(r"›|»|→|\b(talk to|learn more|sign up|get started|read more|book a|contact us|view all|see all|apply now)\b", title, re.I):
                continue
            links = {}
            for a in el.find_all("a", href=True):
                s = _social(a["href"])
                if s and s[0] in ("linkedin", "twitter", "github"):
                    links.setdefault(s[0], s[1])
            key = n.lower()
            if key in seen:
                continue
            seen.add(key)
            ext = is_external(title, company_hint)
            out.append({"name": n, "title": title, "source": "website_mention" if ext else "website", "source_url": url, "external": ext, **links})
            if len(out) > 120:
                return out
    return out


def _prio(u: str) -> int:
    l = u.lower()
    if re.search(r"team|people|founders|leadership|who-we-are", l): return 0
    if re.search(r"about|company|our-story", l): return 1
    if re.search(r"career|job|join|hiring|work-with-us", l): return 2
    return 3


def parse_page(html: str, url: str, base_dom: str, hint: str | None, want_links: bool = False,
               expect_name: str | None = None) -> dict:
    """CPU-heavy part of the crawl. Pure function so it can run in a worker process."""
    out = {"emails": [], "people": [], "github_org": None, "linkedin_company": None, "ats": [], "fund_domains": [],
           "has_internship": False, "links": [], "name_ok": True}
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text(" ")
    if expect_name:
        from ..util import ascii_fold
        slug = re.sub(r"[^a-z0-9]", "", ascii_fold(expect_name).lower())
        first = re.sub(r"[^a-z0-9]", "", ascii_fold(expect_name.split()[0]).lower())
        page = re.sub(r"[^a-z0-9]", "", ascii_fold(text).lower()) + re.sub(r"[^a-z0-9]", "", html.lower())
        if slug not in page and not (len(first) >= 5 and first in page):
            out["name_ok"] = False
            return out
    emails = EMAIL_RE.findall(html)
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.lower().startswith("mailto:"):
            emails.append(href[7:].split("?")[0])
        sc = _social(href)
        if sc:
            if sc[0] == "github" and not out["github_org"]:
                out["github_org"] = sc[1]
            elif sc[0] == "linkedin_company" and not out["linkedin_company"]:
                out["linkedin_company"] = sc[1]
        if ATS_RE.search(href):
            u = _abs(url, href)
            if u and u not in out["ats"]:
                out["ats"].append(u)
        if href.startswith("http"):
            d = domain_of(href)
            if d and d != base_dom and looks_like_fund(d) and d not in out["fund_domains"]:
                out["fund_domains"].append(d)
        if want_links and (TEAM_LINK_RE.search(href) or TEAM_LINK_RE.search(a.get_text(" ", strip=True) or "")):
            u = _abs(url, href)
            if u and (domain_of(u) == base_dom or ATS_RE.search(u)) and not u.lower().endswith((".pdf", ".png", ".jpg")):
                if u not in out["links"]:
                    out["links"].append(u)
    for m in ATS_TOKEN_RE.finditer(html):
        u = "https://" + m.group(0).replace("boards-api.greenhouse.io/v1/boards/", "boards.greenhouse.io/").replace("embed/job_board?for=", "").replace("api.lever.co/v0/postings/", "jobs.lever.co/").replace("api.ashbyhq.com/posting-api/job-board/", "jobs.ashbyhq.com/")
        u = u.rstrip(".").split("?")[0]
        if u not in out["ats"]:
            out["ats"].append(u)
    out["emails"] = emails
    out["people"] = _jsonld_people(soup, url, hint) + _block_people(soup, url, hint)
    out["has_internship"] = bool(INTERN_RE.search(text))
    return out


_POOL = None


def _pool():
    global _POOL
    if _POOL is None:
        import os
        from concurrent.futures import ProcessPoolExecutor
        n = settings.parse_processes or max(2, (os.cpu_count() or 4) - 2)
        _POOL = ProcessPoolExecutor(max_workers=n)
    return _POOL


def shutdown_pool():
    global _POOL
    if _POOL is not None:
        _POOL.shutdown(wait=False, cancel_futures=True)
        _POOL = None


async def _parse(*args) -> dict:
    import asyncio
    from concurrent.futures.process import BrokenProcessPool
    try:
        return await asyncio.get_running_loop().run_in_executor(_pool(), parse_page, *args)
    except BrokenProcessPool:
        return parse_page(*args)


async def crawl(f: Fetcher, website: str, expect_name: str | None = None) -> dict:
    """Return dict(emails, people, github_org, ats, careers_urls, linkedin_company, has_internship, fund_domains, pages)."""
    res = {"fund_domains": set(), "emails": [], "people": [], "github_org": None, "ats": [], "careers_urls": [],
           "linkedin_company": None, "has_internship": False, "pages": 0, "ok": False}
    if not website.startswith("http"):
        website = "https://" + website
    base_dom = domain_of(website)
    hint = re.sub(r"[^a-z0-9]", "", (base_dom or "").split(".")[0].lower()) or None
    home = await f.get_text(website)
    if home is None and website.startswith("https://"):
        home = await f.get_text("http://" + website[8:])
    if home is None:
        return res
    emails, people = [], []

    def merge(r: dict):
        emails.extend(r["emails"])
        people.extend(r["people"])
        res["github_org"] = res["github_org"] or r["github_org"]
        res["linkedin_company"] = res["linkedin_company"] or r["linkedin_company"]
        for u in r["ats"]:
            if u not in res["ats"]:
                res["ats"].append(u)
        res["fund_domains"].update(r["fund_domains"])
        res["has_internship"] = res["has_internship"] or r["has_internship"]

    r = await _parse(home, website, base_dom, hint, True, expect_name)
    if not r["name_ok"]:
        res["reason"] = "domain_mismatch"
        return res
    res["ok"] = True
    res["pages"] = 1
    merge(r)
    seen = {website.rstrip("/")}
    to_visit = []
    for u in r["links"] + [website.rstrip("/") + p for p in TEAM_PATHS]:
        if u.rstrip("/") not in seen:
            seen.add(u.rstrip("/"))
            to_visit.append(u)
    to_visit.sort(key=_prio)
    budget = settings.max_pages_per_site - 1
    visited = 0
    for u in to_visit:
        if visited >= budget:
            break
        html = await f.get_text(u)
        if not html:
            continue
        visited += 1
        merge(await _parse(html, u, base_dom, hint, False, None))
        if re.search(r"career|job|join|hiring", u, re.I):
            res["careers_urls"].append(u)
    res["pages"] += visited
    res["emails"] = clean_emails(emails)
    dd = {}
    for p in people:
        k = p["name"].lower()
        if k not in dd:
            dd[k] = p
        else:
            for kk, vv in p.items():
                if vv and not dd[k].get(kk):
                    dd[k][kk] = vv
    res["people"] = list(dd.values())
    return res
