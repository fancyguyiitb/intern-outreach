import pytest

from enricher.budget import BudgetExceeded
from enricher.llm.client import LLM
from enricher.llm.schemas import CompanyClassification


async def test_cap_blocks_call_that_would_exceed(budget):
    await budget.record("openai", 1000, 3.95, "classify")
    with pytest.raises(BudgetExceeded):
        await budget.check("openai", 0.10)
    settings = budget.settings
    settings.budgets.daily_multiplier = 1000  # lift the daily soft cap: 0.01 is still under the monthly cap
    await budget.check("openai", 0.01)
    st = await budget.status("openai")
    assert st.month_used == pytest.approx(3.95)


async def test_daily_soft_cap(budget, settings):
    settings.budgets.openai_monthly_usd = 31.0  # daily cap = 31/days*1.5 ~ 1.5
    await budget.record("openai", 1, 1.49, "x")
    with pytest.raises(BudgetExceeded):
        await budget.check("openai", 0.5)


async def test_brave_units(budget, settings):
    settings.budgets.brave_monthly_queries = 3
    for _ in range(3):
        await budget.record("brave", 1, 0.0, "people")
    with pytest.raises(BudgetExceeded):
        await budget.check("brave", 1)


class _FakeUsage:
    input_tokens = 100
    output_tokens = 40


class _FakeResp:
    status = "completed"
    usage = _FakeUsage()

    def __init__(self, parsed):
        self.output_parsed = parsed


class _FakeResponses:
    def __init__(self):
        self.calls = 0

    async def parse(self, **kw):
        self.calls += 1
        return _FakeResp(CompanyClassification(
            is_indian=True, india_evidence=["Bengaluru"], company_type="startup", size_hint="11-50", funding_stage="seed",
            remote_friendly=True, takes_interns_signal=True, stack_tags=["python"], one_line="x", confidence=0.9))


class _FakeClient:
    def __init__(self):
        self.responses = _FakeResponses()


async def test_llm_cache_hit_avoids_second_paid_call(db, budget, settings):
    llm = LLM(settings, db, budget)
    fake = _FakeClient()
    llm._client = fake
    out1, m1 = await llm.complete(CompanyClassification, system="s", user="u", task="classify", version="1", stage="classify")
    out2, m2 = await llm.complete(CompanyClassification, system="s", user="u", task="classify", version="1", stage="classify")
    assert fake.responses.calls == 1 and m1.cached is False and m2.cached is True
    assert out1 == out2
    ledger = await db.fetchall("SELECT * FROM ledger")
    assert len(ledger) == 1 and ledger[0]["units"] == 140
    # a new prompt version is a cache miss
    await llm.complete(CompanyClassification, system="s", user="u", task="classify", version="2", stage="classify")
    assert fake.responses.calls == 2


async def test_llm_respects_budget_before_calling(db, budget, settings):
    from enricher.llm.client import LLMTransient

    await budget.record("openai", 1, settings.budgets.openai_monthly_usd, "x")
    llm = LLM(settings, db, budget)
    fake = _FakeClient()
    llm._client = fake
    with pytest.raises(LLMTransient):          # cap reached and no other provider: retry later
        await llm.complete(CompanyClassification, system="s", user="u2", task="classify", version="1", stage="classify")
    assert fake.responses.calls == 0
    assert await db.get_meta("llm:down:openai")   # every agent now skips OpenAI for a while


def _cls(**kw):
    base = dict(is_indian=True, india_evidence=["Pune"], company_type="startup", size_hint=None, funding_stage=None,
                remote_friendly=None, takes_interns_signal=False, stack_tags=[], one_line="x", confidence=0.7)
    base.update(kw)
    return CompanyClassification(**base)


async def test_failover_to_free_provider_and_shared_down_state(db, budget, settings, monkeypatch):
    from enricher.config import LlmProvider
    from enricher.llm.client import LLMResult, ProviderDown

    settings.llm.providers = [LlmProvider(name="openai"), LlmProvider(name="ollama", base_url="http://x/v1", model="m")]
    llm = LLM(settings, db, budget)
    calls = {"openai": 0, "ollama": 0}

    async def openai_down(schema, **kw):
        calls["openai"] += 1
        raise ProviderDown("openai", "out of credit: insufficient_quota", 360)

    async def ollama_ok(prov, schema, **kw):
        calls["ollama"] += 1
        out = _cls(one_line="from ollama")
        return out, LLMResult(out, "m", False, 1, 1, 0.0)

    monkeypatch.setattr(llm, "_openai", openai_down)
    monkeypatch.setattr(llm, "_compat_call", ollama_ok)
    out, res = await llm.complete(CompanyClassification, system="s", user="a", task="classify", version="1", stage="classify")
    assert out.one_line == "from ollama" and calls == {"openai": 1, "ollama": 1}
    # a second agent (new LLM object, same DB) skips OpenAI without calling it
    llm2 = LLM(settings, db, budget)
    monkeypatch.setattr(llm2, "_openai", openai_down)
    monkeypatch.setattr(llm2, "_compat_call", ollama_ok)
    await llm2.complete(CompanyClassification, system="s", user="b", task="classify", version="1", stage="classify")
    assert calls == {"openai": 1, "ollama": 2}


async def test_per_task_routes_and_missing_keys(db, budget, settings, monkeypatch):
    from enricher.config import LlmProvider
    from enricher.llm.client import LLMResult

    settings.llm.providers = [LlmProvider(name="openai"), LlmProvider(name="ollama", base_url="http://x/v1", model="m"),
                              LlmProvider(name="groq", base_url="http://g/v1", model="g", api_key_env="NO_SUCH_KEY_XYZ", needs_key=True)]
    settings.llm.routes = {"hn_post": ["groq", "ollama", "openai"]}
    llm = LLM(settings, db, budget)
    seen = []

    async def compat(prov, schema, **kw):
        seen.append(prov.name)
        out = _cls()
        return out, LLMResult(out, prov.model, False, 1, 1, 0.0)

    async def openai(schema, **kw):
        seen.append("openai")
        out = _cls()
        return out, LLMResult(out, "gpt", False, 1, 1, 0.0)

    monkeypatch.setattr(llm, "_compat_call", compat)
    monkeypatch.setattr(llm, "_openai", openai)
    await llm.complete(CompanyClassification, system="s", user="a", task="hn_post", version="1", stage="discover")
    await llm.complete(CompanyClassification, system="s", user="a", task="classify", version="1", stage="classify")
    assert seen == ["ollama", "openai"]   # groq skipped (no key); hn_post routed to the free model first


async def test_llm_repairs_once_after_schema_validation_error(db, budget, settings):
    from pydantic import ValidationError

    class Flaky(_FakeResponses):
        async def parse(self, **kw):
            self.calls += 1
            if self.calls == 1:
                try:
                    CompanyClassification.model_validate({"is_indian": "maybe"})
                except ValidationError as exc:
                    raise exc
            self.calls -= 1  # super().parse counts the call itself
            return await super().parse(**kw)

    llm = LLM(settings, db, budget)
    fake = _FakeClient()
    fake.responses = Flaky()
    llm._client = fake
    out, meta = await llm.complete(CompanyClassification, system="s", user="u3", task="classify", version="1", stage="classify")
    assert fake.responses.calls == 2 and out.company_type == "startup"
    assert len(await db.fetchall("SELECT * FROM ledger")) == 2  # both attempts were charged
