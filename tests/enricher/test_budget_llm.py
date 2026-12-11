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
    await budget.record("openai", 1, settings.budgets.openai_monthly_usd, "x")
    llm = LLM(settings, db, budget)
    fake = _FakeClient()
    llm._client = fake
    with pytest.raises(BudgetExceeded):
        await llm.complete(CompanyClassification, system="s", user="u2", task="classify", version="1", stage="classify")
    assert fake.responses.calls == 0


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
