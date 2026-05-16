"use client";

import { useRouter } from "next/navigation";
import { clearStoredEmail } from "@/lib/auth";

export function Header({ email }: { email: string }) {
  const router = useRouter();

  function switchUser() {
    clearStoredEmail();
    router.push("/");
  }

  return (
    <header className="border-b border-neutral-200 bg-white">
      <div className="mx-auto flex max-w-7xl items-center justify-between px-6 py-4">
        <div>
          <div className="text-xs uppercase tracking-wider text-neutral-500">Ascendo</div>
          <h1 className="text-lg font-semibold text-neutral-900">Mastersheet Filter</h1>
        </div>
        <div className="flex items-center gap-3 text-sm">
          <span className="hidden text-neutral-600 sm:inline">{email}</span>
          <button
            onClick={switchUser}
            className="rounded-md border border-neutral-300 bg-white px-3 py-1.5 text-xs font-medium text-neutral-700 hover:bg-neutral-50"
          >
            Switch user
          </button>
        </div>
      </div>
    </header>
  );
}
