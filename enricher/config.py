"""Settings (settings.yaml + data/enricher/settings.local.yaml), the search profile, paths and .env.

Layout:
  ROOT/                        the repo (parent of this package)
  ROOT/enricher/config/        committed defaults
  ROOT/data/enricher/          everything this tool writes: DB, CSVs, active profile, local overrides
"""
from __future__ import annotations

import copy
import os
import socket
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
PKG = Path(__file__).resolve().parent
CONFIG_DIR = PKG / "config"

load_dotenv(ROOT / ".env", override=False)

DATA_DIR = Path(os.getenv("ENRICHER_DATA_DIR", str(ROOT / "data" / "enricher")))
if not DATA_DIR.is_absolute():
    DATA_DIR = ROOT / DATA_DIR

STAGES = ("discover", "resolve_domain", "openings", "classify", "people", "people_search", "patterns", "verify", "export")
ROLE_BUCKETS = ("founder", "cto", "eng_head", "eng_manager", "tech_lead", "recruiter", "other")
COMPANY_TYPES = ("startup", "scaleup", "established", "unknown")


# ---------------------------------------------------------------------------------------------
# settings.yaml
# ---------------------------------------------------------------------------------------------
class Concurrency(BaseModel):
    discover: int = 2
    resolve_domain: int = 6
    openings: int = 6
    classify: int = 4
    people: int = 4
    people_search: int = 1
    patterns: int = 6
    verify: int = 3
    export: int = 2

    def for_stage(self, stage: str) -> int:
        return int(getattr(self, stage))


class FetchCfg(BaseModel):
    user_agent: str = "ContactEnricher/0.1 (+mailto:{email})"
    per_host_interval_s: float = 3
    per_host_max_concurrent: int = 2
    timeout_s: float = 15
    max_body_mb: float = 3
    api_max_body_mb: float = 20
    render_max_concurrent: int = 2
    robots_cache_hours: int = 24
    cache_max_body_kb: int = 512

    def resolved_user_agent(self) -> str:
        email = os.getenv("GMAIL_ADDRESS", "").strip()
        if "{email}" in self.user_agent:
            return self.user_agent.replace("{email}", email) if email else "ContactEnricher/0.1 (personal job search)"
        return self.user_agent


class JobboardsCfg(BaseModel):
    enabled: list[str] = ["internshala", "naukri"]
    run_every_hours: int = 24
    per_request_interval_s: float = 6
    max_pages_per_role: int = 3
    max_requests_per_day: int = 150
    pause_on_block_hours: int = 24


class ResolveCfg(BaseModel):
    clearbit_enabled: bool = True
    clearbit_min_name_score: int = 90
    homepage_min_name_score: int = 80
    guess_tlds: list[str] = ["com", "in", "ai", "io", "co", "co.in", "tech", "app"]


class SmtpCfg(BaseModel):
    mode: str = "auto"
    recheck_hours: float = 3
    port: int = 25                 # only tests change this (fake local server)
    helo_name: str = ""
    mail_from: str = ""
    timeout_s: float = 20
    max_probes_per_hour: int = 120
    max_probes_per_domain_per_hour: int = 10
    max_candidates_per_person: int = 3
    greylist_retry_min: int = 15
    provider_block_streak: int = 3
    provider_block_pause_hours: int = 6

    def resolved_helo(self) -> str:
        """Honest HELO identity: the configured name, else this machine's own name. (Docker Desktop
        makes getfqdn() return host.docker.internal, which is not this machine's name.)"""
        if self.helo_name.strip():
            return self.helo_name.strip()
        fqdn = socket.getfqdn() or ""
        if fqdn and "docker" not in fqdn and fqdn != "localhost":
            return fqdn
        return socket.gethostname() or "localhost"

    def resolved_mail_from(self) -> str:
        return self.mail_from.strip() or os.getenv("GMAIL_ADDRESS", "").strip()


class BudgetsCfg(BaseModel):
    openai_monthly_usd: float = 50.0
    brave_monthly_queries: int = 900
    hunter_monthly_credits: int = 50
    daily_multiplier: float = 1.5


class Price(BaseModel):
    input: float
    output: float


class LlmProvider(BaseModel):
    name: str
    enabled: bool = True
    base_url: str | None = None        # OpenAI-compatible endpoint; None for "openai" (the primary)
    model: str | None = None
    api_key_env: str | None = None     # env var holding the key; providers whose key is missing are skipped
    structured: str = "json_schema"    # json_schema | json_object
    timeout_s: float = 180
    max_concurrent: int = 1            # per agent process (a laptop GPU serves one request at a time anyway)
    needs_key: bool = False

    def usable(self) -> bool:
        import os

        if self.name == "openai":
            return True
        if not self.base_url or not self.model:
            return False
        return not self.needs_key or bool(os.getenv(self.api_key_env or "", "").strip())


class LlmCfg(BaseModel):
    default_model: str = "gpt-5.4-nano"
    escalation_model: str = "gpt-5.4-mini"
    profile_model: str = "gpt-5.4-mini"
    reasoning_effort: str = "none"
    max_input_tokens: int = 3000
    max_output_tokens: int = 1500
    use_batch_api: bool = False
    prices_per_1m: dict[str, Price] = {}
    providers: list[LlmProvider] = [LlmProvider(name="openai")]
    routes: dict[str, list[str]] = {}   # task -> provider names in order; missing task = providers order
    down_minutes_transient: float = 5
    down_minutes_quota: float = 360
    down_minutes_budget: float = 60

    def provider(self, name: str) -> LlmProvider | None:
        return next((p for p in self.providers if p.name == name), None)


class ScoreWeights(BaseModel):
    type_preference: float = 0.30
    funding_recency: float = 0.15
    stack_overlap: float = 0.20
    remote_intern: float = 0.15
    best_role_match: float = 0.20


class PriorityWeights(BaseModel):
    company_score: float = 0.35
    best_role_match: float = 0.25
    contact_fit: float = 0.25
    email_confidence: float = 0.15


class ScoringCfg(BaseModel):
    min_company_score: float = 0.45
    reverify_days: int = 30
    allow_catchall_with_strong_pattern: bool = False
    guess_generic_hiring_addresses: bool = False
    weights: ScoreWeights = ScoreWeights()
    priority_weights: PriorityWeights = PriorityWeights()


class RecrawlCfg(BaseModel):
    openings_days: int = 7
    funding_news_days: int = 7
    yc_days: int = 7
    hn_days: int = 7
    seed_days: int = 30


class ExportCfg(BaseModel):
    csv_every_min: int = 15
    enriched_sheet: str = "sheets/Enriched_Contacts.csv"
    feedback_every_min: int = 30
    dedupe_sheets: list[str] = ["sheets/Company_DB.csv", "sheets/Startup_Contacts.csv"]
    tracker_db: str = "data/outreach.db"


class SourcesCfg(BaseModel):
    seed_csv: str = "sheets/Company_DB.csv"
    contacts_sheet: str = "Company_contacts.csv"
    seed_mapping: str = "data/enricher/seed_mapping.yaml"
    seed_enqueue: bool = False       # run the full pipeline on seed companies too (they are already contacted)
    funding_news: list[str] = ["entrackr", "inc42"]
    funding_articles_per_run: int = 4
    hn_months: int = 2
    hn_max_llm_comments: int = 120
    yc_min_batch_year: int = 2021


class SearchCfg(BaseModel):
    provider: str = "ddg"
    per_request_interval_s: float = 6
    max_queries_per_day: int = 500
    brave_fallback: bool = True
    brave_daily_max: int = 30
    pause_on_block_hours: int = 12
    queries_per_company: int = 2
    resolve_daily_share: int = 150
    people_search_below: int = 5


class ProofCfg(BaseModel):
    min_examples: int = 3
    min_agreement: float = 0.8
    delivered_counts_double: bool = True
    delivered_after_hours: int = 72
    canary: bool = True


class PeopleCfg(BaseModel):
    max_pages_per_company: int = 10
    max_per_company: int = 25


class AgentsCfg(BaseModel):
    sources: list[str] = ["contacts_sheet", "internshala", "naukri", "funding_news", "yc", "hn_hiring"]
    stages: list[str] = ["resolve_domain", "openings", "classify", "people", "people_search", "patterns", "verify", "export"]
    heartbeat_s: float = 10
    stale_after_s: float = 120
    restart_backoff_s: list[float] = [5, 15, 60, 300]


class QueueCfg(BaseModel):
    stale_minutes: int = 15
    max_attempts: int = 5
    backoff_minutes: list[int] = [1, 5, 30, 120, 720]


class UiCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8775


class Settings(BaseModel):
    concurrency: Concurrency = Concurrency()
    fetch: FetchCfg = FetchCfg()
    jobboards: JobboardsCfg = JobboardsCfg()
    resolve: ResolveCfg = ResolveCfg()
    smtp: SmtpCfg = SmtpCfg()
    budgets: BudgetsCfg = BudgetsCfg()
    llm: LlmCfg = LlmCfg()
    scoring: ScoringCfg = ScoringCfg()
    recrawl: RecrawlCfg = RecrawlCfg()
    export: ExportCfg = ExportCfg()
    sources: SourcesCfg = SourcesCfg()
    search: SearchCfg = SearchCfg()
    proof: ProofCfg = ProofCfg()
    people: PeopleCfg = PeopleCfg()
    agents: AgentsCfg = AgentsCfg()
    queue: QueueCfg = QueueCfg()
    ui: UiCfg = UiCfg()

    # paths (not from yaml)
    data_dir: Path = Field(default=DATA_DIR, exclude=True)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "enricher.db"

    @property
    def connections_csv(self) -> Path:
        return self.data_dir / "connections.csv"

    @property
    def ready_csv(self) -> Path:
        """The verified sheet (emailer format). Relative paths are under the repo root."""
        p = Path(self.export.enriched_sheet)
        return p if p.is_absolute() else ROOT / p

    @property
    def profile_path(self) -> Path:
        return self.data_dir / "profile.yaml"

    @property
    def skills_profile_path(self) -> Path:
        return self.data_dir / "skills_profile.json"

    @property
    def presets_dir(self) -> Path:
        return self.data_dir / "presets"

    @property
    def local_settings_path(self) -> Path:
        return self.data_dir / "settings.local.yaml"

    def price(self, model: str) -> Price:
        p = self.llm.prices_per_1m.get(model)
        if p is None:
            # Unknown model: charge the most expensive known price so the cap errs on the safe side.
            if not self.llm.prices_per_1m:
                return Price(input=5.0, output=30.0)
            p = max(self.llm.prices_per_1m.values(), key=lambda x: x.output)
        return p


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_settings(data_dir: Path | None = None) -> Settings:
    data_dir = Path(data_dir) if data_dir else DATA_DIR
    raw = _read_yaml(CONFIG_DIR / "settings.yaml")
    raw = _deep_merge(raw, _read_yaml(data_dir / "settings.local.yaml"))
    s = Settings.model_validate(raw)
    s.data_dir = data_dir
    return s


def write_local_setting(settings: Settings, dotted_key: str, value: Any) -> None:
    """Persist one override (e.g. 'smtp.mode' = 'no_smtp') into settings.local.yaml."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    local = _read_yaml(settings.local_settings_path)
    node = local
    parts = dotted_key.split(".")
    for p in parts[:-1]:
        node = node.setdefault(p, {})
        if not isinstance(node, dict):
            raise ValueError(f"{dotted_key}: {p} is not a mapping")
    node[parts[-1]] = value
    tmp = settings.local_settings_path.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(local, sort_keys=False), encoding="utf-8")
    os.replace(tmp, settings.local_settings_path)


# ---------------------------------------------------------------------------------------------
# profile.yaml
# ---------------------------------------------------------------------------------------------
class Profile(BaseModel):
    roles: list[str] = []
    keywords_include: list[str] = []
    keywords_exclude: list[str] = []
    employment: list[str] = ["internship"]
    work_mode: list[str] = ["remote"]
    locations_ok: list[str] = ["India", "Remote"]
    company_types: list[str] = ["startup", "scaleup", "established"]
    contact_targets: dict[str, list[str]] = {
        "startup": ["founder", "cto", "eng_head", "eng_manager", "tech_lead", "recruiter"],
        "scaleup": ["eng_head", "cto", "eng_manager", "tech_lead", "recruiter", "founder"],
        "established": ["eng_head", "eng_manager", "tech_lead", "recruiter", "cto"],
    }
    max_contacts_per_company: int = 25
    include_no_opening_companies: bool = True
    board_roles: list[str] = []
    company_name_exclude: list[str] = ["Foundation", "NGO", "Trust", "Institute", "University", "College", "School",
                                       "Placement", "Consultancy", "Consultants", "Staffing", "Recruitment", "Manpower"]

    def name_excluded(self, company_name: str) -> str | None:
        import re

        for w in self.company_name_exclude:
            if w and re.search(r"\b" + re.escape(w.lower()) + r"\b", company_name.lower()):
                return w
        return None

    def targets_for(self, company_type: str) -> list[str]:
        if company_type in self.contact_targets:
            return self.contact_targets[company_type]
        # unknown type: union in preference order
        seen: list[str] = []
        for t in self.company_types:
            for b in self.contact_targets.get(t, []):
                if b not in seen:
                    seen.append(b)
        return seen or ["founder", "cto", "eng_head"]

    def board_role_slugs(self) -> list[str]:
        if self.board_roles:
            return self.board_roles
        import re

        out = []
        for r in self.roles:
            slug = re.sub(r"[^a-z0-9]+", "-", r.lower().replace("intern", "")).strip("-")
            if slug and slug not in out:
                out.append(slug)
        return out


def load_profile(settings: Settings) -> Profile:
    """Active profile from data/enricher/profile.yaml; created from the committed default on first use."""
    path = settings.profile_path
    if not path.exists():
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        default = (CONFIG_DIR / "profile.yaml").read_text(encoding="utf-8")
        path.write_text(default, encoding="utf-8")
    return Profile.model_validate(_read_yaml(path))


def save_profile(settings: Settings, profile: Profile) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    tmp = settings.profile_path.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(profile.model_dump(), sort_keys=False, allow_unicode=True), encoding="utf-8")
    os.replace(tmp, settings.profile_path)


def load_denylist() -> dict:
    return _read_yaml(CONFIG_DIR / "denylist.yaml")
