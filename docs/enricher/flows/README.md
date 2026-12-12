# Flows (one per stage; function names in `code`)

## Phase 1 — skeleton
1. `cli.run` → `context.build_context` opens `data/enricher/enricher.db` (`db.Database.open`, schema + WAL) → 2. `orchestrator.Orchestrator.run` recovers stale jobs (`queue.Queue.recover_stale`), arms discovery (`schedule_discovery`), starts N workers per stage → 3. each worker loops `Queue.claim` → stage handler → `Queue.complete` / `Queue.fail` (backoff 1m,5m,30m,2h,12h → dead after 5) → 4. `periodic` writes CSVs (`export.csv_writer.write_all`), pulls feedback (`stages.s9_feedback.run_feedback`), reads pause flags from `meta`.
Every HTTP request: `net.fetcher.Fetcher.get` → `Denylist.check` → `Robots.allowed` (+Crawl-delay) → `HostLimiter.slot` → size/content-type checks → `fetch_log`.
Every LLM call: `llm.client.LLM.complete` → cache lookup (`llm_cache`) → `Budget.check` → `responses.parse` (structured output) → `Budget.record` → cache store.

## Phase 2 — profile + discovery
- `cli.profile_build` → `stages.s0_profile.build_skills_profile` → `skills_profile.json`.
- discover job (`stages.s1_discover.run`) → source adapter (`sources.seed_csv.read_seed` / `sources.funding_news.discover` / `sources.yc.discover` / `sources.hn_hiring.discover` / `sources.jobboards.internshala.discover` / `sources.jobboards.naukri.discover`) → `upsert_company` (match by domain, else normalised name) → known emails → `known_emails`; people hints → `companies.extra`; opening → `openings` → next job `resolve_domain` (no domain) or `openings`.
- `stages.s2_resolve_domain.run` → `resolve.domain.DomainResolver.resolve` (given website → Clearbit → TLD guesses → Brave) → `check_homepage` name check → `companies.domain` → job `openings`; duplicates merged (`_merge`).

## Phase 3 — openings
`stages.s3_openings.run` → `ats.careers_finder.find` (homepage links, common paths, sitemap) → `ats.detect.detect` → API client (`ats.clients.greenhouse|lever|ashby|workable`) or `ats.html_generic.extract_openings` (render if SPA → LLM `JobListExtraction`) → `common.upsert_opening` → `score_openings` (keyword prefilter, then one LLM `OpeningMatchBatch` for ≤15 roles) → job `classify`.

## Phase 4 — classify
`stages.s4_classify.run` → `build_input` (homepage/careers text cached from stage 3, job locations, source notes) → LLM `CompanyClassification` (escalation model if confidence < 0.6) → India rule (India-only source can confirm) → `company_score` → `companies.status='classified'`; rejected `not_indian`; below `min_company_score` stops here; else job `people`.

## Phase 5 — people
`stages.s5_people.run` → targets from `Profile.targets_for(company_type)` → hints (`companies.extra.people_hints`) → `_from_site` (team/about/leadership pages → LLM `PeopleExtraction`, `bucket_for_title`) → `_from_search` (Brave snippets, LinkedIn results discarded) → ranked by bucket order → `people` rows (every one with `source_url`) → job `patterns`.

## Phase 6 — patterns + verify
- `stages.s6_patterns.run` → `_collect_more_known` (contact/press/security.txt) → `infer_for_domain` (`extract.names.infer_pattern` from name+email pairs, else `shape_pattern`) → `extract.names.candidates` per person → `contacts(state=candidate)` → job `verify` per contact; published generic hiring inboxes → `published_generic` contacts.
- `stages.s7_verify.run` → `verify.engine.VerifyEngine.verify_address`: syntax → disposable → free-mail guard → `domain_info` (MX, provider) → `ensure_catchall` (random address) → `SmtpProber.probe` (EHLO/MAIL/RCPT/QUIT, hourly caps, one connection per MX) → `classify_reply.classify` → `state_for` → `ready|parked|invalid`; siblings of a proven candidate are dropped; `RateLimited` releases the job for later; optional Hunter for parked guesses.

## Phase 7 — score + export
`stages.s8_score_export.run` → suppression check → `export.sender_adapter.SenderAdapter.existing_contacts` (sheets + outreach.db, read-only) dedupe by email and name+domain → stale verification re-queued → `compute_priority` → periodic `export.csv_writer.write_all` → `connections.csv` (all) + `connections_ready.csv` (people, ready, Status preserved) → contacts `exported`.

## Phase 8 — UI
`ui.app.create_app`: Live (`/`, htmx refresh), Profile (`/profile`, drag-and-drop → `save_profile`), Run (`/control/*` → `Orchestrator.set_paused` via `meta`), Review (`/review/*`: suppress, re-verify, write CSVs), Budget.

## Phase 9 — always-on
`enricher.bat run` under Task Scheduler; `Orchestrator.install_signal_handlers` → `stop` → workers cancelled → `Queue.release_all_running` → final `write_all`.

## Phase 10 — feedback
`stages.s9_feedback.run_feedback` → `SenderAdapter.pull_events` (final bounces, stop statuses) → `apply_event`: bounce → contact `invalid`, `suppression`, pattern confidence −0.25, 2 bounces/domain → `verifier_reliable=0` + un-exported ready contacts parked; reply/status → `suppressed`.

## v2 — agents, sheet, proof ladder (2026-12-12)
- `cli.run` → `agents.Supervisor.run`: spawns `enricher agent <name>` per agent (`agents.agent_names`), restarts on exit or stale
  heartbeat (`_check`, `_kill` with `taskkill /T`, `_release` by real pid), `control:shutdown` stops all (`shutdown` → final `write_all`).
- `agents.run_agent`: housekeeping = `Orchestrator(stages=[], periodic=True)` (discovery schedule, re-crawls, CSVs, `run_feedback`,
  `orchestrator.refresh_evidence`); source agent = `Orchestrator(stages=["discover"], source_id=...)` claiming only its own jobs
  (`Queue.claim(entity_id=)`); stage agent = workers for one stage. Politeness across processes: `Fetcher.polite` → `host_slots`.
- Sheet: `sources.contacts_sheet.read_contacts_sheet` (name-matched emails, domain votes) → `s1_discover.upsert_company`
  (wanted flag, people via `common.upsert_person` with `sheet_email`) → resolve (hint first) / openings → classify (wanted: no filter) → people.
- People: `s5_people.run` → hints → `_from_site` → `_extract_page` (rules `extract.people_rules.extract_people`, LLM fallback with company context;
  `plausible_person_name`, `title_elsewhere`, `_bucket`) → patterns; few people → job `people_search`.
- People search (own agent): `s5_people.run_search` → `_from_search` (`search.ddg.DDGSearch`, plain `_queries`; own-domain hits → `_extract_page`;
  other hits → snippet LLM; LinkedIn/brokers dropped) → patterns if anyone new.
- Patterns: `s6_patterns.run` → `verify.proof.domain_evidence` (sheet + site + HN + tracker deliveries/bounces) → `store_evidence`
  → per person: published / sheet address / format address / priors → contacts → verify (re-verify all if the verdict changed).
- Verify: `s7_verify.run` → `verify.proof.assess` (syntax, disposable, free-mail, tracker bounce, MX, SMTP if `VerifyEngine.smtp_available`,
  L2/L1/L3/L5/L6) → state → export.
- Export: `s8_score_export.run` (dedupe incl. people already emailed, L1-L4 only, priority) → `export.csv_writer.write_all`
  (`assign_canaries`, verified sheet with Status rules, connections.csv).
- Evidence loop: `SenderAdapter.delivery_records` → `proof.refresh_delivered` → changed domains → patterns (force) → canary confirmed → sheet rows flip.
