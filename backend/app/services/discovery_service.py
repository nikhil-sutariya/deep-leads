"""
The lead pipeline: refine request -> discover -> dedupe -> save -> enrich.

Shared by the API and scheduled saved searches so both behave the same.
"""
import asyncio
import uuid
from dataclasses import dataclass
from typing import List, Optional

from loguru import logger
from sqlalchemy import select, update

from app.agents.ai_client import AIClient
from app.agents.lead_discovery_agent import LeadDiscoveryAgent
from app.agents.lead_enrichment_agent import LeadEnrichmentAgent
from app.agents.prompt_builder_agent import PromptBuilderAgent
from app.core.database import AsyncSessionLocal
from app.models.lead import LeadDB
from app.models.user import Notification
from app.schemas.lead import DiscoverySummary, Lead, LeadStatus, VerificationStatus
from app.schemas.research import SearchBrief, SearchPurpose
from app.services.lead_service import LeadService

MAX_PARALLEL_ENRICHMENTS = 3

_ai: Optional[AIClient] = None


def _client() -> AIClient:
    global _ai
    if _ai is None:
        _ai = AIClient()
    return _ai


@dataclass
class DiscoveryRun:
    leads: List[LeadDB]
    summary: DiscoverySummary


async def run_discovery(
    db,
    user_id: uuid.UUID,
    query: str,
    max_results: int,
    venture: Optional[str] = None,
    purpose: Optional[SearchPurpose] = None,
) -> DiscoveryRun:
    """Find companies for a request and save the ones the user doesn't have yet."""
    brief = await PromptBuilderAgent(_client()).build_brief(query, max_results, purpose)
    known = await db.execute(
        select(LeadDB.company_name).where(LeadDB.user_id == user_id).order_by(LeadDB.discovered_at)
    )
    known_names = list(known.scalars().all())
    await db.commit()  # don't hold a connection open while the AI works

    result = await LeadDiscoveryAgent(_client()).discover(brief, max_results, known_names)
    new_leads, skipped = await LeadService.filter_new_leads(db, user_id, result.leads)
    saved = await LeadService.bulk_create_leads(
        db, new_leads, user_id=user_id, source_query=query, venture=venture
    )
    logger.info(f"Discovery saved {len(saved)}, duplicates {skipped}, rejected {len(result.rejected)}")
    return DiscoveryRun(
        saved,
        DiscoverySummary(
            purpose=brief.purpose,
            intent_summary=brief.intent_summary,
            duplicates_skipped=skipped,
            rejected=result.rejected,
        ),
    )


async def brief_for(lead: Lead) -> SearchBrief:
    """The lead's brief, rebuilt from its original request if it predates briefs."""
    if lead.search_brief:
        return lead.search_brief
    if lead.source_query and lead.source_query != "manual":
        return await PromptBuilderAgent(_client()).build_brief(lead.source_query, purpose=lead.purpose)
    return PromptBuilderAgent.fallback_brief("", lead.purpose)


async def enrich_by_id(
    lead_id: uuid.UUID, user_id: uuid.UUID, brief: Optional[SearchBrief] = None
) -> Optional[Lead]:
    """Enrich one lead and save it. Returns None if it isn't the user's.

    On failure the lead's previous status is restored and the error re-raised.
    """
    async with AsyncSessionLocal() as db:
        row = await _owned(db, lead_id, user_id)
        if row is None:
            return None
        before = LeadService._db_lead_to_schema(row)
        original_status = row.status
        if original_status in LeadService.PRE_OUTREACH_STATUSES:
            row.status = LeadStatus.ENRICHING
        await db.commit()

    try:
        enriched = await LeadEnrichmentAgent(_client()).enrich_lead(before, brief or await brief_for(before))
    except Exception:
        fallback = original_status
        if fallback == LeadStatus.ENRICHING:
            fallback = LeadStatus.ENRICHED if before.enriched_at else LeadStatus.DISCOVERED
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(LeadDB)
                .where(LeadDB.id == lead_id, LeadDB.status == LeadStatus.ENRICHING)
                .values(status=fallback)
            )
            await db.commit()
        raise

    async with AsyncSessionLocal() as db:
        row = await _owned(db, lead_id, user_id)
        if row is None:
            return None  # deleted while we were working
        LeadService.apply_enrichment_to_db_lead(row, enriched)
        await db.commit()
        await db.refresh(row)
        return LeadService._db_lead_to_schema(row)


async def _owned(db, lead_id: uuid.UUID, user_id: uuid.UUID) -> Optional[LeadDB]:
    result = await db.execute(select(LeadDB).where(LeadDB.id == lead_id, LeadDB.user_id == user_id))
    return result.scalars().first()


async def enrich_many(lead_ids: List[uuid.UUID], user_id: uuid.UUID) -> List[Lead]:
    """Enrich several leads a few at a time. Failures are logged and skipped."""
    gate = asyncio.Semaphore(MAX_PARALLEL_ENRICHMENTS)

    async def one(lead_id: uuid.UUID) -> Optional[Lead]:
        async with gate:
            try:
                return await enrich_by_id(lead_id, user_id)
            except Exception as exc:  # noqa: BLE001 - one bad lead must not stop the rest
                logger.error(f"Enrichment failed for lead {lead_id}: {exc}")
                return None

    return [lead for lead in await asyncio.gather(*(one(i) for i in lead_ids)) if lead]


async def enrich_in_background(lead_ids: List[uuid.UUID], user_id: uuid.UUID) -> None:
    """Enrich freshly discovered leads, then leave the user a notification."""
    leads = await enrich_many(lead_ids, user_id)
    review = sum(l.verification_status == VerificationStatus.NEEDS_REVIEW for l in leads)
    failed = len(lead_ids) - len(leads)
    message = f"Enriched {len(leads) - review} of {len(lead_ids)} new lead(s)"
    if review:
        message += f", {review} need review"
    if failed:
        message += f", {failed} failed"
    async with AsyncSessionLocal() as db:
        db.add(Notification(user_id=user_id, message=message))
        await db.commit()
    logger.info(message)


async def reset_interrupted_enrichments() -> None:
    """Enrichment runs in this process, so a restart leaves leads stuck as 'enriching'."""
    async with AsyncSessionLocal() as db:
        for enriched, status in ((True, LeadStatus.ENRICHED), (False, LeadStatus.DISCOVERED)):
            has_run = LeadDB.enriched_at.isnot(None) if enriched else LeadDB.enriched_at.is_(None)
            await db.execute(
                update(LeadDB).where(LeadDB.status == LeadStatus.ENRICHING, has_run).values(status=status)
            )
        await db.commit()
