"""Small shared helpers: domains, regions, names, emails, money."""
from __future__ import annotations

import re
from urllib.parse import urlparse

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
NAME_RE = re.compile(r"^[A-Z][a-zA-Z'\-\.]+(?: [A-Z][a-zA-Z'\-\.]+){1,2}$")

GENERIC_LOCALPARTS = {
    "info", "hello", "hi", "hey", "contact", "team", "jobs", "careers", "career", "join", "joinus", "hiring",
    "recruiting", "recruitment", "talent", "people", "work", "support", "help", "press", "media", "sales",
    "founders", "admin", "office", "mail", "email", "general", "partnerships", "partners", "security",
    "privacy", "legal", "billing", "feedback", "enquiries", "inquiries", "hr", "apply", "applications", "humans",
    "welcome", "us", "we", "ask", "marketing", "business", "ops", "dev", "developers", "engineering", "accounts",
}
JUNK_EMAIL_DOMAINS = {
    "example.com", "email.com", "domain.com", "sentry.io", "wixpress.com", "yourcompany.com", "company.com",
    "sentry-next.wixpress.com", "mysite.com", "test.com", "acme.com", "acmeinc.com", "acme.io", "acme.co", "llama.com", "company.io", "startup.com", "yourstartup.com", "2x.png", "3x.png", "schema.org",
}
MEDIA_DOMAINS = {
    "techcrunch.com", "eu-startups.com", "tech.eu", "sifted.eu", "news.crunchbase.com", "crunchbase.com",
    "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "medium.com",
    "google.com", "news.google.com", "apple.com", "wikipedia.org", "reuters.com", "bloomberg.com", "forbes.com",
    "businesswire.com", "prnewswire.com", "globenewswire.com", "venturebeat.com", "wsj.com", "ft.com",
    "ycombinator.com", "github.com", "t.co", "bit.ly", "substack.com", "pitchbook.com", "dealroom.co",
    "angel.co", "wellfound.com", "producthunt.com", "tiktok.com", "threads.net", "wordpress.com", "wp.com",
    "gravatar.com", "amazon.com", "aws.amazon.com", "microsoft.com", "notion.so", "docsend.com", "calendly.com",
    "typeform.com", "mailchimp.com", "hubspot.com", "lu.ma", "eventbrite.com", "spotify.com", "discord.gg",
    "discord.com", "slack.com", "telegram.org", "t.me", "whatsapp.com", "reddit.com", "sec.gov", "nasdaq.com",
    "nytimes.com", "theinformation.com", "axios.com", "cnbc.com", "theverge.com", "wired.com", "bbc.com",
    "bbc.co.uk", "theguardian.com", "handelsblatt.com", "lesechos.fr", "maddyness.com", "startupticker.ch",
    "siliconcanals.com", "thenextweb.com", "techfundingnews.com", "finsmes.com", "vcnewsdaily.com",
}

EU_COUNTRIES = {
    "austria", "belgium", "bulgaria", "croatia", "cyprus", "czech republic", "czechia", "denmark", "estonia",
    "finland", "france", "germany", "greece", "hungary", "ireland", "italy", "latvia", "lithuania", "luxembourg",
    "malta", "netherlands", "the netherlands", "poland", "portugal", "romania", "slovakia", "slovenia", "spain",
    "sweden", "switzerland", "norway", "iceland",
}
EU_CITIES = {
    "berlin", "munich", "hamburg", "frankfurt", "cologne", "paris", "lyon", "amsterdam", "rotterdam", "utrecht",
    "eindhoven", "stockholm", "gothenburg", "copenhagen", "aarhus", "helsinki", "oslo", "dublin", "madrid",
    "barcelona", "valencia", "lisbon", "porto", "milan", "rome", "turin", "vienna", "zurich", "zürich", "geneva",
    "lausanne", "brussels", "antwerp", "ghent", "warsaw", "krakow", "kraków", "prague", "budapest", "tallinn",
    "riga", "vilnius", "bucharest", "sofia", "athens", "luxembourg", "ljubljana", "zagreb", "malmö", "malmo",
    "tampere", "bergen", "düsseldorf", "dusseldorf", "stuttgart", "leipzig", "lille", "toulouse", "nantes",
    "bordeaux", "marseille", "sevilla", "seville", "bilbao", "basel", "bern",
}
UK_CITIES = {"london", "manchester", "cambridge", "oxford", "edinburgh", "bristol", "glasgow", "leeds", "birmingham", "uk", "united kingdom", "england", "scotland", "wales", "u.k."}
US_STATES = {
    "al", "ak", "az", "ar", "ca", "co", "ct", "de", "fl", "ga", "hi", "id", "il", "in", "ia", "ks", "ky", "la", "me",
    "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa",
    "ri", "sc", "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy", "dc",
}
US_CITIES = {
    "san francisco", "sf", "new york", "nyc", "new york city", "brooklyn", "los angeles", "la", "seattle", "austin",
    "boston", "chicago", "denver", "boulder", "miami", "atlanta", "palo alto", "mountain view", "menlo park",
    "san jose", "sunnyvale", "oakland", "berkeley", "redwood city", "san mateo", "santa monica", "san diego",
    "portland", "salt lake city", "philadelphia", "pittsburgh", "washington", "washington dc", "dallas", "houston",
    "phoenix", "minneapolis", "nashville", "raleigh", "durham", "ann arbor", "cambridge, ma", "bay area",
    "silicon valley", "usa", "united states", "u.s.", "us", "america",
}
EU_TLDS = {"de", "fr", "nl", "se", "dk", "fi", "no", "es", "it", "pt", "at", "ch", "be", "pl", "cz", "ie", "ee", "lv", "lt", "hu", "ro", "eu"}


def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return None
    host = host.split("@")[-1].split(":")[0]
    labels = host.split(".")
    strip = {"www", "careers", "career", "jobs", "job", "hire", "hiring", "apply", "join", "about", "team", "home", "en", "us", "de", "fr", "app", "web", "go", "get", "try", "boards", "www2", "m", "landing", "site", "info"}
    while len(labels) > 2 and labels[0] in strip and not (len(labels) == 3 and labels[-2] in {"co", "com", "org", "ac", "gov", "net"}):
        labels = labels[1:]
    host = ".".join(labels)
    if not host or "." not in host:
        return None
    return host


def is_media_domain(dom: str) -> bool:
    dom = dom.lower()
    return any(dom == m or dom.endswith("." + m) for m in MEDIA_DOMAINS)


def detect_region(text: str | None, domain: str | None = None) -> str | None:
    """Return 'US', 'EU', 'UK', 'REMOTE' or None from a free-text location."""
    if not text and not domain:
        return None
    t = (text or "").lower()
    tokens = [x.strip(" .,;()[]") for x in re.split(r"[|/;,\n]+|\s-\s", t)]
    tokset = set(tokens)
    words = set(re.findall(r"[a-z\.]+", t))
    if any(c in t for c in EU_COUNTRIES) or tokset & EU_CITIES or words & {"europe", "eu", "emea"}:
        return "EU"
    if tokset & UK_CITIES or words & {"uk", "u.k.", "london", "england", "britain"}:
        return "UK"
    if tokset & US_CITIES or words & US_CITIES or words & {"usa", "us", "u.s.", "america"}:
        return "US"
    # "Austin, TX" style
    if re.search(r"\b[a-z\s\.]+,\s*(" + "|".join(US_STATES) + r")\b", t):
        return "US"
    if "remote" in t or "anywhere" in t or "worldwide" in t:
        return "REMOTE"
    if domain:
        tld = domain.rsplit(".", 1)[-1]
        if tld in EU_TLDS:
            return "EU"
        if tld in {"uk", "co.uk", "ac.uk"} or domain.endswith(".co.uk"):
            return "UK"
    return None


def parse_money(amount: str, unit: str | None, currency: str | None = None) -> int | None:
    try:
        n = float(amount.replace(",", ""))
    except ValueError:
        return None
    u = (unit or "").lower()
    if u.startswith("b"):
        n *= 1e9
    elif u.startswith("m"):
        n *= 1e6
    elif u.startswith("k") or u.startswith("thousand"):
        n *= 1e3
    cur = (currency or "$").strip()
    if cur in ("€", "eur", "EUR"):
        n *= 1.08
    elif cur in ("£", "gbp", "GBP"):
        n *= 1.27
    elif cur.lower() in ("chf",):
        n *= 1.12
    elif cur.lower() in ("sek", "nok", "dkk"):
        n *= 0.095
    return int(n)


GENERIC_TOKENS = GENERIC_LOCALPARTS | {
    "intern", "interns", "internship", "internships", "applicant", "applicants", "application", "applications", "apply",
    "recruit", "recruiter", "recruiters", "recruiting", "recruitment", "career", "careers", "job", "jobs", "hiring", "hire",
    "talent", "talents", "hr", "employment", "employ", "service", "services", "office", "team", "contact", "hello", "info",
    "support", "press", "sales", "partner", "partners", "partnership", "partnerships", "invest", "investor", "investors",
    "founders", "admin", "legal", "privacy", "security", "billing", "help", "enquiries", "enquiry", "inquiries", "inquiry",
    "welcome", "work", "people", "join", "cancel", "unsubscribe", "abuse", "postmaster", "webmaster", "hostmaster",
    "feedback", "order", "orders", "return", "returns", "refund", "refunds", "dmca", "noc", "notification", "notifications",
    "alert", "alerts", "system", "robot", "bot", "mailer", "daemon", "account", "accounts", "payment", "payments", "invoice",
    "invoices", "receipt", "receipts", "shop", "store", "news", "update", "updates", "community", "event", "events", "demo",
    "trial", "signup", "login", "verify", "auth", "dev", "api", "data", "research", "lab", "labs", "studio", "design",
    "product", "marketing", "growth", "ops", "engineering", "noreply", "no", "reply", "donotreply", "newsletter", "email",
    "mail", "ihre", "your", "name", "firstname", "lastname", "example", "test", "mustermann", "user", "username", "contactus",
    "getintouch", "letstalk", "startup", "company", "business", "general", "office", "it", "tech", "technology", "ai",
    "customer", "customers", "success", "cs", "client", "clients", "onboarding", "ventures", "capital", "fund", "pr", "media",
    "editor", "editorial", "outreach", "partnership", "advertising", "ads", "sponsor", "sponsors", "affiliates", "jobsearch", "hiringteam", "recruitingteam", "work", "working", "workwithus", "joinus", "careers",
}


def classify_email(email: str) -> str:
    local = email.split("@")[0].lower()
    base = local.split("+")[0]
    tokens = [t for t in re.split("[^a-z]+", base) if t]
    if not tokens:
        return "generic"
    if any(t in GENERIC_TOKENS for t in tokens):
        return "generic"
    if any(m in base for m in ("recruit", "hiring", "career", "mailbox", "intern", "applic", "jobs", "talent", "workat", "joinus", "contact")):
        return "generic"
    if email.split("@")[1] in ("ycombinator.com", "workatastartup.com"):
        return "generic"
    if base.startswith(("no", "do")) and "reply" in base:
        return "generic"
    return "personal"


def clean_emails(raw: list[str], domain: str | None = None, same_domain_only: bool = False) -> list[str]:
    out = []
    seen = set()
    for e in raw:
        e = e.strip().strip(".").lower()
        if not EMAIL_RE.fullmatch(e):
            continue
        dom = e.split("@")[1]
        if dom in JUNK_EMAIL_DOMAINS or dom.endswith((".png", ".jpg", ".svg", ".gif", ".webp", ".js", ".css")):
            continue
        if re.search(r"\d{4,}@|^[a-f0-9]{16,}@|^u00", e):
            continue
        if e.split("@")[0] in {"directly", "me", "at", "email", "emailme", "reach", "write", "ping", "mail", "name", "firstname", "first", "you", "your", "user", "username", "someone", "yourname", "firstname.lastname"}:
            continue
        if any(x in e for x in ("sentry", "wixpress", "@2x", "@3x", "example", "yourdomain", "your-domain", "placeholder", "mozilla", "w3.org", "schema")):
            continue
        if same_domain_only and domain and not (dom == domain or dom.endswith("." + domain)):
            continue
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def split_name(name: str) -> tuple[str, str]:
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    parts = [p for p in parts if not re.fullmatch(r"(Dr|Mr|Mrs|Ms|Prof|PhD|MD|Jr|Sr|II|III)\.?", p, re.I)]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[-1]


def ascii_fold(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize_company_name(name: str) -> str:
    n = re.sub(r"\s*\((.*?)\)\s*", " ", name)
    n = re.sub(r"\b(Inc|Inc\.|LLC|Ltd|Ltd\.|GmbH|AG|SAS|BV|B\.V\.|Limited|Corp|Corporation|Co\.|S\.A\.|SA|AB|Oy|ApS|PBC)\b\.?", "", n)
    n = re.sub(r"\s+", " ", n).strip(" ,.-|")
    return n


FUND_HINT_RE = re.compile(r"(vc|venture|capital|fund|invest|angel|seed|accelerat|partners)", re.I)
BIG_DOMAINS = {
    "google.com", "microsoft.com", "apple.com", "amazon.com", "meta.com", "facebook.com", "openai.com", "anthropic.com",
    "nvidia.com", "salesforce.com", "oracle.com", "ibm.com", "intel.com", "stripe.com", "shopify.com", "uber.com",
    "airbnb.com", "netflix.com", "spotify.com", "databricks.com", "snowflake.com", "datadoghq.com", "cloudflare.com",
    "atlassian.com", "figma.com", "notion.so", "canva.com", "revolut.com", "klarna.com", "n26.com", "monzo.com",
    "wise.com", "deliveroo.com", "zalando.com", "booking.com", "adyen.com", "coinbase.com", "robinhood.com",
    "doordash.com", "instacart.com", "lyft.com", "pinterest.com", "snap.com", "dropbox.com", "slack.com", "zoom.us",
    "twilio.com", "gitlab.com", "hashicorp.com", "mongodb.com", "elastic.co", "okta.com", "palantir.com", "spacex.com",
    "tesla.com", "rivian.com", "deel.com", "rippling.com", "gusto.com", "brex.com", "ramp.com", "plaid.com", "chime.com",
    "mistral.ai", "huggingface.co", "scale.com", "vercel.com", "supabase.com", "linear.app", "miro.com", "personio.com",
    "celonis.com", "uipath.com", "spotify.com", "bolt.eu", "getir.com", "glovoapp.com", "blablacar.com", "doctolib.fr",
    "qonto.com", "backmarket.com", "contentsquare.com", "mirakl.com", "alan.com", "pennylane.com", "trade-republic.com",
    "traderepublic.com", "flixbus.com", "gorillas.io", "sumup.com", "checkout.com", "gocardless.com", "truelayer.com",
}


def looks_like_fund(domain: str) -> bool:
    """Heuristic: is this domain an investor / accelerator site?"""
    if not domain or is_media_domain(domain):
        return False
    label = domain.split(".")[0]
    tld = domain.rsplit(".", 1)[-1]
    return tld in {"vc", "capital", "ventures", "fund", "vc"} or bool(FUND_HINT_RE.search(label))
