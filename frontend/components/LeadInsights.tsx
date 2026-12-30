import { Lead, PURPOSE_LABEL } from "@/lib/types";

function SourceLink({ url, label = "Source" }: { url?: string | null; label?: string }) {
  if (!url) return null;
  return (
    <a href={url} target="_blank" rel="noopener noreferrer" className="text-xs text-indigo-400 hover:underline whitespace-nowrap">
      {label} ↗
    </a>
  );
}

/** Why we trust this company match, or what looks wrong. */
export function VerificationPanel({ lead }: { lead: Lead }) {
  const check = lead.enrichment_data?.additional_data?.verification;
  if (!lead.verification_status || !check) return null;
  const old = lead.enrichment_data?.additional_data?.previous_details;
  const setAside = [
    ...[old?.email, old?.phone, old?.address].filter(Boolean),
    ...(old?.decision_makers ?? []).filter((c) => c.name).map((c) => [c.name, c.title, c.email].filter(Boolean).join(", ")),
  ];
  const review = lead.verification_status === "needs_review";
  return (
    <div className={`rounded-xl border px-4 py-3 text-sm space-y-1 ${review ? "border-amber-500/40 bg-amber-500/10" : "border-border bg-card"}`}>
      <p className={review ? "text-amber-400" : "text-foreground"}>{check.reason}</p>
      {check.previous_website && (
        <p className="text-xs text-subtle">Website corrected. It was {check.previous_website}</p>
      )}
      {check.fit_reason && (
        <p className="text-xs text-subtle">
          {lead.fit_score != null && <span className="text-foreground font-medium">Fit {lead.fit_score}/100. </span>}
          {check.fit_reason}
        </p>
      )}
      {review && (
        <p className="text-xs text-subtle">
          No contacts were added, to avoid saving another company&apos;s people. Set or confirm the website with Edit company and enrich again, or delete this lead.
        </p>
      )}
      {setAside.length > 0 && (
        <details className="text-xs text-subtle">
          <summary className="cursor-pointer hover:text-foreground">
            {setAside.length} older {setAside.length === 1 ? "detail" : "details"} set aside (not used in campaigns)
          </summary>
          <ul className="mt-1.5 space-y-0.5">
            {setAside.map((item, i) => <li key={i}>{item}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

/** Findings gathered for the purpose this lead was found for. */
export function InsightsPanel({ lead }: { lead: Lead }) {
  const insights = lead.enrichment_data?.additional_data?.insights;
  if (!insights) return null;
  return (
    <div className="bg-card border border-border rounded-xl p-5 space-y-4">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-medium text-muted uppercase tracking-wide">
          Insights{lead.purpose ? ` · ${PURPOSE_LABEL[lead.purpose]}` : ""}
        </h2>
        {lead.purpose === "job_search" && <SourceLink url={insights.careers_url} label="Careers page" />}
      </div>
      <p className="text-sm text-foreground">{insights.summary}</p>

      {insights.open_roles.length > 0 && (
        <div>
          <p className="text-xs text-subtle mb-1.5">Open roles seen</p>
          <ul className="space-y-1">
            {insights.open_roles.map((role, i) => (
              <li key={i} className="flex items-baseline justify-between gap-3 text-sm text-foreground">
                <span>
                  {role.title}
                  {role.location && <span className="text-subtle"> · {role.location}</span>}
                </span>
                <SourceLink url={role.url} label="View" />
              </li>
            ))}
          </ul>
        </div>
      )}

      {insights.findings.length > 0 && (
        <dl className="space-y-2">
          {insights.findings.map((finding, i) => (
            <div key={i}>
              <dt className="text-xs text-subtle">{finding.label}</dt>
              <dd className="text-sm text-foreground">
                {finding.detail} <SourceLink url={finding.source_url} />
              </dd>
            </div>
          ))}
        </dl>
      )}

      {insights.suggested_approach && (
        <div className="bg-background border border-border rounded-lg p-3">
          <p className="text-xs text-subtle mb-0.5">Suggested approach</p>
          <p className="text-sm text-foreground">{insights.suggested_approach}</p>
        </div>
      )}
    </div>
  );
}
