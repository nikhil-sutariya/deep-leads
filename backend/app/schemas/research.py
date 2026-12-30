"""
Schemas exchanged between the discovery / enrichment agents and the AI models.

These are passed to Gemini as response schemas, so keep them free of `Dict`
fields and custom validators.
"""
from enum import Enum
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class SearchPurpose(str, Enum):
    """Why the user is looking for these companies."""
    JOB_SEARCH = "job_search"
    SALES = "sales"
    PARTNERSHIP = "partnership"
    OTHER = "other"


class SearchBrief(BaseModel):
    """The user's request, refined. Carried through discovery and enrichment."""
    purpose: SearchPurpose = Field(description="Why the user wants these companies")
    intent_summary: str = Field(description="1-2 sentence plain-English summary of the search")
    user_context: str = Field(
        description="What the user offers or brings: product, service, skills or background. Empty if not stated."
    )
    discovery_prompt: str = Field(description="Full self-contained prompt for the web research agent")
    fit_criteria: List[str] = Field(description="3-6 checkable criteria that make a company a good match")
    exclusions: List[str] = Field(description="Kinds of companies to leave out")
    target_roles: List[str] = Field(description="3-6 job titles worth contacting for this purpose")
    research_points: List[str] = Field(description="3-5 things worth knowing about each company for this purpose")


class CompanyAssessment(BaseModel):
    """Does this website belong to the company, and does the company fit?"""
    same_company: Literal["yes", "no", "unclear"]
    identity_reason: str = Field(description="One sentence citing what on the page decided it")
    official_name: Optional[str] = None
    what_they_do: Optional[str] = Field(None, description="One factual sentence from the website")
    location: Optional[str] = Field(None, description="Where the website says the company is based")
    fit_score: int = Field(description="0-100, how well the company meets the search criteria")
    fit_reason: str = Field(description="One sentence explaining the score")


class ExtractedCompany(BaseModel):
    name: str
    website: Optional[str] = None
    description: Optional[str] = None
    industry: Optional[str] = None
    employee_count: Optional[int] = Field(None, description="Lower bound if only a range is known")
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    location: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    funding_stage: Optional[str] = None
    funding_amount_millions: Optional[float] = Field(None, description="Total raised, in millions of USD")
    founded_year: Optional[int] = None
    capabilities: List[str] = Field(default_factory=list, description="Products, services or tech focus")


class ExtractedCompanies(BaseModel):
    companies: List[ExtractedCompany]


class WebsiteCandidates(BaseModel):
    urls: List[str] = Field(description="Possible official websites, best first. Empty if none found.")


class ExtractedContact(BaseModel):
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    linkedin: Optional[str] = None
    twitter: Optional[str] = None
    facebook: Optional[str] = None
    instagram: Optional[str] = None
    youtube: Optional[str] = None
    github: Optional[str] = None


class ExtractedPerson(BaseModel):
    name: str = Field(description="The person's actual full name, never a job title")
    title: Optional[str] = None
    works_at_this_company: Literal["yes", "no", "unclear"] = Field(
        description="yes only if the source ties them to THIS company, not a similarly named one",
    )
    email: Optional[str] = Field(None, description="Only if the source publishes it. Never derived from a pattern.")
    linkedin_url: Optional[str] = None
    phone: Optional[str] = None
    relevance: Optional[str] = Field(None, description="Short reason to contact them for this purpose")
    source_url: Optional[str] = None


class ExtractedPeople(BaseModel):
    people: List[ExtractedPerson]


class Finding(BaseModel):
    label: str = Field(description="Short topic, e.g. 'Remote policy' or 'Recent funding'")
    detail: str
    source_url: Optional[str] = None


class OpenRole(BaseModel):
    title: str
    location: Optional[str] = None
    url: Optional[str] = None


class PurposeInsights(BaseModel):
    """What we learned about a company, seen through the user's purpose."""
    summary: str = Field(description="2-3 sentences: why this company matters for the user's purpose")
    findings: List[Finding]
    open_roles: List[OpenRole] = Field(description="Relevant current openings. Only for job searches.")
    suggested_approach: str = Field(description="One or two sentences on how to approach them")
