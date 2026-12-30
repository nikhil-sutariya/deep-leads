"""
Prompt that refines a free-form request into a `SearchBrief`.

The brief states WHY the user wants these companies (to work for them, sell to
them, partner with them...) so every later step can look for the right things.
"""
from datetime import date
from typing import Optional

PURPOSE_GUIDE = {
    "job_search": (
        "The user wants to WORK for these companies. Good matches employ people with their skills. "
        "Target roles: whoever hires for their discipline (e.g. CTO, Head of Engineering), "
        "recruiters/HR, and founders at small companies. Research: open roles, remote and "
        "relocation policy, tech stack, team size, funding or growth."
    ),
    "sales": (
        "The user wants to SELL a product or service to these companies. Good matches have the "
        "problem it solves and are plausible buyers - NOT vendors of a competing product. "
        "Target roles: the budget owner and the day-to-day user of such a product. Research: what "
        "they use today, signs of the problem, growth or change that creates a need."
    ),
    "partnership": (
        "The user wants to PARTNER with these companies (integration, reseller, channel, supplier, "
        "investor...). Good matches have a complementary offer or audience. Target roles: "
        "partnerships, business development, founders. Research: existing partners, integrations, "
        "programmes, overlap in customers."
    ),
    "other": "Serve the goal exactly as the user states it; choose roles and research points to suit.",
}


def get_prompt_builder_prompt(user_query: str, max_results: int, purpose: Optional[str] = None) -> str:
    guide = "\n".join(f"- {key}: {text}" for key, text in PURPOSE_GUIDE.items())
    purpose_rule = (
        f'The user explicitly chose the purpose "{purpose}". Use it.'
        if purpose
        else "Infer the purpose from the request. If nothing suggests a job search or a partnership, "
        "and the user has something to offer companies, it is sales."
    )

    return f"""You refine a user's rough request into a precise company-search brief.
Today is {date.today():%d %B %Y}.

USER REQUEST:
\"\"\"{user_query}\"\"\"

PURPOSES:
{guide}

{purpose_rule}

RULES
1. The companies can be of ANY type - restaurants, manufacturers, clinics, agencies, startups.
   Do not assume tech or SaaS, and mention funding only if the user did or it clearly matters.
2. Separate the user from the target. Their own skills, product or background go in
   user_context; they describe the user, not the companies. Example: "I'm a Python engineer,
   find PropTech companies" means find PropTech companies that employ engineers, not
   companies that sell Python.
3. Keep every hard constraint the user gave (place, size, industry, exclusions). Do not invent
   new hard constraints; put sensible assumptions under nice-to-have.
4. fit_criteria must be checkable from a company's website, most important first.
5. target_roles and research_points must suit the purpose and this type of business
   (a restaurant has an owner, not a CTO).

discovery_prompt must be self-contained and include: a goal statement; MUST-HAVE, NICE-TO-HAVE and
EXCLUSIONS lists; and these instructions to the research agent:
- find up to {max_results} currently operating companies; fewer good ones beat filler
- look beyond the best-known names and use several different searches
- give each company's exact name, official website, what it does, industry, city and country,
  approximate employees and founding year
- take the website from a search result for that exact company in that location; if it cannot be
  found, say "website unknown" instead of guessing a domain
- only include a company if the location requirement is really met, not merely "serves the region"
"""
