"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ASCENDO_EMAIL_RE, getStoredEmail, setStoredEmail } from "@/lib/auth";

export function EmailGate() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (getStoredEmail()) router.replace("/filter");
  }, [router]);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const v = email.trim().toLowerCase();
    if (!ASCENDO_EMAIL_RE.test(v)) {
      setError("Use your @ascendo.ai email.");
      return;
    }
    setStoredEmail(v);
    router.push("/filter");
  }

  return (
    <div className="min-h-screen flex items-center justify-center px-4">
      <div className="w-full max-w-md">
        <div className="mb-8 text-center">
          <div className="inline-flex items-center gap-2 rounded-full bg-neutral-900 px-3 py-1 text-xs font-medium text-white">
            Ascendo · Internal Tool
          </div>
          <h1 className="mt-4 text-3xl font-semibold tracking-tight text-neutral-900">
            Mastersheet Filter
          </h1>
          <p className="mt-2 text-sm text-neutral-600">
            Extract MQLs from the Industry Mastersheet using ICP filters.
          </p>
        </div>

        <form onSubmit={submit} className="rounded-2xl border border-neutral-200 bg-white p-6 shadow-sm">
          <label htmlFor="email" className="block text-sm font-medium text-neutral-800">
            Work email
          </label>
          <input
            id="email"
            type="email"
            autoComplete="email"
            autoFocus
            placeholder="you@ascendo.ai"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              setError(null);
            }}
            className="mt-2 w-full rounded-lg border border-neutral-300 bg-white px-3 py-2 text-sm placeholder-neutral-400 outline-none focus:border-neutral-900 focus:ring-2 focus:ring-neutral-900/10"
          />
          {error && <p className="mt-2 text-xs text-red-600">{error}</p>}
          <button
            type="submit"
            className="mt-4 w-full rounded-lg bg-neutral-900 px-4 py-2 text-sm font-medium text-white hover:bg-neutral-800 transition-colors"
          >
            Continue
          </button>
          <p className="mt-3 text-[11px] leading-relaxed text-neutral-500">
            Access is restricted to @ascendo.ai addresses. No password is required —
            your email is sent with each request and validated by the server.
          </p>
        </form>
      </div>
    </div>
  );
}
