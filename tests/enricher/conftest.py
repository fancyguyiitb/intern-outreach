from __future__ import annotations

import os
from pathlib import Path

import pytest
import pytest_asyncio

os.environ.setdefault("OPENAI_API_KEY", "test-key")  # never used: the LLM is mocked in tests

from enricher.budget import Budget  # noqa: E402
from enricher.config import load_settings  # noqa: E402
from enricher.db import Database  # noqa: E402
from enricher.queue import Queue  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def settings(tmp_path):
    s = load_settings(tmp_path / "data")
    s.data_dir.mkdir(parents=True, exist_ok=True)
    # never touch the real sheets / tracker DB from tests
    s.export.enriched_sheet = str(tmp_path / "sheets" / "Enriched_Contacts.csv")
    s.export.dedupe_sheets = []
    s.export.tracker_db = str(tmp_path / "no_tracker.db")
    s.sources.contacts_sheet = str(tmp_path / "Company_contacts.csv")
    s.sources.seed_csv = str(tmp_path / "Company_DB.csv")
    s.smtp.mode = "no_smtp"
    from enricher.config import LlmProvider

    s.llm.providers = [LlmProvider(name="openai")]   # tests never reach a real model (Ollama may be running)
    s.llm.routes = {}
    return s


@pytest_asyncio.fixture
async def db(settings):
    d = await Database(settings.db_path).open()
    yield d
    await d.close()


@pytest.fixture
def queue(db, settings):
    return Queue(db, settings.queue)


@pytest.fixture
def budget(db, settings):
    return Budget(db, settings)


@pytest.fixture
def fixtures():
    return FIXTURES
