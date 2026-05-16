"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Header } from "@/components/Header";
import { FilterPanel } from "@/components/FilterPanel";
import { ResultsTable } from "@/components/ResultsTable";
import { ExportButtons } from "@/components/ExportButtons";
import { getStoredEmail } from "@/lib/auth";
import { fetchFilter, fetchIcpPreset, fetchMetadata } from "@/lib/api";
import { emptyCriteria, type FilterCriteria, type FilterResponse, type Metadata } from "@/lib/types";

const PAGE_SIZE = 50;

export default function FilterPage() {
  const router = useRouter();
  const [email, setEmail] = useState<string | null>(null);
  const [metadata, setMetadata] = useState<Metadata | null>(null);
  const [preset, setPreset] = useState<FilterCriteria | null>(null);
  const [criteria, setCriteria] = useState<FilterCriteria>(emptyCriteria);
  const [results, setResults] = useState<FilterResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [bootError, setBootError] = useState<string | null>(null);
  const [applyError, setApplyError] = useState<string | null>(null);

  // Boot: gate + initial metadata/preset load
  useEffect(() => {
    const stored = getStoredEmail();
    if (!stored) {
      router.replace("/");
      return;
    }
    setEmail(stored);

    Promise.all([fetchMetadata(), fetchIcpPreset()])
      .then(([md, pr]) => {
        setMetadata(md);
        setPreset(pr);
      })
      .catch((e: unknown) => setBootError(e instanceof Error ? e.message : "Failed to load filter options."));
  }, [router]);

  const apply = useCallback(
    async (offset = 0) => {
      setBusy(true);
      setApplyError(null);
      try {
        const res = await fetchFilter(criteria, PAGE_SIZE, offset);
        setResults(res);
      } catch (e: unknown) {
        setApplyError(e instanceof Error ? e.message : "Filter request failed.");
        setResults(null);
      } finally {
        setBusy(false);
      }
    },
    [criteria],
  );

  const loadPreset = () => {
    if (preset) setCriteria(preset);
  };
  const clear = () => {
    setCriteria(emptyCriteria());
    setResults(null);
  };

  const hasResults = useMemo(() => (results?.total ?? 0) > 0, [results]);

  if (bootError) {
    return (
      <main className="min-h-screen px-6 py-10">
        <div className="mx-auto max-w-2xl rounded-2xl border border-red-200 bg-red-50 p-6 text-sm text-red-900">
          <div className="font-semibold">Couldn't load the tool</div>
          <p className="mt-1">{bootError}</p>
          <p className="mt-3 text-xs text-red-800/70">
            Check that the API is running and that <code>NEXT_PUBLIC_API_BASE_URL</code> is set correctly.
          </p>
        </div>
      </main>
    );
  }

  if (!email || !metadata || !preset) {
    return (
      <main className="min-h-screen flex items-center justify-center text-sm text-neutral-500">
        Loading…
      </main>
    );
  }

  return (
    <>
      <Header email={email} />
      <main className="mx-auto max-w-7xl px-6 py-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-neutral-600">
            Filter <span className="font-medium text-neutral-900">{metadata.total_rows.toLocaleString()}</span>{" "}
            unique contacts in the Mastersheet by ICP criteria.
          </p>
          <ExportButtons criteria={criteria} disabled={!hasResults || busy} />
        </div>

        {applyError && (
          <div className="mb-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
            {applyError}
          </div>
        )}

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-[340px_minmax(0,1fr)]">
          <FilterPanel
            criteria={criteria}
            metadata={metadata}
            busy={busy}
            onChange={setCriteria}
            onApply={() => apply(0)}
            onLoadPreset={loadPreset}
            onClear={clear}
          />
          <ResultsTable data={results} busy={busy} onPage={(off) => apply(off)} />
        </div>
      </main>
    </>
  );
}
