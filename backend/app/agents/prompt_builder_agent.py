"""
Prompt Builder Agent: refines a free-form request into a `SearchBrief`.
"""
from typing import Optional

from loguru import logger

from app.agents.ai_client import AIClient, AIProviderError
from app.prompts.prompt_builder_prompts import get_prompt_builder_prompt
from app.schemas.research import SearchBrief, SearchPurpose

_DEFAULT_ROLES = {
    SearchPurpose.JOB_SEARCH: ["Founder", "CTO", "Head of Engineering", "Recruiter / HR manager"],
    SearchPurpose.PARTNERSHIP: ["Head of Partnerships", "Head of Business Development", "Founder"],
}


class PromptBuilderAgent:
    def __init__(self, ai: Optional[AIClient] = None):
        self.ai = ai or AIClient()

    async def build_brief(
        self, user_query: str, max_results: int = 50, purpose: Optional[SearchPurpose] = None
    ) -> SearchBrief:
        """Refine the request. Falls back to using it as written if the AI call fails."""
        prompt = get_prompt_builder_prompt(user_query, max_results, purpose.value if purpose else None)
        try:
            brief = await self.ai.structured(prompt, SearchBrief, model=self.ai.settings.gemini_search_model)
            if not brief.discovery_prompt.strip():
                raise AIProviderError("empty discovery prompt")
        except AIProviderError as exc:
            logger.error(f"Prompt refinement failed, using the request as written: {exc}")
            return self.fallback_brief(user_query, purpose)
        if purpose:
            brief.purpose = purpose
        logger.info(f"Refined request [{brief.purpose.value}]: {brief.intent_summary}")
        return brief

    @staticmethod
    def fallback_brief(user_query: str, purpose: Optional[SearchPurpose] = None) -> SearchBrief:
        """A usable brief without AI. Also used for leads that never had a search request."""
        purpose = purpose or SearchPurpose.SALES
        return SearchBrief(
            purpose=purpose,
            intent_summary=user_query or "Find the right people to contact at this company",
            user_context="",
            discovery_prompt=(
                "Find currently operating companies matching the request below. For each give the exact "
                "name, official website, what it does, industry, city, country, approximate employees "
                f"and founding year. Do not guess websites.\n\nREQUEST:\n{user_query}"
            ),
            fit_criteria=[user_query] if user_query else [],
            exclusions=[],
            target_roles=_DEFAULT_ROLES.get(purpose, ["Owner", "Founder", "CEO", "Managing Director"]),
            research_points=["What the company does", "Size and locations", "Recent news or changes"],
        )
