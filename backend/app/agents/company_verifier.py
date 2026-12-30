"""
Company Verifier: makes sure we are looking at the right company.

Opens the lead's website, checks it belongs to that company, and if not looks
for the correct one. Enrichment only attaches contacts to a lead after this.
"""
from dataclasses import dataclass, field
from typing import List, Optional

from loguru import logger

from app.agents.ai_client import AIClient, AIProviderError
from app.prompts.enrichment_prompts import (
    assessment_prompt,
    describe_company,
    website_extraction_prompt,
    website_search_prompt,
)
from app.schemas.lead import CompanyInfo, VerificationStatus
from app.schemas.research import CompanyAssessment, SearchBrief, WebsiteCandidates
from app.services.site_inspector import (
    BLOCKED, FREE_MAIL, LIVE, PLACEHOLDER, SiteReport, domain_of, inspect_site, mentions_company, same_site,
)

MAX_CANDIDATES = 3


@dataclass
class Verification:
    status: VerificationStatus
    reason: str
    website: Optional[str] = None          # best known website after checking
    previous_website: Optional[str] = None  # set when the website was corrected
    site: Optional[SiteReport] = None
    assessment: Optional[CompanyAssessment] = None
    # The stored website was wrong or had to be replaced (not just temporarily
    # down), so details saved alongside it cannot be trusted either.
    wrong_identity: bool = False
    rejected: List[str] = field(default_factory=list)

    @property
    def fit_score(self) -> Optional[int]:
        """Only meaningful once we know the page we judged is the right company's."""
        verified = self.status == VerificationStatus.VERIFIED and self.assessment
        return self.assessment.fit_score if verified else None


def company_location(info: CompanyInfo) -> Optional[str]:
    return ", ".join(p for p in (info.city, info.country) if p) or info.location


class CompanyVerifier:
    def __init__(self, ai: AIClient, inspect=inspect_site):
        self.ai = ai
        self.inspect = inspect

    async def verify(
        self, info: CompanyInfo, brief: SearchBrief, subpages: int = 0, website_confirmed: bool = False
    ) -> Verification:
        """Confirm (or correct) a company's website.

        `website_confirmed` means the user vouched for it: never call it wrong or replace it.
        Raises `AIProviderError` if a check could not be carried out at all.
        """
        website = str(info.website) if info.website else None
        problem, wrong_identity, rejected = "No website known", False, []

        if website:
            site = await self.inspect(website, max_subpages=subpages)
            if site.status == BLOCKED:
                return Verification(VerificationStatus.UNVERIFIED, site.detail, website, site=site)
            if site.status == LIVE:
                assessment = await self._assess(info, site, brief)
                if website_confirmed or assessment.same_company == "yes":
                    reason = "You confirmed this website" if website_confirmed else assessment.identity_reason
                    return Verification(
                        VerificationStatus.VERIFIED, reason, website, site=site, assessment=assessment,
                    )
                if assessment.same_company == "unclear":
                    return Verification(
                        VerificationStatus.UNVERIFIED, assessment.identity_reason, website,
                        site=site, assessment=assessment,
                    )
                problem = f"Website belongs to another company: {assessment.identity_reason}"
                wrong_identity = True
            elif website_confirmed:
                return Verification(
                    VerificationStatus.NEEDS_REVIEW, f"The website you confirmed has a problem: {site.detail}",
                    website, site=site,
                )
            else:
                problem = site.detail
                wrong_identity = site.status == PLACEHOLDER
            rejected.append(website)

        corrected = await self._find_website(info, brief, rejected, subpages)
        if corrected:
            logger.info(f"{info.name}: website {website or '(none)'} -> {corrected.website}")
            corrected.previous_website = website
            corrected.wrong_identity = website is not None
            return corrected

        status = VerificationStatus.NEEDS_REVIEW if website else VerificationStatus.UNVERIFIED
        return Verification(status, problem, website, wrong_identity=wrong_identity, rejected=rejected)

    async def _assess(self, info: CompanyInfo, site: SiteReport, brief: SearchBrief) -> CompanyAssessment:
        company = describe_company(info.name, None, company_location(info), info.description or info.industry)
        return await self.ai.structured(
            assessment_prompt(company, site.url, site.as_prompt_text(), brief),
            CompanyAssessment,
            model=self.ai.settings.gemini_search_model,
        )

    async def _find_website(
        self, info: CompanyInfo, brief: SearchBrief, rejected: List[str], subpages: int
    ) -> Optional[Verification]:
        """Search for the right website. Only returns one that passes the same check."""
        company = describe_company(info.name, None, company_location(info), info.description or info.industry)
        tried = list(rejected)

        # A company email is a strong clue to the real domain, and checking it is free.
        email_domain = domain_of(info.email)
        if email_domain and email_domain not in FREE_MAIL:
            match = await self._first_match([email_domain], tried, info, brief, subpages)
            if match:
                return match

        research = await self.ai.search(website_search_prompt(company, tried))
        candidates = await self.ai.structured(website_extraction_prompt(research), WebsiteCandidates)
        return await self._first_match(candidates.urls[:MAX_CANDIDATES], tried, info, brief, subpages)

    async def _first_match(
        self, urls: List[str], tried: List[str], info: CompanyInfo, brief: SearchBrief, subpages: int
    ) -> Optional[Verification]:
        for url in urls:
            if not domain_of(url) or any(same_site(url, t) for t in tried):
                continue
            tried.append(url)
            site = await self.inspect(url, max_subpages=subpages)
            # We went looking for this name, so a site that never uses it is someone else.
            if site.status != LIVE or not mentions_company(site, info.name):
                continue
            try:
                assessment = await self._assess(info, site, brief)
            except AIProviderError as exc:
                logger.warning(f"Could not assess {url}: {exc}")
                continue
            if assessment.same_company == "yes":
                return Verification(
                    VerificationStatus.VERIFIED, assessment.identity_reason, site.url,
                    site=site, assessment=assessment,
                )
        return None
