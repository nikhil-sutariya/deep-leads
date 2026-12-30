"use client";
import { FormEvent, InputHTMLAttributes, ReactNode, useState } from "react";
import { ContactInfo, Lead, LeadUpdate } from "@/lib/types";

interface Props {
  lead: Lead;
  saving: boolean;
  onSave: (changes: LeadUpdate) => void;
  onCancel: () => void;
}

const inputClass =
  "w-full bg-background border border-border rounded-lg px-3 py-2 text-sm text-foreground placeholder-faint focus:outline-none focus:border-indigo-500";
const labelClass = "block text-xs text-subtle mb-1";

const FUNDING_STAGES = ["Pre-Seed", "Seed", "Series A", "Series B", "Series C+", "Bootstrapped", "Public", "Unknown"];
const SOCIAL_PLATFORMS: Record<string, string> = {
  linkedin: "LinkedIn", twitter: "X (Twitter)", facebook: "Facebook",
  instagram: "Instagram", youtube: "YouTube", github: "GitHub",
};
const NUMBER_FIELDS = ["employee_count", "founded_year", "funding_amount_millions"] as const;
const TEXT_FIELDS = [
  "website", "description", "industry", "funding_stage", "email", "phone", "address",
  "location", "city", "country", "venture", "notes",
] as const;

type FieldName = "company_name" | "tech_stack" | (typeof NUMBER_FIELDS)[number] | (typeof TEXT_FIELDS)[number];
type Contact = Record<"name" | "title" | "email" | "phone" | "linkedin_url", string>;

const emptyContact = (): Contact => ({ name: "", title: "", email: "", phone: "", linkedin_url: "" });

function initialValues(lead: Lead): Record<FieldName, string> {
  const ci = lead.company_info;
  const text = (value?: string | number | null) => (value ?? "").toString();
  return {
    company_name: ci.name,
    website: text(ci.website),
    description: text(ci.description),
    industry: text(ci.industry),
    employee_count: text(ci.employee_count),
    founded_year: text(ci.founded_year),
    funding_stage: text(ci.funding_stage),
    funding_amount_millions: text(ci.funding_amount_millions),
    tech_stack: (ci.tech_stack ?? []).join(", "),
    email: text(ci.email),
    phone: text(ci.phone),
    address: text(ci.address),
    location: text(ci.location),
    city: text(ci.city),
    country: text(ci.country),
    venture: text(lead.venture),
    notes: text(lead.notes),
  };
}

function initialContacts(lead: Lead): Contact[] {
  const saved = lead.enrichment_data?.decision_makers ?? [];
  if (!saved.length) return [emptyContact()];
  return saved.map((c: ContactInfo) => ({
    name: c.name ?? "", title: c.title ?? "", email: c.email ?? "", phone: c.phone ?? "", linkedin_url: c.linkedin_url ?? "",
  }));
}

function Group({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <div className="bg-card border border-border rounded-xl p-5">
      <h2 className="text-sm font-medium text-muted uppercase tracking-wide">{title}</h2>
      {hint && <p className="text-xs text-subtle mt-1">{hint}</p>}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mt-4">{children}</div>
    </div>
  );
}

function TextInput({
  id, label, wide, onValue, ...input
}: { id: string; label: string; wide?: boolean; onValue: (value: string) => void } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div className={wide ? "sm:col-span-2" : ""}>
      <label htmlFor={id} className={labelClass}>{label}</label>
      <input id={id} {...input} onChange={(e) => onValue(e.target.value)} className={inputClass} />
    </div>
  );
}

export default function EditCompanyForm({ lead, saving, onSave, onCancel }: Props) {
  // What the form opened with, so that only real changes are sent.
  const [original] = useState(() => ({
    values: initialValues(lead),
    contacts: initialContacts(lead),
    socials: lead.enrichment_data?.social_media ?? {},
    confirmed: lead.enrichment_data?.additional_data?.manual_fields?.includes("website") ?? false,
  }));
  const [values, setValues] = useState(original.values);
  const [contacts, setContacts] = useState(original.contacts);
  const [socials, setSocials] = useState<Record<string, string>>(original.socials);
  const [confirmed, setConfirmed] = useState(original.confirmed);

  const set = (name: FieldName) => (value: string) => setValues((prev) => ({ ...prev, [name]: value }));
  const field = (name: FieldName) => ({ id: `lead-${name}`, value: values[name], onValue: set(name) });

  function setContact(index: number, name: keyof Contact, value: string) {
    setContacts((prev) => prev.map((c, i) => (i === index ? { ...c, [name]: value } : c)));
  }

  function removeContact(index: number) {
    setContacts((prev) => {
      const rest = prev.filter((_, i) => i !== index);
      return rest.length ? rest : [emptyContact()];
    });
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const changed = (name: FieldName) => values[name].trim() !== original.values[name].trim();
    const changes: LeadUpdate = {};

    if (changed("company_name")) changes.company_name = values.company_name.trim();
    for (const name of TEXT_FIELDS) if (changed(name)) changes[name] = values[name].trim() || null;
    for (const name of NUMBER_FIELDS) if (changed(name)) changes[name] = values[name] ? Number(values[name]) : null;
    if (changed("tech_stack")) changes.tech_stack = values.tech_stack.split(",").map((t) => t.trim()).filter(Boolean);
    if (confirmed !== original.confirmed) changes.website_confirmed = confirmed;

    const links = Object.keys(SOCIAL_PLATFORMS).filter((p) => (socials[p] ?? "").trim() !== (original.socials[p] ?? ""));
    if (links.length) changes.social_media = Object.fromEntries(links.map((p) => [p, socials[p].trim() || null]));
    if (JSON.stringify(contacts) !== JSON.stringify(original.contacts)) changes.decision_makers = contacts;

    onSave(changes);
  }

  const stages = FUNDING_STAGES.includes(values.funding_stage) || !values.funding_stage
    ? FUNDING_STAGES
    : [values.funding_stage, ...FUNDING_STAGES];

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <p className="text-xs text-subtle">
        Enriching again keeps the details you change here. Clear a contact detail or link to let AI fill it again.
      </p>

      <Group title="Company">
        <TextInput {...field("company_name")} label="Company name *" required maxLength={300} wide />
        <div className="sm:col-span-2">
          <TextInput
            {...field("website")}
            label="Website"
            placeholder="https://company.com"
            onValue={(value) => {
              set("website")(value);
              setConfirmed(Boolean(value.trim()));
            }}
          />
          <label className="flex items-center gap-2 mt-2 text-xs text-muted cursor-pointer">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={!values.website.trim()}
              onChange={(e) => setConfirmed(e.target.checked)}
              className="rounded border-border"
            />
            This is the right website. Don&apos;t let AI replace it
          </label>
        </div>
        <TextInput {...field("industry")} label="Industry" />
        <TextInput {...field("employee_count")} label="Employees" type="number" min={0} max={2000000000} step={1} />
        <div className="sm:col-span-2">
          <label htmlFor="lead-description" className={labelClass}>Description</label>
          <textarea
            id="lead-description"
            rows={3}
            value={values.description}
            onChange={(e) => set("description")(e.target.value)}
            className={`${inputClass} resize-y`}
          />
        </div>
        <TextInput {...field("founded_year")} label="Founded year" type="number" min={1000} max={2100} step={1} />
        <div>
          <label htmlFor="lead-funding_stage" className={labelClass}>Funding stage</label>
          <select
            id="lead-funding_stage"
            value={values.funding_stage}
            onChange={(e) => set("funding_stage")(e.target.value)}
            className={inputClass}
          >
            <option value="">Not set</option>
            {stages.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
        <TextInput {...field("funding_amount_millions")} label="Funding amount ($M)" type="number" min={0} step="any" />
        <TextInput {...field("venture")} label="Venture tag" />
        <TextInput {...field("tech_stack")} label="Tech stack / specialisations (comma-separated)" wide />
      </Group>

      <Group title="Company contact">
        <TextInput {...field("email")} label="Company email" type="email" placeholder="info@company.com" />
        <TextInput {...field("phone")} label="Phone" />
        <TextInput {...field("address")} label="Address" wide />
        <TextInput {...field("city")} label="City" />
        <TextInput {...field("country")} label="Country" />
        <TextInput {...field("location")} label="Location shown on the lead (updates with city and country)" wide />
      </Group>

      <Group title="Social media">
        {Object.entries(SOCIAL_PLATFORMS).map(([platform, label]) => (
          <TextInput
            key={platform}
            id={`lead-social-${platform}`}
            label={label}
            value={socials[platform] ?? ""}
            onValue={(value) => setSocials((prev) => ({ ...prev, [platform]: value }))}
            placeholder={platform === "linkedin" ? "https://linkedin.com/company/..." : undefined}
          />
        ))}
      </Group>

      <Group title="Decision makers" hint="The first contact with an email is used for campaigns.">
        {contacts.map((contact, i) => (
          <fieldset key={i} className="sm:col-span-2 bg-background border border-border rounded-lg p-4">
            <div className="flex items-center justify-between mb-3">
              <span className="text-xs font-medium text-muted">Contact {i + 1}</span>
              <button type="button" onClick={() => removeContact(i)} className="cursor-pointer text-xs text-red-400 hover:text-red-300">
                Remove
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <TextInput id={`contact-${i}-name`} label="Name" value={contact.name} onValue={(v) => setContact(i, "name", v)} />
              <TextInput id={`contact-${i}-title`} label="Title" value={contact.title} onValue={(v) => setContact(i, "title", v)} />
              <TextInput id={`contact-${i}-email`} label="Email" type="email" value={contact.email} onValue={(v) => setContact(i, "email", v)} />
              <TextInput id={`contact-${i}-phone`} label="Phone" value={contact.phone} onValue={(v) => setContact(i, "phone", v)} />
              <TextInput
                id={`contact-${i}-linkedin`}
                label="LinkedIn URL"
                wide
                value={contact.linkedin_url}
                onValue={(v) => setContact(i, "linkedin_url", v)}
                placeholder="https://linkedin.com/in/..."
              />
            </div>
          </fieldset>
        ))}
        <button
          type="button"
          onClick={() => setContacts((prev) => [...prev, emptyContact()])}
          className="cursor-pointer text-sm text-indigo-400 hover:text-indigo-300 text-left"
        >
          + Add another contact
        </button>
      </Group>

      <Group title="Notes">
        <textarea
          aria-label="Notes"
          rows={3}
          value={values.notes}
          onChange={(e) => set("notes")(e.target.value)}
          className={`${inputClass} resize-y sm:col-span-2`}
        />
      </Group>

      <div className="flex gap-3 justify-end">
        <button
          type="button"
          onClick={onCancel}
          disabled={saving}
          className="cursor-pointer px-4 py-2.5 text-sm text-muted border border-border rounded-lg hover:text-foreground transition"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={saving}
          className="cursor-pointer bg-indigo-500 hover:bg-indigo-600 disabled:opacity-50 text-white text-sm font-medium px-5 py-2.5 rounded-lg transition"
        >
          {saving ? "Saving…" : "Save changes"}
        </button>
      </div>
    </form>
  );
}
