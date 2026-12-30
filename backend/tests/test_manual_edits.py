"""Corrections made by the user must be saved, and must survive enrichment."""
from datetime import datetime

import pytest

from app.models.lead import LeadDB
from app.schemas.lead import LeadStatus, LeadUpdate
from app.schemas.research import CompanyAssessment, ExtractedContact, WebsiteCandidates
from app.services.lead_service import LeadService
from tests.conftest import assessment, live_site
from tests.test_agents import enricher


def row(**kw):
    defaults = dict(
        discovered_at=datetime(2026, 1, 1), company_name="Acme", website="https://acme.com", city="Dubai", country="UAE", location="Dubai, UAE",
        phone="+1", email="info@acme.com", status=LeadStatus.ENRICHED, verification_status="verified", fit_score=80,
        social_media={"linkedin": "https://www.linkedin.com/company/wrong"},
        decision_makers=[{"name": "Old Person", "confidence": "unconfirmed", "relevance": "CTO"}],
    )
    return LeadDB(**{**defaults, **kw})


def edit(db_lead, **changes):
    LeadService.apply_manual_update(db_lead, LeadUpdate(**changes))
    return db_lead


async def enrich(db_lead, ai, web, brief):
    result = await enricher(ai, web).enrich_lead(LeadService._db_lead_to_schema(db_lead), brief)
    LeadService.apply_enrichment_to_db_lead(db_lead, result)
    return db_lead


def test_only_sent_fields_change_and_null_clears():
    lead = edit(row(employee_count=10, industry="X"), company_name=" Acme Labs ", employee_count=None, tech_stack=["AI", " "])
    assert (lead.company_name, lead.employee_count, lead.tech_stack) == ("Acme Labs", None, ["AI"])
    assert (lead.industry, lead.phone, lead.verification_status) == ("X", "+1", "verified")
    assert lead.additional_data["manual_fields"] == []


def test_location_follows_city_unless_given():
    assert edit(row(), city="Abu Dhabi").location == "Abu Dhabi, UAE"
    assert edit(row(), city="Abu Dhabi", location="GCC").location == "GCC"


@pytest.mark.parametrize("changes", [
    {"company_name": " "}, {"website": "not a site"}, {"social_media": {"linkedin": "nope"}},
])
def test_unusable_values_are_refused(changes):
    with pytest.raises(ValueError):
        edit(row(), **changes)


def test_editing_one_contact_leaves_the_others_untouched():
    lead = edit(row(), decision_makers=[{"name": "Old Person", "title": ""}, {"name": "New", "email": "n@acme.com"}])
    assert lead.decision_makers[0]["relevance"] == "CTO"
    assert lead.decision_makers[1]["confidence"] == "manual"


async def test_corrections_survive_enrichment(ai, web, brief):
    web.sites["https://acme.com"] = live_site(
        "https://acme.com", "Acme", emails=["info@acme.com"], phones=["+999"],
        socials={"linkedin": "https://www.linkedin.com/company/wrong"},
    )
    ai.handlers[CompanyAssessment] = assessment("yes")
    ai.handlers[ExtractedContact] = ExtractedContact(address="AI address")
    lead = edit(
        row(), phone="+971 1", address="My address", description="Mine",
        social_media={"linkedin": "linkedin.com/company/right"},
    )
    await enrich(lead, ai, web, brief)
    assert (lead.phone, lead.address, lead.description) == ("+971 1", "My address", "Mine")
    assert lead.social_media["linkedin"].endswith("/company/right")


async def test_website_set_by_user_is_never_replaced_and_old_details_go(ai, web, brief):
    web.sites["https://right.com"] = live_site("https://right.com", "Something else")
    ai.handlers[CompanyAssessment] = assessment("no")
    ai.handlers[WebsiteCandidates] = WebsiteCandidates(urls=["https://other.com"])
    lead = edit(row(), website="right.com", email="me@right.com")
    assert lead.verification_status is None and lead.fit_score is None
    await enrich(lead, ai, web, brief)
    assert lead.website.rstrip("/") == "https://right.com"
    assert (lead.verification_status, lead.email, lead.phone) == ("verified", "me@right.com", None)
    assert lead.decision_makers == [] and lead.social_media is None
    assert lead.additional_data["previous_details"]["phone"] == "+1"
    assert "replaced_website" not in lead.additional_data


async def test_confirmed_but_dead_website_is_kept_for_review(ai, web, brief):
    lead = edit(row(), website_confirmed=True)
    await enrich(lead, ai, web, brief)
    assert lead.website.rstrip("/") == "https://acme.com" and lead.verification_status == "needs_review"
    assert ai.searches == []
    edit(lead, website_confirmed=False)
    assert "website" not in lead.additional_data["manual_fields"]
