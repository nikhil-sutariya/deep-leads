"""
Lead Enrichment Agent: adds contacts and purpose-specific insight to a lead.

Order matters:
1. Confirm which company this is by opening its website (`CompanyVerifier`).
2. If that fails, stop. No contacts are better than another company's contacts.
3. Take facts from the website first, then fill gaps from web research.
4. Research what matters for the user's purpose (open roles, buying signals...).

Anything the user typed in themselves is always kept.
"""
import asyncio
import re
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from pydantic import ValidationError

from app.agents.ai_client import AIClient
from app.agents.company_verifier import CompanyVerifier, Verification, company_location
from app.agents.lead_discovery_agent import verification_record
from app.prompts.enrichment_prompts import (
    contact_extraction_prompt,
    contact_search_prompt,
    describe_company,
    insights_extraction_prompt,
    insights_search_prompt,
    people_extraction_prompt,
    people_search_prompt,
)
from app.schemas.lead import (
    CompanyInfo, ContactInfo, Lead, LeadEnrichmentData, LeadStatus, VerificationStatus,
)
from app.schemas.research import (
    ExtractedContact, ExtractedPeople, ExtractedPerson, PurposeInsights, SearchBrief, SearchPurpose,
)
from app.services.site_inspector import FREE_MAIL, SiteReport, match_social, same_site
from app.utils.email_sanitize import extract_first_email

MAX_SUBPAGES = 4
MAX_CONTACTS = 5
CONTACT_FIELDS = ("phone", "email", "address")
SOCIAL_FIELDS = ("linkedin", "twitter", "facebook", "instagram", "youtube", "github")

_NOT_A_NAME = re.compile(
    r"\b(ceo|cto|coo|cfo|founder|director|manager|head|officer|owner|president|team|"
    r"unknown|n/?a|not found)\b",
    re.I,
)
_LINKEDIN_PERSON = re.compile(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[^/\s]+", re.I)


class LeadEnrichmentAgent:
    def __init__(self, ai: Optional[AIClient] = None, verifier: Optional[CompanyVerifier] = None):
        self.ai = ai or AIClient()
        self.verifier = verifier or CompanyVerifier(self.ai)

    async def enrich_lead(self, lead: Lead, brief: SearchBrief) -> Lead:
        """Return an enriched copy of the lead. Raises `AIProviderError` on provider failure."""
        lead = lead.model_copy(deep=True)
        info = lead.company_info
        data = lead.enrichment_data or LeadEnrichmentData()
        extra = dict(data.additional_data or {})
        manual_fields = set(extra.get("manual_fields") or [])
        logger.info(f"Enriching {info.name} [{brief.purpose.value}]")

        check = await self.verifier.verify(
            info, brief, subpages=MAX_SUBPAGES, website_confirmed="website" in manual_fields
        )
        was_verified = lead.verification_status == VerificationStatus.VERIFIED
        lead.purpose, lead.search_brief = brief.purpose, brief
        lead.verification_status = check.status
        lead.fit_score = check.fit_score
        extra["verification"] = verification_record(check)

        if check.website:
            info.website = CompanyInfo(name="_", website=check.website).website
        # A dead website doesn't discredit details from an earlier verified run, but
        # details nobody ever checked must not stay around to be emailed.
        unchecked = check.status == VerificationStatus.NEEDS_REVIEW and not was_verified
        # Set when the user corrected the website: what we had came from the old one.
        replaced = extra.pop("replaced_website", None)
        if replaced:
            extra.pop("insights", None)
        if check.wrong_identity or unchecked or replaced:
            self._set_aside(info, data, extra, manual_fields)

        if check.status == VerificationStatus.NEEDS_REVIEW:
            logger.warning(f"{info.name}: not enriched - {check.reason}")
            lead.status = LeadStatus.DISCOVERED
            lead.enrichment_data = data.model_copy(update={"additional_data": extra})
            return lead

        site = check.site if check.site and check.site.pages else None
        company = self._identity(info, check)
        contact, people, insights = await asyncio.gather(
            self._find_contact(company, site),
            self._find_people(company, site, brief, str(info.website or "")),
            self._find_insights(company, site, brief),
        )

        self._apply_contact(info, extra, manual_fields, contact, site)
        data.social_media = self._merge_socials(data.social_media, contact, site, manual_fields)
        data.decision_makers = self._merge_people(data.decision_makers or [], people, extra)
        extra["insights"] = insights
        data.additional_data = extra
        lead.enrichment_data = data
        lead.status = LeadStatus.ENRICHED
        return lead

    # ------------------------------ Research steps ----------------------------- #

    @staticmethod
    def _identity(info: CompanyInfo, check: Verification) -> str:
        """Company description for prompts, preferring what its own website says."""
        a = check.assessment
        name = info.name
        if a and a.official_name and a.official_name.lower() != name.lower():
            name = f"{name} (official name: {a.official_name})"
        return describe_company(
            name,
            str(info.website) if info.website else None,
            company_location(info) or (a.location if a else None),
            (a.what_they_do if a else None) or info.description or info.industry,
        )

    async def _find_contact(self, company: str, site: Optional[SiteReport]) -> ExtractedContact:
        """Research contact details, unless the website already gave us the essentials."""
        if site and site.emails and site.phones and "linkedin" in site.socials:
            return await self.ai.structured(
                contact_extraction_prompt(company, site.as_prompt_text()), ExtractedContact
            )
        research = await self.ai.search(contact_search_prompt(company))
        evidence = f"{site.as_prompt_text()}\n\n{research}" if site else research
        return await self.ai.structured(contact_extraction_prompt(company, evidence), ExtractedContact)

    async def _find_people(
        self, company: str, site: Optional[SiteReport], brief: SearchBrief, website: str
    ) -> List[ContactInfo]:
        research = await self.ai.search(people_search_prompt(company, brief))
        found = await self.ai.structured(
            people_extraction_prompt(company, site.as_prompt_text() if site else "", research, brief),
            ExtractedPeople,
            model=self.ai.settings.gemini_search_model,
        )
        evidence = f"{site.as_prompt_text() if site else ''}\n{research}"
        people = [c for c in (self._to_contact(p, site, website, evidence) for p in found.people) if c]
        # Best to contact first: named on the website, then reachable by email.
        people.sort(key=lambda c: (c.confidence != "confirmed", not c.email))
        return people[:MAX_CONTACTS]

    async def _find_insights(
        self, company: str, site: Optional[SiteReport], brief: SearchBrief
    ) -> Dict[str, Any]:
        research = await self.ai.search(insights_search_prompt(company, brief))
        site_text = site.as_prompt_text() if site else ""
        insights = await self.ai.structured(
            insights_extraction_prompt(company, site_text, research, brief),
            PurposeInsights,
            model=self.ai.settings.gemini_search_model,
        )
        evidence = f"{site_text}\n{research}"
        links = {url.rstrip("/") for page in (site.pages if site else []) for url, _ in page.links}
        links |= {page.url.rstrip("/") for page in (site.pages if site else [])}

        def known(url: Optional[str]) -> Optional[str]:
            """Drop links the model made up: they must occur in what it was given."""
            if not url or not url.startswith(("http://", "https://")):
                return None
            return url if url.rstrip("/") in links or url in evidence else None

        record = insights.model_dump()
        for finding in record["findings"]:
            finding["source_url"] = known(finding["source_url"])
        if brief.purpose != SearchPurpose.JOB_SEARCH:
            record["open_roles"] = []
        for role in record["open_roles"]:
            role["url"] = known(role["url"])
        record["careers_url"] = site.careers_url if site else None
        record["purpose"] = brief.purpose.value
        return record

    # --------------------------------- Merging --------------------------------- #

    @staticmethod
    def _to_contact(
        person: ExtractedPerson, site: Optional[SiteReport], website: str, evidence: str
    ) -> Optional[ContactInfo]:
        """Keep a person only if they are real, and tied to this exact company."""
        name = " ".join(person.name.split())
        if person.works_at_this_company != "yes" or len(name) < 3 or _NOT_A_NAME.search(name):
            return None
        on_site = bool(site and site.mentions(name))
        email = extract_first_email(person.email)
        if email and not ((site and email in site.emails) or same_site(email, website)):
            email = None  # an address at some other organisation
        linkedin = person.linkedin_url or ""
        if not _LINKEDIN_PERSON.match(linkedin) or linkedin.split("://")[-1].rstrip("/") not in evidence:
            linkedin = None
        source = person.source_url if person.source_url and person.source_url in evidence else None
        try:
            return ContactInfo(
                name=name,
                title=person.title,
                email=email,
                phone=person.phone,
                linkedin_url=linkedin,
                confidence="confirmed" if on_site else "unconfirmed",
                relevance=person.relevance,
                source_url=source if (source or "").startswith("http") else None,
            )
        except ValidationError as exc:
            logger.debug(f"Skipping contact {name}: {exc}")
            return None

    @staticmethod
    def _set_aside(info: CompanyInfo, data: LeadEnrichmentData, extra: dict, manual_fields: set) -> None:
        """Move details that belong to a wrong website out of the way, without losing them."""
        previous = dict(extra.get("previous_details") or {})
        for name in CONTACT_FIELDS:
            if getattr(info, name) and name not in manual_fields:
                previous[name] = getattr(info, name)
                setattr(info, name, None)
        links = data.social_media or {}
        old_links = {p: url for p, url in links.items() if p not in manual_fields}
        if old_links:
            previous["social_media"] = old_links
            data.social_media = {p: url for p, url in links.items() if p in manual_fields} or None
        old = [c for c in data.decision_makers or [] if c.confidence != "manual"]
        if old:
            previous["decision_makers"] = [c.model_dump(mode="json", exclude_none=True) for c in old]
            data.decision_makers = [c for c in data.decision_makers or [] if c.confidence == "manual"]
        if previous:
            extra["previous_details"] = previous

    @staticmethod
    def _apply_contact(
        info: CompanyInfo, extra: dict, manual_fields: set, found: ExtractedContact, site: Optional[SiteReport]
    ) -> None:
        website = str(info.website or "")
        found_email = extract_first_email(found.email)
        on_site = site.emails if site else []

        def acceptable(email: Optional[str]) -> bool:
            if not email:
                return False
            return email in on_site or same_site(email, website) or email.rsplit("@", 1)[1] in FREE_MAIL

        # (value from the website, value from research)
        options: Dict[str, Tuple[Optional[str], Optional[str]]] = {
            "email": (
                found_email if found_email in on_site else (on_site[0] if on_site else None),
                found_email if acceptable(found_email) else None,
            ),
            "phone": (site.phones[0] if site and site.phones else None, found.phone),
            "address": (None, found.address),
        }
        for name, (official, researched) in options.items():
            if name in manual_fields:
                continue
            current = getattr(info, name)
            if name == "email" and current and not acceptable(current):
                extra.setdefault("previous_details", {})["email"] = current
                current = None
            setattr(info, name, official or current or researched)

    @staticmethod
    def _merge_socials(
        current: Optional[Dict[str, str]], found: ExtractedContact, site: Optional[SiteReport],
        manual_fields: set,
    ) -> Optional[Dict[str, str]]:
        """The user's own links win, then those on the website. Handles, prose and wrong-site links are dropped."""
        merged = {p: url for p, url in (current or {}).items() if p in manual_fields}
        for platform in SOCIAL_FIELDS:
            typed = (current or {}).get(platform) if platform in manual_fields else None
            url = (
                typed
                or (site.socials.get(platform) if site else None)
                or match_social(platform, getattr(found, platform))
                or match_social(platform, (current or {}).get(platform))
            )
            if url:
                merged[platform] = url
        return merged or None

    @staticmethod
    def _merge_people(current: List[ContactInfo], found: List[ContactInfo], extra: dict) -> List[ContactInfo]:
        """Manual contacts first, then new ones.

        If nobody new was found, contacts from an earlier checked run are kept.
        Contacts that were never checked (saved before verification existed) are
        set aside unless this run found them again.
        """
        def key(contact: ContactInfo) -> str:
            return re.sub(r"\W+", "", (contact.name or "").lower())

        kept = [c for c in current if c.confidence == "manual"]
        taken = {key(c) for c in kept}
        kept += [c for c in found if key(c) not in taken] or [
            c for c in current if c.confidence in ("confirmed", "unconfirmed")
        ]
        taken = {key(c) for c in kept}
        dropped = [c for c in current if c.name and key(c) not in taken]
        if dropped:
            extra.setdefault("previous_details", {})["decision_makers"] = [
                c.model_dump(mode="json", exclude_none=True) for c in dropped
            ]
        return kept
