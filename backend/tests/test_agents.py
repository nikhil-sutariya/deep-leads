import pytest

from app.agents.ai_client import AIProviderError
from app.agents.company_verifier import CompanyVerifier
from app.agents.lead_discovery_agent import LeadDiscoveryAgent, normalize_funding_stage
from app.agents.lead_enrichment_agent import LeadEnrichmentAgent
from app.agents.prompt_builder_agent import PromptBuilderAgent
from app.schemas.lead import CompanyInfo, ContactInfo, Lead, LeadEnrichmentData, LeadStatus
from app.schemas.research import (
    CompanyAssessment, ExtractedCompanies, ExtractedCompany, ExtractedContact, ExtractedPeople,
    ExtractedPerson, OpenRole, PurposeInsights, SearchBrief, SearchPurpose, WebsiteCandidates,
)
from app.services.site_inspector import BLOCKED, PLACEHOLDER, SitePage, SiteReport
from tests.conftest import assessment, live_site


def enricher(ai, web):
    return LeadEnrichmentAgent(ai, CompanyVerifier(ai, web))


def discoverer(ai, web):
    return LeadDiscoveryAgent(ai, CompanyVerifier(ai, web))


def lead(name, website=None, people=None, social=None, extra=None, **info):
    return Lead(
        company_info=CompanyInfo(name=name, website=website, city="Dubai", country="UAE", **info),
        enrichment_data=LeadEnrichmentData(decision_makers=people, social_media=social, additional_data=extra),
    )


def person(name, same="yes", **kw):
    return ExtractedPerson(name=name, works_at_this_company=same, **kw)


# ------------------------------- Enrichment ------------------------------- #


async def test_placeholder_site_gets_no_contacts(ai, web, brief):
    """Property Aster: site says 'Coming soon', we had saved Aster Group UK's board."""
    web.sites["https://propertyaster.com"] = SiteReport(PLACEHOLDER, "https://propertyaster.com", detail="Placeholder")
    ai.handlers[ExtractedPeople] = ExtractedPeople(people=[person("Bjorn Howard")])
    old = lead("Property Aster", "https://propertyaster.com", people=[ContactInfo(name="Bjorn Howard", title="CEO")])

    result = await enricher(ai, web).enrich_lead(old, brief)

    assert result.verification_status == "needs_review"
    assert result.status == LeadStatus.DISCOVERED
    assert result.enrichment_data.decision_makers == []
    previous = result.enrichment_data.additional_data["previous_details"]
    assert previous["decision_makers"][0]["name"] == "Bjorn Howard"
    assert len(ai.searches) == 1  # only the search for a better website


async def test_wrong_website_is_corrected_and_its_details_set_aside(ai, web, brief):
    """Smart AE: stored website belongs to a Mexican manufacturer."""
    web.sites["https://smart-ae.com"] = live_site("https://smart-ae.com", "SMART AE SA DE CV")
    web.sites["https://smartae.ae"] = live_site(
        "https://smartae.ae", "Smart Automation Energy Dubai", emails=["info@smartae.ae"], phones=["+97143794984"],
    )
    ai.handlers[CompanyAssessment] = lambda p: assessment("no" if "SA DE CV" in p else "yes")
    ai.handlers[WebsiteCandidates] = WebsiteCandidates(urls=["https://smart-ae.com/es", "https://smartae.ae"])

    result = await enricher(ai, web).enrich_lead(
        lead("Smart AE", "https://smart-ae.com", email="ventas@smart-ae.com", phone="+52 555"), brief
    )
    info, extra = result.company_info, result.enrichment_data.additional_data
    assert str(info.website) == "https://smartae.ae/"
    assert (info.email, info.phone) == ("info@smartae.ae", "+97143794984")
    assert extra["previous_details"] == {"email": "ventas@smart-ae.com", "phone": "+52 555"}
    assert extra["verification"]["previous_website"].startswith("https://smart-ae.com")
    assert result.verification_status == "verified"


async def test_similar_name_is_not_accepted_as_replacement(ai, web, brief):
    """Trophy Group's dead site must not be 'corrected' to TrophyStays."""
    web.sites["https://trophystays.com"] = live_site("https://trophystays.com", "TrophyStays apartments Dubai")
    ai.handlers[CompanyAssessment] = assessment("yes")
    ai.handlers[WebsiteCandidates] = WebsiteCandidates(urls=["https://trophystays.com"])
    result = await enricher(ai, web).enrich_lead(lead("Trophy Group", "https://trophygroupllc.com"), brief)
    assert result.verification_status == "needs_review"
    assert "trophygroupllc" in str(result.company_info.website)


@pytest.mark.parametrize("earlier,kept", [(None, False), ("verified", True)])
async def test_dead_site_only_keeps_details_from_a_verified_run(ai, web, brief, earlier, kept):
    old = lead("Trophy Group", "https://trophygroupllc.com", phone="972-775-0555", people=[ContactInfo(name="Matt Rice")])
    old.verification_status = earlier
    result = await enricher(ai, web).enrich_lead(old, brief)
    assert result.verification_status == "needs_review"
    assert bool(result.company_info.phone) is kept
    assert bool(result.enrichment_data.decision_makers) is kept


async def test_email_domain_leads_to_the_right_website(ai, web, brief):
    """Cloudy Proptech: stored .com is another firm, but the email is on its real .net domain."""
    web.sites["https://cloudy.com"] = live_site("https://cloudy.com", "Reilx consultancy")
    web.sites["cloudy.net"] = live_site("https://cloudy.net", "Cloudy Yardi services")
    ai.handlers[CompanyAssessment] = lambda p: assessment("no" if "Reilx" in p else "yes")
    result = await enricher(ai, web).enrich_lead(
        lead("Cloudy", "https://cloudy.com", email="accounts@cloudy.net"), brief
    )
    assert str(result.company_info.website) == "https://cloudy.net/"
    assert result.verification_status == "verified"


async def test_no_fit_score_when_identity_is_unclear(ai, web, brief):
    web.sites["https://a.com"] = live_site("https://a.com", "")
    ai.handlers[CompanyAssessment] = assessment("unclear", fit=0)
    result = await enricher(ai, web).enrich_lead(lead("A", "https://a.com"), brief)
    assert result.verification_status == "unverified" and result.fit_score is None


async def test_moved_website_sets_old_phone_aside(ai, web, brief):
    web.sites["https://acme.net"] = live_site("https://acme.net", "Acme LLC Dubai")
    ai.handlers[CompanyAssessment] = assessment("yes")
    ai.handlers[WebsiteCandidates] = WebsiteCandidates(urls=["https://acme.net"])
    result = await enricher(ai, web).enrich_lead(lead("Acme Ltd", "https://acme.com", phone="972-775-0555"), brief)
    assert result.company_info.phone is None
    assert result.enrichment_data.additional_data["previous_details"]["phone"] == "972-775-0555"


async def test_only_people_tied_to_this_company_are_kept(ai, web, brief):
    """Tenex: right website, but contacts came from the US firm of the same name."""
    web.sites["https://tenex.io"] = live_site("https://tenex.io", "Our CTO Sara Khan leads product")
    ai.handlers[CompanyAssessment] = assessment()
    ai.handlers[ExtractedPeople] = ExtractedPeople(people=[
        person("Alex Lieberman", same="unclear"),
        person("Head of Product"),
        person("Omar Ali", email="omar@other.com", linkedin_url="https://linkedin.com/company/tenex"),
        person("Sara Khan", email="sara@tenex.io", linkedin_url="https://linkedin.com/in/invented"),
    ])
    old = lead("Tenex", "https://tenex.io", people=[ContactInfo(name="Arman Hezarkhani")],
               social={"linkedin": "https://www.linkedin.com/company/tenexai"})

    result = await enricher(ai, web).enrich_lead(old, brief)
    people = result.enrichment_data.decision_makers
    assert [(p.name, p.confidence, p.email) for p in people] == [
        ("Sara Khan", "confirmed", "sara@tenex.io"), ("Omar Ali", "unconfirmed", None),
    ]
    assert all(p.linkedin_url is None for p in people)  # neither URL appears in the evidence


async def test_unchecked_old_contacts_go_even_if_nobody_new_is_found(ai, web, brief):
    web.sites["https://a.com"] = live_site("https://a.com")
    ai.handlers[CompanyAssessment] = assessment()
    old = lead("A", "https://a.com", people=[
        ContactInfo(name="Old Guess"), ContactInfo(name="Checked Person", confidence="confirmed"),
    ])
    result = await enricher(ai, web).enrich_lead(old, brief)
    assert [p.name for p in result.enrichment_data.decision_makers] == ["Checked Person"]


async def test_manual_details_survive(ai, web, brief):
    web.sites["https://a.com"] = live_site("https://a.com", emails=["info@a.com"], phones=["+100000000"])
    ai.handlers[CompanyAssessment] = assessment()
    ai.handlers[ExtractedPeople] = ExtractedPeople(people=[person("New Person")])
    mine = lead("A", "https://a.com", email="friend@elsewhere.org", extra={"manual_fields": ["email"]},
                people=[ContactInfo(name="My Contact", confidence="manual")])
    result = await enricher(ai, web).enrich_lead(mine, brief)
    assert result.company_info.email == "friend@elsewhere.org"
    assert result.company_info.phone == "+100000000"
    assert [p.name for p in result.enrichment_data.decision_makers] == ["My Contact", "New Person"]


async def test_foreign_email_and_non_url_socials_dropped(ai, web, brief):
    web.sites["https://a.com"] = live_site("https://a.com")
    ai.handlers[CompanyAssessment] = assessment()
    ai.handlers[ExtractedContact] = ExtractedContact(email="info@unrelated.com", twitter="@handle")
    result = await enricher(ai, web).enrich_lead(
        lead("A", "https://a.com", email="old@wrong.com", social={"facebook": "Some Page"}), brief
    )
    assert result.company_info.email is None
    assert result.enrichment_data.social_media is None
    assert result.enrichment_data.additional_data["previous_details"]["email"] == "old@wrong.com"


async def test_blocked_site_is_unverified_not_rejected(ai, web, brief):
    web.sites["https://a.com"] = SiteReport(BLOCKED, "https://a.com", detail="HTTP 403")
    ai.handlers[ExtractedPeople] = ExtractedPeople(people=[person("Sara Khan")])
    result = await enricher(ai, web).enrich_lead(lead("A", "https://a.com"), brief)
    assert result.verification_status == "unverified"
    assert result.enrichment_data.decision_makers[0].confidence == "unconfirmed"


async def test_provider_failure_raises_and_leaves_input_untouched(ai, web, brief):
    web.sites["https://a.com"] = live_site("https://a.com")
    ai.handlers[CompanyAssessment] = assessment()
    ai.fail_search = True
    original = lead("A", "https://a.com")
    with pytest.raises(AIProviderError):
        await enricher(ai, web).enrich_lead(original, brief)
    assert original.status == LeadStatus.DISCOVERED and original.verification_status is None


@pytest.mark.parametrize("purpose,count", [("job_search", 2), ("sales", 0)])
async def test_insights_follow_purpose_and_drop_invented_links(ai, web, brief, purpose, count):
    page = SitePage("https://a.com", "A", "text", links=[("https://a.com/jobs/1", "AI Engineer")])
    site = live_site("https://a.com")
    site.pages = [page]
    web.sites["https://a.com"] = site
    ai.handlers[CompanyAssessment] = assessment()
    ai.handlers[PurposeInsights] = PurposeInsights(
        summary="s", findings=[], suggested_approach="a",
        open_roles=[OpenRole(title="AI Engineer", url="https://a.com/jobs/1"),
                    OpenRole(title="Made up", url="https://a.com/jobs/999")],
    )
    result = await enricher(ai, web).enrich_lead(
        lead("A", "https://a.com"), brief.model_copy(update={"purpose": SearchPurpose(purpose)})
    )
    roles = result.enrichment_data.additional_data["insights"]["open_roles"]
    assert len(roles) == count
    if roles:
        assert [r["url"] for r in roles] == ["https://a.com/jobs/1", None]


# -------------------------------- Discovery ------------------------------- #


async def test_discovery_filters_and_explains(ai, web, brief):
    names = ["Good", "Dead", "Agency", "Shy"]
    ai.handlers[ExtractedCompanies] = ExtractedCompanies(
        companies=[ExtractedCompany(name=n, website=f"{n.lower()}.com", founded_year=2020) for n in names]
    )
    web.sites["https://good.com"] = live_site("https://good.com")
    web.sites["https://agency.com"] = live_site("https://agency.com", "generic agency")
    web.sites["https://shy.com"] = SiteReport(BLOCKED, "https://shy.com", detail="HTTP 403")
    ai.handlers[CompanyAssessment] = lambda p: assessment(fit=10 if "generic agency" in p else 90)

    result = await discoverer(ai, web).discover(brief, 10)
    assert [(l.company_info.name, l.verification_status.value) for l in result.leads] == [
        ("Good", "verified"), ("Shy", "unverified"),
    ]
    assert {r.name for r in result.rejected} == {"Dead", "Agency"}
    assert result.leads[0].company_info.founded_year == 2020
    assert result.leads[0].purpose == SearchPurpose.JOB_SEARCH


async def test_follow_up_search_excludes_known_and_rejected(ai, web, brief):
    ai.handlers[ExtractedCompanies] = ExtractedCompanies(
        companies=[ExtractedCompany(name="Known Co"), ExtractedCompany(name="Dead", website="dead.com")]
    )
    result = await discoverer(ai, web).discover(brief, 5, known_names=["Known Co"])
    assert result.leads == [] and [r.name for r in result.rejected] == ["Dead"]
    discovery = [s for s in ai.searches if s.startswith("Find PropTech")]
    assert "Known Co" in discovery[0] and "Dead" in discovery[1] and len(discovery) == 2


async def test_discovery_outage_is_an_error_not_zero_results(ai, web, brief):
    ai.fail_search = True
    with pytest.raises(AIProviderError):
        await discoverer(ai, web).discover(brief, 5)


@pytest.mark.parametrize("raw,expected", [
    ("SeriesA", "Series A"), ("pre-seed round", "Pre-Seed"), ("Seed", "Seed"), ("Series D", "Series C+"),
    ("Unknown", None), (None, None),
])
def test_funding_stage(raw, expected):
    assert normalize_funding_stage(raw) == expected


# ------------------------------ Prompt builder ---------------------------- #


async def test_chosen_purpose_wins_and_failure_falls_back(ai, brief):
    ai.handlers[SearchBrief] = brief
    built = await PromptBuilderAgent(ai).build_brief("find companies", purpose=SearchPurpose.SALES)
    assert built.purpose == SearchPurpose.SALES
    ai.handlers.clear()
    fallback = await PromptBuilderAgent(ai).build_brief("find bakeries in Lyon")
    assert "bakeries in Lyon" in fallback.discovery_prompt
