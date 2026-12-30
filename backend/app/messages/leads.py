class ErrorMessage:
    server_error = "Something went wrong"
    max_leads_enrich_batch = "Maximum 10 leads can be enriched at once"
    ai_unavailable = "The AI search service is not responding right now. Please try again in a few minutes."
    lead_enriching = "This lead is being enriched right now. Try again when it finishes."
    lead_not_found = "Lead not found"
    lead_in_running_campaign = (
        "This lead has unsent emails in a running campaign. Pause the campaign before deleting the lead."
    )


class InfoMessage:
    lead_created = "Lead created successfully"
    leads_discovered = "Leads discovered successfully"
    leads_fetched = "Leads fetched successfully"
    lead_fetched = "Lead fetched successfully"
    lead_enriched = "Lead enriched successfully"
    lead_needs_review = (
        "We couldn't confirm this company's website, so no contacts were added. Check the details on this page."
    )
    batch_enrichment_complete = "Batch enrichment complete"
    lead_updated = "Lead updated successfully"
    lead_deleted = "Lead deleted successfully"
