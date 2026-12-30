"""
Lead service layer for business logic
"""
from typing import List, Optional, Set, Tuple
import re
import uuid
from sqlalchemy.orm import Session
from sqlalchemy import select
from datetime import datetime
from loguru import logger

from app.models.lead import LeadDB
from app.utils.email_sanitize import extract_first_email
from app.schemas.lead import (
    Lead, LeadStatus,
    CompanyInfo, LeadEnrichmentData, LeadUpdate, ContactInfo
)
from app.services.site_inspector import same_site


def contacts_to_json(contacts) -> list:
    """Decision makers as stored in the JSON column (unset fields left out)."""
    return [c.model_dump(mode="json", exclude_none=True) for c in contacts]


class LeadService:
    """Service for managing leads"""

    # Statuses that enrichment may change; later ones belong to the outreach pipeline.
    PRE_OUTREACH_STATUSES = (LeadStatus.DISCOVERED, LeadStatus.ENRICHING, LeadStatus.ENRICHED)

    @staticmethod
    async def create_lead(
        db: Session,
        lead: Lead,
        user_id: Optional[uuid.UUID] = None,
        source_query: Optional[str] = None,
        venture: Optional[str] = None,
    ) -> LeadDB:
        """Create a new lead in database"""
        
        db_lead = LeadDB(
            user_id=user_id,
            company_name=lead.company_info.name,
            website=str(lead.company_info.website) if lead.company_info.website else None,
            description=lead.company_info.description,
            industry=lead.company_info.industry,
            employee_count=lead.company_info.employee_count,
            phone=lead.company_info.phone,
            email=lead.company_info.email,
            address=lead.company_info.address,
            location=lead.company_info.location,
            city=lead.company_info.city,
            country=lead.company_info.country,
            funding_stage=lead.company_info.funding_stage,
            funding_amount_millions=lead.company_info.funding_amount_millions,
            founded_year=lead.company_info.founded_year,
            tech_stack=lead.company_info.tech_stack,
            status=lead.status,
            discovered_at=lead.discovered_at,
            notes=lead.notes,
            source_query=source_query or getattr(lead, "source_query", None),
            venture=venture or getattr(lead, "venture", None),
            purpose=lead.purpose.value if lead.purpose else None,
            search_brief=lead.search_brief.model_dump(mode="json") if lead.search_brief else None,
            fit_score=lead.fit_score,
            verification_status=lead.verification_status.value if lead.verification_status else None,
        )

        if lead.enrichment_data:
            db_lead.social_media = lead.enrichment_data.social_media
            db_lead.additional_data = lead.enrichment_data.additional_data

            if lead.enrichment_data.decision_makers:
                db_lead.decision_makers = contacts_to_json(lead.enrichment_data.decision_makers)
                db_lead.enriched_at = datetime.utcnow()

        db.add(db_lead)
        await db.commit()
        await db.refresh(db_lead)

        return db_lead
    
    @staticmethod
    async def create_manual_lead(
        db: Session,
        payload,
        user_id: Optional[uuid.UUID] = None,
    ) -> LeadDB:
        """Create a hand-entered lead from a `LeadManualCreate` payload.

        Only `company_name` is required; messy values (e.g. a website without a
        protocol) are stored as-is and can be cleaned up later via edit/enrich.
        """
        decision_makers = None
        if payload.decision_makers:
            decision_makers = [
                {
                    "name": dm.name or None,
                    "title": dm.title or None,
                    "email": extract_first_email(dm.email) if dm.email else None,
                    "linkedin_url": dm.linkedin_url or None,
                    "phone": dm.phone or None,
                    "confidence": "manual",
                }
                for dm in payload.decision_makers
                if any([dm.name, dm.title, dm.email, dm.linkedin_url, dm.phone])
            ] or None

        has_contact = bool(
            payload.email or payload.phone or decision_makers
        )

        db_lead = LeadDB(
            user_id=user_id,
            company_name=payload.company_name,
            website=payload.website or None,
            description=payload.description,
            industry=payload.industry,
            employee_count=payload.employee_count,
            phone=payload.phone,
            email=extract_first_email(payload.email) if payload.email else None,
            address=payload.address,
            location=payload.location,
            city=payload.city,
            country=payload.country,
            funding_stage=payload.funding_stage,
            funding_amount_millions=payload.funding_amount_millions,
            founded_year=payload.founded_year,
            tech_stack=payload.tech_stack,
            status=LeadStatus.ENRICHED if has_contact else LeadStatus.DISCOVERED,
            discovered_at=datetime.utcnow(),
            notes=payload.notes,
            source_query="manual",
            venture=payload.venture,
            decision_makers=decision_makers,
            social_media=payload.social_media or None,
            additional_data={
                "manual_fields": [f for f in ("phone", "email", "address") if getattr(payload, f)]
            },
            enriched_at=datetime.utcnow() if has_contact else None,
        )

        db.add(db_lead)
        await db.commit()
        await db.refresh(db_lead)
        return db_lead

    @staticmethod
    def apply_manual_update(db_lead: LeadDB, body: LeadUpdate) -> None:
        """Apply the user's corrections and remember them so enrichment keeps them.

        Clearing a field also clears its protection, so enrichment may fill it again.
        Raises `ValueError` with a user-facing message if a value can't be used.
        """
        sent = body.model_fields_set
        extra = dict(db_lead.additional_data or {})
        manual = set(extra.get("manual_fields") or [])

        def protect(name: str, value) -> None:
            manual.add(name) if value else manual.discard(name)

        if "company_name" in sent:
            name = (body.company_name or "").strip()
            if not name:
                raise ValueError("Company name can't be empty")
            db_lead.company_name = name

        if "website" in sent:
            typed = (body.website or "").strip()
            website = CompanyInfo(name="_", website=typed).website
            if typed and website is None:
                raise ValueError("That website address isn't valid")
            website = str(website) if website else None
            if (website or "").rstrip("/") != (db_lead.website or "").rstrip("/"):
                if db_lead.website and not same_site(website, db_lead.website):
                    # Unprotected details came from the old site; enrichment sets them aside.
                    extra["replaced_website"] = db_lead.website
                db_lead.website = website
                db_lead.verification_status = None
                db_lead.fit_score = None
                protect("website", website)
        if body.website_confirmed is not None:
            protect("website", body.website_confirmed and db_lead.website)

        for name in ("email", "phone", "address"):
            if name in sent:
                value = (getattr(body, name) or "").strip() or None
                if value != getattr(db_lead, name):
                    setattr(db_lead, name, value)
                    protect(name, value)

        if body.social_media is not None:
            links = dict(db_lead.social_media or {})
            for platform, typed in body.social_media.items():
                url = CompanyInfo(name="_", website=typed).website
                if (typed or "").strip() and url is None:
                    raise ValueError(f"That {platform} link isn't valid")
                url = str(url) if url else None
                if url != links.get(platform):
                    protect(platform, url)
                    links.pop(platform, None)
                    if url:
                        links[platform] = url
            db_lead.social_media = links or None

        # Enrichment never writes these, so they need no protection.
        place = (db_lead.city, db_lead.country)
        for name in ("description", "industry", "funding_stage", "location", "city", "country", "venture", "notes"):
            if name in sent:
                setattr(db_lead, name, (getattr(body, name) or "").strip() or None)
        for name in ("employee_count", "founded_year", "funding_amount_millions"):
            if name in sent:
                setattr(db_lead, name, getattr(body, name))
        if "tech_stack" in sent:
            db_lead.tech_stack = [t.strip() for t in body.tech_stack or [] if t.strip()] or None
        if (db_lead.city, db_lead.country) != place and "location" not in sent:
            db_lead.location = ", ".join(p for p in (db_lead.city, db_lead.country) if p) or None

        if body.decision_makers is not None:
            fields = ("name", "title", "email", "linkedin_url", "phone")
            existing = {
                tuple((dm.get(f) or "").rstrip("/") for f in fields): dm for dm in db_lead.decision_makers or []
            }
            contacts = []
            for dm in body.decision_makers:
                values = {f: getattr(dm, f).strip() for f in fields if (getattr(dm, f) or "").strip()}
                if values:
                    unchanged = existing.get(tuple(values.get(f, "").rstrip("/") for f in fields))
                    contacts.append(unchanged or {**values, "confidence": "manual"})
            db_lead.decision_makers = contacts

        extra["manual_fields"] = sorted(manual)
        db_lead.additional_data = extra

        if db_lead.email or db_lead.phone or db_lead.decision_makers:
            db_lead.enriched_at = db_lead.enriched_at or datetime.utcnow()
            if db_lead.status == LeadStatus.DISCOVERED:
                db_lead.status = LeadStatus.ENRICHED

    @staticmethod
    def apply_enrichment_to_db_lead(db_lead: LeadDB, lead: Lead) -> None:
        """Save the enrichment agent's result onto a `LeadDB` row in-place.

        The agent has already decided what to keep, so values are copied as they
        are, including ones it cleared. A lead that is further along than
        "enriched" (contacted, responded...) keeps its status.
        """
        ci, ed = lead.company_info, lead.enrichment_data
        db_lead.website = str(ci.website) if ci.website else None
        db_lead.phone = ci.phone
        db_lead.email = ci.email
        db_lead.address = ci.address
        db_lead.purpose = lead.purpose.value if lead.purpose else None
        db_lead.search_brief = lead.search_brief.model_dump(mode="json") if lead.search_brief else None
        db_lead.fit_score = lead.fit_score
        db_lead.verification_status = lead.verification_status.value if lead.verification_status else None
        db_lead.social_media = ed.social_media if ed else None
        db_lead.additional_data = ed.additional_data if ed else None
        db_lead.decision_makers = contacts_to_json((ed and ed.decision_makers) or [])

        if db_lead.status in LeadService.PRE_OUTREACH_STATUSES:
            db_lead.status = lead.status
        db_lead.enriched_at = datetime.utcnow() if lead.status == LeadStatus.ENRICHED else None

    @staticmethod
    async def bulk_create_leads(
        db: Session,
        leads: List[Lead],
        user_id: Optional[uuid.UUID] = None,
        source_query: Optional[str] = None,
        venture: Optional[str] = None,
    ) -> List[LeadDB]:
        """Bulk create leads"""

        db_leads = []
        for lead in leads:
            try:
                db_lead = await LeadService.create_lead(
                    db, lead, user_id=user_id, source_query=source_query, venture=venture
                )
                db_leads.append(db_lead)
            except Exception as e:
                logger.error(f"Error creating lead {lead.company_info.name}: {e}")
                continue
        
        return db_leads
    
    # ------------------------------ Dedup helpers --------------------------- #

    @staticmethod
    def normalize_domain(website: Optional[str]) -> Optional[str]:
        """Reduce a website/URL to a comparable bare domain (no scheme/www/path)."""
        if not website:
            return None
        w = website.strip().lower()
        w = re.sub(r"^https?://", "", w)
        w = re.sub(r"^www\.", "", w)
        w = w.split("/")[0].split("?")[0].strip()
        return w or None

    @staticmethod
    def _norm_name(name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        n = re.sub(r"[^a-z0-9]", "", name.lower())
        # Drop common suffixes so "Acme Inc" == "Acme"
        for suf in ("inc", "llc", "ltd", "corp", "co", "gmbh", "limited"):
            if n.endswith(suf):
                n = n[: -len(suf)]
        return n or None

    @staticmethod
    async def get_existing_identities(db, user_id: uuid.UUID) -> Tuple[Set[str], Set[str]]:
        """Return (domains, normalized-names) of the user's existing leads for dedup."""
        result = await db.execute(
            select(LeadDB.company_name, LeadDB.website).where(LeadDB.user_id == user_id)
        )
        domains: Set[str] = set()
        names: Set[str] = set()
        for company_name, website in result.all():
            d = LeadService.normalize_domain(website)
            if d:
                domains.add(d)
            n = LeadService._norm_name(company_name)
            if n:
                names.add(n)
        return domains, names

    @staticmethod
    async def filter_new_leads(
        db, user_id: uuid.UUID, leads: List[Lead]
    ) -> Tuple[List[Lead], int]:
        """Drop leads that duplicate existing ones (by domain or name) or each other.

        Returns (new_leads, duplicates_skipped).
        """
        domains, names = await LeadService.get_existing_identities(db, user_id)
        new_leads: List[Lead] = []
        skipped = 0
        for lead in leads:
            ci = lead.company_info
            d = LeadService.normalize_domain(str(ci.website) if ci.website else None)
            n = LeadService._norm_name(ci.name)
            if (d and d in domains) or (n and n in names):
                skipped += 1
                continue
            new_leads.append(lead)
            if d:
                domains.add(d)
            if n:
                names.add(n)
        return new_leads, skipped

    @staticmethod
    def _db_lead_to_schema(db_lead: LeadDB) -> Lead:
        """Convert database lead to schema"""

        company_info = CompanyInfo(
            name=db_lead.company_name,
            website=db_lead.website,
            description=db_lead.description,
            industry=db_lead.industry,
            employee_count=db_lead.employee_count,
            phone=db_lead.phone,
            email=db_lead.email,
            address=db_lead.address,
            location=db_lead.location,
            city=db_lead.city,
            country=db_lead.country,
            funding_stage=db_lead.funding_stage,
            funding_amount_millions=db_lead.funding_amount_millions,
            founded_year=db_lead.founded_year,
            tech_stack=db_lead.tech_stack,
        )

        decision_makers = None
        if db_lead.decision_makers:
            decision_makers = [
                ContactInfo(
                    name=dm.get("name"),
                    title=dm.get("title"),
                    email=extract_first_email(dm.get("email")),
                    linkedin_url=dm.get("linkedin_url"),
                    phone=dm.get("phone"),
                    confidence=dm.get("confidence"),
                    relevance=dm.get("relevance"),
                    source_url=dm.get("source_url"),
                )
                for dm in db_lead.decision_makers
            ]

        enrichment_data = None
        if decision_makers or db_lead.social_media or db_lead.additional_data:
            enrichment_data = LeadEnrichmentData(
                decision_makers=decision_makers,
                social_media=db_lead.social_media,
                additional_data=db_lead.additional_data,
            )

        return Lead(
            id=db_lead.id,
            company_info=company_info,
            enrichment_data=enrichment_data,
            status=db_lead.status,
            discovered_at=db_lead.discovered_at,
            enriched_at=db_lead.enriched_at,
            last_contacted_at=db_lead.last_contacted_at,
            notes=db_lead.notes,
            venture=db_lead.venture,
            source_query=db_lead.source_query,
            purpose=db_lead.purpose,
            search_brief=db_lead.search_brief,
            fit_score=db_lead.fit_score,
            verification_status=db_lead.verification_status,
        )

