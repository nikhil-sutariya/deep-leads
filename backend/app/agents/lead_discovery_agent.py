"""
Lead Discovery Agent: finds companies for a `SearchBrief` and checks each one.

Search results are treated as suggestions. A company is only returned once its
website has been checked and it fits what the user asked for.
"""
import asyncio
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Union

from loguru import logger
from pydantic import ValidationError

from app.agents.ai_client import AIClient, AIProviderError
from app.agents.company_verifier import CompanyVerifier, Verification
from app.prompts.lead_discovery_prompts import (
    build_extraction_prompt,
    build_follow_up_discovery_prompt,
)
from app.schemas.lead import (
    CompanyInfo, FundingStage, Lead, LeadEnrichmentData, RejectedCompany, VerificationStatus,
)
from app.schemas.research import ExtractedCompanies, ExtractedCompany, SearchBrief
from app.services.site_inspector import domain_of
from app.utils.email_sanitize import extract_first_email

MAX_PASSES = 3
MIN_FIT_SCORE = 40
MAX_PARALLEL_CHECKS = 6
MAX_EXCLUDED_NAMES = 150


@dataclass
class DiscoveryResult:
    leads: List[Lead] = field(default_factory=list)
    rejected: List[RejectedCompany] = field(default_factory=list)


def name_key(name: Optional[str]) -> str:
    return re.sub(r"[\W_]+", "", (name or "").lower())


def normalize_funding_stage(value: Optional[str]) -> Optional[str]:
    """Map free text ('pre-seed round', 'SeriesA') onto a FundingStage, else None."""
    key = re.sub(r"[^a-z]", "", (value or "").lower())
    for stage in FundingStage:
        if stage != FundingStage.UNKNOWN and key.startswith(re.sub(r"[^a-z]", "", stage.value.lower())):
            return stage.value
    return FundingStage.SERIES_C_PLUS.value if re.match(r"series[d-z]", key) else None


def to_company_info(raw: ExtractedCompany) -> CompanyInfo:
    data = raw.model_dump(exclude={"capabilities"})
    data["tech_stack"] = raw.capabilities or None
    data["funding_stage"] = normalize_funding_stage(raw.funding_stage)
    data["email"] = extract_first_email(raw.email)
    return CompanyInfo(**data)


def verification_record(check: Verification) -> dict:
    """JSON stored on the lead so the UI can show why we trust it (or don't)."""
    assessment = check.assessment if check.fit_score is not None else None
    return {
        "reason": check.reason,
        "previous_website": check.previous_website,
        "what_they_do": assessment.what_they_do if assessment else None,
        "fit_reason": assessment.fit_reason if assessment else None,
    }


class LeadDiscoveryAgent:
    def __init__(self, ai: Optional[AIClient] = None, verifier: Optional[CompanyVerifier] = None):
        self.ai = ai or AIClient()
        self.verifier = verifier or CompanyVerifier(self.ai)

    async def discover(
        self, brief: SearchBrief, max_results: int, known_names: Iterable[str] = ()
    ) -> DiscoveryResult:
        """Search in up to `MAX_PASSES` rounds until enough good companies are found.

        Raises `AIProviderError` if the first search fails, so an outage is never
        reported as "no companies found".
        """
        result = DiscoveryResult()
        reviewed = list(known_names)[-MAX_EXCLUDED_NAMES:]
        seen = {name_key(n) for n in reviewed}
        seen_domains = set()

        for attempt in range(1, MAX_PASSES + 1):
            remaining = max_results - len(result.leads)
            prompt = build_follow_up_discovery_prompt(brief.discovery_prompt, reviewed, remaining)
            try:
                companies = await self._search(prompt)
            except AIProviderError as exc:
                if attempt == 1:
                    raise
                logger.warning(f"Discovery pass {attempt} failed, keeping earlier results: {exc}")
                break

            fresh = []
            for company in companies:
                key, domain = name_key(company.name), domain_of(str(company.website or ""))
                if not key or key in seen or (domain and domain in seen_domains):
                    continue
                seen.add(key)
                if domain:
                    seen_domains.add(domain)
                reviewed.append(company.name)
                fresh.append(company)
            if not fresh:
                break

            before = len(result.leads)
            for outcome in await self._check_all(fresh, brief):
                if isinstance(outcome, RejectedCompany):
                    result.rejected.append(outcome)
                    continue
                # A corrected website can turn out to be a company we already have.
                final = domain_of(str(outcome.company_info.website or ""))
                taken = {domain_of(str(l.company_info.website or "")) for l in result.leads} - {None}
                if final not in taken:
                    result.leads.append(outcome)
            logger.info(
                f"Discovery pass {attempt}: {len(companies)} found, {len(fresh)} new, "
                f"{len(result.leads) - before} accepted"
            )
            if len(result.leads) >= max_results:
                break

        result.leads.sort(key=lambda l: l.fit_score if l.fit_score is not None else -1, reverse=True)
        result.leads = result.leads[:max_results]
        return result

    async def _search(self, prompt: str) -> List[CompanyInfo]:
        research = await self.ai.search(prompt)
        extracted = await self.ai.structured(build_extraction_prompt(research), ExtractedCompanies)
        companies = []
        for raw in extracted.companies:
            try:
                companies.append(to_company_info(raw))
            except ValidationError as exc:
                logger.warning(f"Skipping malformed company {raw.name!r}: {exc}")
        return companies

    async def _check_all(self, companies: List[CompanyInfo], brief: SearchBrief):
        gate = asyncio.Semaphore(MAX_PARALLEL_CHECKS)

        async def guarded(company: CompanyInfo):
            async with gate:
                return await self._check(company, brief)

        return await asyncio.gather(*(guarded(c) for c in companies))

    async def _check(self, company: CompanyInfo, brief: SearchBrief) -> Union[Lead, RejectedCompany]:
        try:
            check = await self.verifier.verify(company, brief)
        except AIProviderError as exc:
            logger.warning(f"Could not verify {company.name}: {exc}")
            check = Verification(
                VerificationStatus.UNVERIFIED, "The check could not be completed",
                str(company.website) if company.website else None,
            )

        if check.status == VerificationStatus.NEEDS_REVIEW:
            return RejectedCompany(name=company.name, reason=check.reason)
        fit = check.fit_score
        if fit is not None and fit < MIN_FIT_SCORE:
            return RejectedCompany(name=company.name, reason=f"Not a match: {check.assessment.fit_reason}")

        if check.wrong_identity:
            # Details that came with the wrong website are not trustworthy.
            company.email = company.phone = company.address = None
        if check.website:
            company = company.model_copy(update={"website": CompanyInfo(name="_", website=check.website).website})
        return Lead(
            company_info=company,
            enrichment_data=LeadEnrichmentData(additional_data={"verification": verification_record(check)}),
            purpose=brief.purpose,
            search_brief=brief,
            fit_score=fit,
            verification_status=check.status,
        )
