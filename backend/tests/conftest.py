"""Tests never touch the real database, network or AI provider."""
import os

os.environ.update(
    GOOGLE_API_KEY="test", SECRET_KEY="test-secret", OAUTH_ALGORITHM="HS256",
    ACCESS_TOKEN_EXPIRE_MINUTES="5", REFRESH_TOKEN_EXPIRE_DAYS="1", AI_PROVIDER="gemini",
    DATABASE_URL="postgresql+asyncpg://nobody:nothing@localhost:1/none", ENVIRONMENT="test",
)

import pytest  # noqa: E402

from app.agents.ai_client import AIProviderError  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.schemas.research import (  # noqa: E402
    CompanyAssessment, ExtractedCompanies, ExtractedContact, ExtractedPeople, PurposeInsights,
    SearchBrief, WebsiteCandidates,
)
from app.services.site_inspector import LIVE, UNREACHABLE, SitePage, SiteReport  # noqa: E402


class FakeAI:
    """Answers `structured()` from per-schema handlers and records every prompt."""

    def __init__(self):
        self.searches, self.handlers, self.fail_search = [], {}, False
        self.settings = get_settings()
        self.defaults = {
            WebsiteCandidates: WebsiteCandidates(urls=[]),
            ExtractedContact: ExtractedContact(),
            ExtractedPeople: ExtractedPeople(people=[]),
            ExtractedCompanies: ExtractedCompanies(companies=[]),
            PurposeInsights: PurposeInsights(summary="s", findings=[], open_roles=[], suggested_approach="a"),
        }

    async def search(self, prompt):
        self.searches.append(prompt)
        if self.fail_search:
            raise AIProviderError("down")
        return "research text"

    async def structured(self, prompt, schema, model=None):
        answer = self.handlers.get(schema, self.defaults.get(schema))
        answer = answer(prompt) if callable(answer) else answer
        if answer is None:
            raise AIProviderError(f"no handler for {schema.__name__}")
        return answer


def assessment(same="yes", fit=80):
    return CompanyAssessment(same_company=same, identity_reason="because", fit_score=fit, fit_reason="fits")


def live_site(url, text="Real company page", **kwargs):
    return SiteReport(LIVE, url, pages=[SitePage(url, "Title", text)], **kwargs)


@pytest.fixture
def ai():
    return FakeAI()


@pytest.fixture
def web():
    """url -> SiteReport. Unknown sites are unreachable."""
    sites = {}

    async def inspect(url, max_subpages=0):
        return sites.get(url.rstrip("/"), SiteReport(UNREACHABLE, url, detail="Could not load"))

    inspect.sites = sites
    return inspect


@pytest.fixture
def brief():
    return SearchBrief(
        purpose="job_search", intent_summary="Find PropTech employers in Dubai", user_context="GenAI engineer",
        discovery_prompt="Find PropTech companies in Dubai", fit_criteria=["PropTech"], exclusions=[],
        target_roles=["CTO"], research_points=["Open roles"],
    )
