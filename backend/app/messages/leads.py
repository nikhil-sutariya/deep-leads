class ErrorMessage:
    server_error = "Something went wrong"
    max_leads_enrich_batch = "Maximum 10 leads can be enriched at once"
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
    batch_enrichment_complete = "Batch enrichment complete"
    lead_updated = "Lead updated successfully"
    lead_deleted = "Lead deleted successfully"
