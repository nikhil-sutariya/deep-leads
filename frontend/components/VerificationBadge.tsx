import { VerificationStatus } from "@/lib/types";

const META: Record<VerificationStatus, { label: string; style: string; title: string }> = {
  verified: {
    label: "Verified",
    style: "bg-emerald-500/15 text-emerald-400",
    title: "We opened the company's website and it matches",
  },
  unverified: {
    label: "Unverified",
    style: "bg-gray-500/15 text-gray-400",
    title: "The website couldn't be checked automatically",
  },
  needs_review: {
    label: "Needs review",
    style: "bg-amber-500/15 text-amber-400",
    title: "The website is missing, a placeholder, or belongs to another company",
  },
};

export default function VerificationBadge({ status }: { status?: VerificationStatus | null }) {
  if (!status) return null;
  const { label, style, title } = META[status];
  return (
    <span title={title} className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium ${style}`}>
      {label}
    </span>
  );
}
