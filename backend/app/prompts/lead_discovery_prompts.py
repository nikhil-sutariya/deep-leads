"""Prompts for the lead discovery agent."""
from typing import List


def build_follow_up_discovery_prompt(original_prompt: str, exclude: List[str], remaining: int) -> str:
    """Same criteria, but skip companies we already have or already ruled out."""
    if not exclude:
        return original_prompt
    names = "\n".join(f"- {name}" for name in exclude)
    return f"""{original_prompt}

ALREADY REVIEWED - do not return any of these, nor their subsidiaries or rebrands:
{names}

Find up to {remaining} DIFFERENT companies that meet the same criteria. Try other search
angles: directories, accelerator portfolios, event exhibitor lists, industry associations,
local news.
"""


def build_extraction_prompt(research: str) -> str:
    return f"""Extract every company recommended in the research below.

RESEARCH:
\"\"\"
{research}
\"\"\"

- Copy facts exactly as stated. Use null for anything missing or uncertain; never guess a
  website, email, phone or address.
- Skip companies mentioned only as examples, competitors, customers or exclusions.
- "website" is the company's own site, never a directory, social or news page.
"""
