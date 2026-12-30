"""
API endpoints for lead management
"""
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete
from loguru import logger

from app.core.database import get_db
from app.schemas.lead import (
    LeadDiscoveryRequest,
    Lead,
    LeadManualCreate,
    LeadResponse,
    LeadListResponse,
    LeadStatus,
    LeadEnvelope,
    LeadListEnvelope,
    LeadUpdate,
    CampaignStatus,
    VerificationStatus,
)
from app.schemas.research import SearchPurpose
from app.schemas.user import CurrentUser
from app.api.deps.auth_deps import get_current_user
from app.services.lead_service import LeadService, contacts_to_json
from app.agents.ai_client import AIProviderError
from app.services.discovery_service import (
    enrich_by_id, enrich_in_background, enrich_many, run_discovery,
)
from app.messages.leads import InfoMessage, ErrorMessage
from app.models.lead import LeadDB, CampaignDB, CampaignEmailDB, CampaignAttachmentDB
from app.services.campaign_service import get_lead_campaign_history

router = APIRouter()


def _ensure_lead_owner(db_lead: Optional[LeadDB], user_id: uuid.UUID) -> None:
    """404 if missing or not owned by user (do not reveal other users' leads)."""
    if db_lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if db_lead.user_id is None or db_lead.user_id != user_id:
        raise HTTPException(status_code=404, detail="Lead not found")


@router.post("", response_model=LeadEnvelope)
async def create_lead_manual(
    payload: LeadManualCreate,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a lead manually. Only `company_name` is required."""
    try:
        db_lead = await LeadService.create_manual_lead(db, payload, user_id=current_user.id)
        lead = LeadService._db_lead_to_schema(db_lead)
        return {
            "success": True,
            "message": InfoMessage.lead_created,
            "data": {"lead": lead},
        }
    except Exception as e:
        logger.error(f"Error creating manual lead: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)


@router.post("/discover", response_model=LeadListEnvelope)
async def discover_leads(
    request: LeadDiscoveryRequest,
    background_tasks: BackgroundTasks,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Discover companies from a free-form description, for any purpose.

    1. The request is refined into a search brief, including WHY the user wants
       these companies (job search, sales, partnership...).
    2. Companies are researched on the web; each one's website is opened to
       confirm it is real, is the right company, and fits the request.
    3. New companies are saved. With `auto_enrich`, they are then enriched in
       the background for the same purpose.
    """
    try:
        run = await run_discovery(
            db,
            current_user.id,
            request.query,
            request.max_results,
            venture=request.venture,
            purpose=request.purpose,
        )
        if request.auto_enrich and run.leads:
            for row in run.leads:
                row.status = LeadStatus.ENRICHING
            await db.commit()
            background_tasks.add_task(
                enrich_in_background, [row.id for row in run.leads], current_user.id
            )

        notes = []
        if run.summary.duplicates_skipped:
            notes.append(f"{run.summary.duplicates_skipped} duplicates skipped")
        if run.summary.rejected:
            notes.append(f"{len(run.summary.rejected)} filtered out")
        message = f"Discovered {len(run.leads)} new leads" + (f" ({', '.join(notes)})" if notes else "")

        return {
            "success": True,
            "message": message,
            "data": {
                "leads": [LeadService._db_lead_to_schema(row) for row in run.leads],
                "total": len(run.leads),
                "page": 1,
                "page_size": len(run.leads),
                "search": run.summary,
            },
        }

    except AIProviderError as e:
        logger.error(f"Lead discovery failed at the AI provider: {e}")
        raise HTTPException(status_code=502, detail=ErrorMessage.ai_unavailable)
    except Exception as e:
        logger.error(f"Error in lead discovery: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)


@router.get("", response_model=LeadListEnvelope)
async def get_leads(
    skip: int = 0,
    limit: int = 50,
    status: Optional[LeadStatus] = None,
    venture: Optional[str] = None,
    purpose: Optional[SearchPurpose] = None,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Get list of leads with optional filters
    """
    try:
        query = (
            select(LeadDB)
            .where(LeadDB.user_id == current_user.id)
            .order_by(LeadDB.discovered_at.desc())
        )
        if status:
            query = query.where(LeadDB.status == status)
        if venture:
            query = query.where(LeadDB.venture == venture)
        if purpose:
            query = query.where(LeadDB.purpose == purpose.value)
        query = query.offset(skip).limit(limit)
        result = await db.execute(query)
        db_rows = result.scalars().all()
        leads = [LeadService._db_lead_to_schema(row) for row in db_rows]

        # total count
        count_q = select(func.count()).select_from(LeadDB).where(LeadDB.user_id == current_user.id)
        if status:
            count_q = count_q.where(LeadDB.status == status)
        if venture:
            count_q = count_q.where(LeadDB.venture == venture)
        if purpose:
            count_q = count_q.where(LeadDB.purpose == purpose.value)
        total = (await db.execute(count_q)).scalar_one()
        
        return {
            "success": True,
            "message": InfoMessage.leads_fetched,
            "data": {
                "leads": leads,
                "total": total,
                "page": skip // limit + 1,
                "page_size": limit
            }
        }
        
    except Exception as e:
        logger.error(f"Error getting leads: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)


@router.get("/ventures")
async def list_ventures(
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Distinct venture tags for the current user's leads."""
    result = await db.execute(
        select(LeadDB.venture, func.count())
        .where(LeadDB.user_id == current_user.id, LeadDB.venture.isnot(None))
        .group_by(LeadDB.venture)
        .order_by(LeadDB.venture)
    )
    return [{"venture": row[0], "count": row[1]} for row in result.all()]


@router.get("/{lead_id}/campaigns")
async def get_lead_campaigns(
    lead_id: str,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    lead_uuid = uuid.UUID(lead_id)
    result = await db.execute(
        select(LeadDB).where(LeadDB.id == lead_uuid, LeadDB.user_id == current_user.id)
    )
    if not result.scalars().first():
        raise HTTPException(status_code=404, detail="Lead not found")

    history = await get_lead_campaign_history(db, lead_uuid, current_user.id)
    return {"success": True, "data": history}


@router.get("/{lead_id}", response_model=LeadEnvelope)
async def get_lead(lead_id: str, current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    Get a specific lead by ID
    """
    try:
        lead_uuid = uuid.UUID(lead_id)
        result = await db.execute(
            select(LeadDB).where(LeadDB.id == lead_uuid, LeadDB.user_id == current_user.id)
        )
        db_lead = result.scalars().first()
        lead = LeadService._db_lead_to_schema(db_lead) if db_lead else None
        
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        
        return {
            "success": True,
            "message": InfoMessage.lead_fetched,
            "data": {
                "lead": lead
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting lead {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)


@router.post("/{lead_id}/enrich", response_model=LeadEnvelope)
async def enrich_lead(lead_id: str, current_user: CurrentUser = Depends(get_current_user)):
    """
    Enrich one lead for the purpose it was found for.

    First confirms the company's identity on its own website, correcting the
    website if needed. If that fails the lead is marked `needs_review` and no
    contacts are added. Otherwise adds company contacts, people to talk to and
    findings relevant to the purpose. Manually entered details are kept.
    """
    try:
        lead_uuid = uuid.UUID(lead_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Lead not found")
    try:
        lead = await enrich_by_id(lead_uuid, current_user.id)
    except AIProviderError as e:
        logger.error(f"Enriching lead {lead_id} failed at the AI provider: {e}")
        raise HTTPException(status_code=502, detail=ErrorMessage.ai_unavailable)
    except Exception as e:
        logger.error(f"Error enriching lead {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    needs_review = lead.verification_status == VerificationStatus.NEEDS_REVIEW
    message = InfoMessage.lead_needs_review if needs_review else InfoMessage.lead_enriched
    return {"success": True, "message": message, "data": {"lead": lead}}


@router.post("/batch-enrich", response_model=LeadListEnvelope)
async def batch_enrich_leads(
    lead_ids: List[str],
    current_user: CurrentUser = Depends(get_current_user),
):
    """Enrich up to 10 leads. See `/leads/{id}/enrich` for what is filled in."""
    if len(lead_ids) > 10:
        raise HTTPException(status_code=400, detail=ErrorMessage.max_leads_enrich_batch)
    try:
        ids = [uuid.UUID(i) for i in dict.fromkeys(lead_ids)]
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid lead id")

    leads = await enrich_many(ids, current_user.id)
    return {
        "success": True,
        "message": InfoMessage.batch_enrichment_complete,
        "data": {"leads": leads, "total": len(leads), "page": 1, "page_size": len(leads)},
    }


@router.patch("/{lead_id}", response_model=LeadEnvelope)
async def patch_lead(
    lead_id: str,
    body: LeadUpdate,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Correct any of a lead's details by hand.

    Corrected contact details, social links, people and website are kept by
    later enrichment.
    """
    try:
        lead_uuid = uuid.UUID(lead_id)
        result = await db.execute(select(LeadDB).where(LeadDB.id == lead_uuid))
        db_lead = result.scalars().first()
        _ensure_lead_owner(db_lead, current_user.id)

        # Enrichment saves over the whole lead when it finishes, which would undo this edit.
        if db_lead.status == LeadStatus.ENRICHING:
            raise HTTPException(status_code=409, detail=ErrorMessage.lead_enriching)
        try:
            LeadService.apply_manual_update(db_lead, body)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        await db.commit()
        await db.refresh(db_lead)

        return {
            "success": True,
            "message": InfoMessage.lead_updated,
            "data": {"lead": LeadService._db_lead_to_schema(db_lead)},
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating lead {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)


@router.put("/{lead_id}", response_model=LeadEnvelope)
async def update_lead(
    lead_id: str,
    lead: Lead,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Update a lead's information
    """
    try:
        lead_uuid = uuid.UUID(lead_id)
        result = await db.execute(select(LeadDB).where(LeadDB.id == lead_uuid))
        db_lead = result.scalars().first()
        _ensure_lead_owner(db_lead, current_user.id)
        
        if lead.company_info:
            db_lead.company_name = lead.company_info.name
            db_lead.website = str(lead.company_info.website) if lead.company_info.website else None
            db_lead.description = lead.company_info.description
            db_lead.industry = lead.company_info.industry
            db_lead.employee_count = lead.company_info.employee_count
            db_lead.phone = lead.company_info.phone
            db_lead.email = lead.company_info.email
            db_lead.address = lead.company_info.address
            db_lead.location = lead.company_info.location
            db_lead.city = lead.company_info.city
            db_lead.country = lead.company_info.country
            db_lead.funding_stage = lead.company_info.funding_stage
            db_lead.funding_amount_millions = lead.company_info.funding_amount_millions
            db_lead.founded_year = lead.company_info.founded_year
            db_lead.tech_stack = lead.company_info.tech_stack
        db_lead.status = lead.status
        db_lead.notes = lead.notes

        if lead.enrichment_data:
            db_lead.social_media = lead.enrichment_data.social_media
            db_lead.additional_data = lead.enrichment_data.additional_data
            if lead.enrichment_data.decision_makers is not None:
                db_lead.decision_makers = contacts_to_json(lead.enrichment_data.decision_makers)
                db_lead.enriched_at = db_lead.enriched_at or datetime.utcnow()
        await db.commit()
        await db.refresh(db_lead)
        updated_lead = LeadService._db_lead_to_schema(db_lead)
        
        return {
            "success": True,
            "message": InfoMessage.lead_updated,
            "data": {
                "lead": updated_lead,

            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating lead {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)


@router.delete("/{lead_id}")
async def delete_lead(lead_id: str, current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    Delete a lead together with its campaign emails (and their email-specific
    attachments). Campaign stat counters are stored on the campaign, so totals
    already sent/opened are unaffected.

    Refused with 409 while the lead still has unsent emails in a running
    campaign — pause the campaign first, same as deleting a campaign.
    """
    try:
        try:
            lead_uuid = uuid.UUID(lead_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Lead not found")

        result = await db.execute(select(LeadDB).where(LeadDB.id == lead_uuid))
        db_lead = result.scalars().first()
        _ensure_lead_owner(db_lead, current_user.id)

        pending_running = await db.scalar(
            select(func.count(CampaignEmailDB.id))
            .join(CampaignDB, CampaignDB.id == CampaignEmailDB.campaign_id)
            .where(
                CampaignEmailDB.lead_id == lead_uuid,
                CampaignEmailDB.sent_at.is_(None),
                CampaignDB.status == CampaignStatus.RUNNING,
            )
        )
        if pending_running:
            raise HTTPException(status_code=409, detail=ErrorMessage.lead_in_running_campaign)

        email_ids = select(CampaignEmailDB.id).where(CampaignEmailDB.lead_id == lead_uuid)

        # Email-specific attachments: remove files from disk, then the rows
        att_result = await db.execute(
            select(CampaignAttachmentDB).where(CampaignAttachmentDB.email_id.in_(email_ids))
        )
        attachment_paths = [a.stored_path for a in att_result.scalars().all()]
        await db.execute(
            delete(CampaignAttachmentDB).where(CampaignAttachmentDB.email_id.in_(email_ids))
        )
        await db.execute(delete(CampaignEmailDB).where(CampaignEmailDB.lead_id == lead_uuid))
        await db.delete(db_lead)
        await db.commit()

        for path in attachment_paths:
            try:
                Path(path).unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f"Could not delete attachment file {path}: {e}")

        logger.info(f"Deleted lead {lead_id} for user {current_user.id}")
        return {"success": True, "message": InfoMessage.lead_deleted, "data": None}

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"Error deleting lead {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=ErrorMessage.server_error)

