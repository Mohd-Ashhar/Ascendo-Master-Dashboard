"use client";

import type { FilterCriteria, Metadata } from "@/lib/types";

const SENIORITY_LABELS: Record<string, string> = {
  vp: "VP / SVP / EVP",
  president: "President",
  chief: "Chief (C-suite)",
  head_of: "Head of …",
  director: "Director (only at 5000+ HQ)",
};

const FUNCTION_LABELS: Record<string, string> = {
  field_service: "Field Service",
  technical_support: "Technical Support",
  service_operations: "Service Operations",
  customer_support: "Customer Support / Service",
  after_sales: "After-Sales / Aftermarket",
  field_operations: "Field Operations",
  clinical_engineering: "Clinical Engineering",
  managed_services: "Managed Services",
  customer_success: "Customer Success",
};

const INDUSTRY_LABELS: Record<string, string> = {
  medical_devices: "Medical Devices / Healthcare",
  energy_and_utilities: "Energy & Utilities",
  telecommunications: "Telecommunications",
  hightech_hardware: "HighTech Hardware",
  semiconductor: "Semiconductor",
  industrial_manufacturing: "Industrial / Manufacturing",
  aerospace_and_defense: "Aerospace & Defense",
  data_center_critical_infrastructure: "Data Center / Critical Infrastructure",
};

type Props = {
  criteria: FilterCriteria;
  metadata: Metadata;
  busy: boolean;
  onChange: (next: FilterCriteria) => void;
  onApply: () => void;
  onLoadPreset: () => void;
  onClear: () => void;
};

export function FilterPanel({
  criteria,
  metadata,
  busy,
  onChange,
  onApply,
  onLoadPreset,
  onClear,
}: Props) {
  function toggle(field: "seniorities" | "functions" | "industries" | "countries", value: string) {
    const current = criteria[field];
    const next = current.includes(value) ? current.filter((v) => v !== value) : [...current, value];
    onChange({ ...criteria, [field]: next });
  }

  return (
    <aside className="space-y-6 rounded-2xl border border-neutral-200 bg-white p-6 shadow-sm">
      <div className="flex flex-wrap gap-2">
        <button
          onClick={onLoadPreset}
          className="rounded-md bg-neutral-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-neutral-800"
        >
          Load Ascendo ICP defaults
        </button>
        <button
          onClick={onClear}
          className="rounded-md border border-neutral-300 bg-white px-3 py-1.5 text-xs font-medium text-neutral-700 hover:bg-neutral-50"
        >
          Clear
        </button>
      </div>

      <Section title="Seniority">
        {metadata.seniorities.map((s) => (
          <CheckboxRow
            key={s}
            id={`sen-${s}`}
            label={SENIORITY_LABELS[s] ?? s}
            checked={criteria.seniorities.includes(s)}
            onChange={() => toggle("seniorities", s)}
          />
        ))}
      </Section>

      <Section title="Function">
        {metadata.functions.map((f) => (
          <CheckboxRow
            key={f}
            id={`fn-${f}`}
            label={FUNCTION_LABELS[f] ?? f}
            checked={criteria.functions.includes(f)}
            onChange={() => toggle("functions", f)}
          />
        ))}
      </Section>

      <Section title="Industry">
        {metadata.industries.map((i) => (
          <CheckboxRow
            key={i}
            id={`ind-${i}`}
            label={INDUSTRY_LABELS[i] ?? i}
            checked={criteria.industries.includes(i)}
            onChange={() => toggle("industries", i)}
          />
        ))}
      </Section>

      <Section
        title="Geography"
        subtitle={`${criteria.countries.length} of ${metadata.countries.length} countries selected`}
      >
        <div className="max-h-56 space-y-1 overflow-y-auto pr-1">
          {metadata.countries.map((c) => (
            <CheckboxRow
              key={c}
              id={`c-${c}`}
              label={c}
              checked={criteria.countries.includes(c)}
              onChange={() => toggle("countries", c)}
            />
          ))}
        </div>
      </Section>

      <Section title="Company size">
        <label htmlFor="min-hc" className="block text-xs text-neutral-600">
          Minimum headcount
        </label>
        <input
          id="min-hc"
          type="number"
          min={0}
          step={50}
          value={criteria.min_headcount ?? ""}
          placeholder="e.g. 500"
          onChange={(e) =>
            onChange({
              ...criteria,
              min_headcount: e.target.value === "" ? null : Number(e.target.value),
            })
          }
          className="mt-1 w-full rounded-md border border-neutral-300 px-2.5 py-1.5 text-sm outline-none focus:border-neutral-900 focus:ring-2 focus:ring-neutral-900/10"
        />
        <p className="mt-1 text-[11px] leading-snug text-neutral-500">
          Director-level matches are auto-restricted to companies with ≥5,000 employees,
          regardless of this value.
        </p>
      </Section>

      <Section title="ICP pre-classification">
        <CheckboxRow
          id="comp-icp"
          label="Only Company ICP = Yes"
          checked={criteria.company_icp_only}
          onChange={() => onChange({ ...criteria, company_icp_only: !criteria.company_icp_only })}
        />
        <CheckboxRow
          id="cont-icp"
          label="Only Contact ICP = Yes"
          checked={criteria.contact_icp_only}
          onChange={() => onChange({ ...criteria, contact_icp_only: !criteria.contact_icp_only })}
        />
      </Section>

      <button
        onClick={onApply}
        disabled={busy}
        className="w-full rounded-lg bg-neutral-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {busy ? "Applying…" : "Apply filters"}
      </button>
    </aside>
  );
}

function Section({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle?: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-neutral-500">{title}</h3>
        {subtitle && <span className="text-[11px] text-neutral-400">{subtitle}</span>}
      </div>
      <div className="space-y-1.5">{children}</div>
    </div>
  );
}

function CheckboxRow({
  id,
  label,
  checked,
  onChange,
}: {
  id: string;
  label: string;
  checked: boolean;
  onChange: () => void;
}) {
  return (
    <label htmlFor={id} className="flex cursor-pointer items-center gap-2 text-sm text-neutral-800">
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={onChange}
        className="h-4 w-4 rounded border-neutral-300 text-neutral-900 focus:ring-neutral-900/20"
      />
      <span>{label}</span>
    </label>
  );
}
