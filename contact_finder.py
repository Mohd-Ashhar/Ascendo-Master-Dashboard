"""
Step 2c: Contact Finder
=======================
Runs AFTER Step 2a (Company ICP) and BEFORE Step 2b (Contact ICP).

Identifies ICP companies that have no people attached — i.e. exhibitor rows
where the Name column is blank. For each such company, uses Gemini with Google
Search grounding to find real decision-makers (field service / technical support /
service operations leaders) and injects them as new rows into the dataframe so
Step 2b can evaluate them normally.

Usage (standalone):
    python contact_finder.py comp_validated_CMIA-Conference-Directory.xlsx

Usage (via main.py):
    python main.py /find-contacts <file>
"""

import os
import re
import json
import time
import yaml
import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed
from api_tracker import record

from google import genai
from google.genai import types
from key_manager import get_api_key


class ContactFinder:
    def __init__(self, config_path="contact_finder.yaml", api_key: str = None):
        with open(config_path, "r") as f:
            self.config = yaml.safe_load(f)

        # Vertex AI (commented out — using Gemini API instead)
        # self.client = genai.Client(
        #     vertexai=True,
        #     project=os.environ.get("GOOGLE_CLOUD_PROJECT", "ascendo-gtm"),
        #     location=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"),
        # )
        self.client = genai.Client(api_key=api_key or get_api_key())

        self.model_name          = self.config["model"]
        self.temperature         = self.config.get("temperature", 0)
        self.max_tokens          = self.config.get("max_tokens", 2048)
        self.max_workers         = self.config.get("max_workers", 10)
        self.max_contacts        = self.config.get("max_contacts_per_company", 5)
        self.prompt_template     = self.config["prompt"]

    # ──────────────────────────────────────────────────────────────────────────
    # Core LLM call
    # ──────────────────────────────────────────────────────────────────────────

    def _find_contacts_for_company(self, company: str, retries: int = 3) -> list:
        """
        Calls Gemini with Google Search grounding to find decision-maker contacts
        at `company`. Returns a list of dicts: [{name, title, linkedin_url}, ...].
        """
        prompt = (
            self.prompt_template
            .replace("{company}", company)
            .replace("{max_contacts}", str(self.max_contacts))
        )

        gen_config = types.GenerateContentConfig(
            temperature=self.temperature,
            max_output_tokens=self.max_tokens,
            tools=[types.Tool(google_search=types.GoogleSearch())],
        )

        for attempt in range(retries):
            try:
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=gen_config,
                )
                record("contact_finder", model=self.model_name, usage_metadata=response.usage_metadata)
                raw = (response.text or "").strip()

                # Strip markdown fences if present
                raw = re.sub(r"^```json\s*", "", raw)
                raw = re.sub(r"```\s*$", "", raw).strip()

                # Extract JSON array
                match = re.search(r"\[.*\]", raw, re.DOTALL)
                if not match:
                    print(f"  [!] No JSON array in response for {company}: {raw[:200]!r}")
                    return []

                contacts = json.loads(match.group(0))
                if not isinstance(contacts, list):
                    return []

                # Sanitise: drop entries without a real name
                valid = []
                for c in contacts:
                    name = str(c.get("name", "")).strip()
                    title = str(c.get("title", "")).strip()
                    if name and title and len(name) > 2:
                        valid.append({
                            "name":         name,
                            "title":        title,
                            "linkedin_url": str(c.get("linkedin_url", "")).strip(),
                        })
                return valid[: self.max_contacts]

            except Exception as e:
                print(f"  [!] Gemini error for {company} (attempt {attempt + 1}/{retries}): {e}")
                if attempt < retries - 1:
                    time.sleep(4)

        return []

    # ──────────────────────────────────────────────────────────────────────────
    # Row injection
    # ──────────────────────────────────────────────────────────────────────────

    def _build_new_rows(self, template_row: dict, contacts: list) -> list:
        """
        Given a template exhibitor row (company metadata) and a list of found
        contacts, create new dataframe rows that inherit all company-level columns
        (Company, Company_About, Company_Website, Is_Company_ICP, etc.) and fill
        in the person-level columns.
        """
        new_rows = []
        for c in contacts:
            row = template_row.copy()
            row["Name"]                  = c["name"]
            row["Title_Conference_Site"] = c["title"]
            row["LinkedIn_URL"]          = c["linkedin_url"]
            row["About"]          = ""          # Step 3b will fill this
            row["is_speaker"]     = "No"        # not a conference speaker
            row["Contact_Source"] = "Agent"  # traceability flag
            new_rows.append(row)
        return new_rows

    # ──────────────────────────────────────────────────────────────────────────
    # Public interface
    # ──────────────────────────────────────────────────────────────────────────

    def run(self, input_file: str, output_file: str = None) -> str:
        """
        Loads the input Excel (output of Step 2a), finds contacts for ICP
        companies with no people attached, injects new rows, and saves.

        Returns the output file path.
        """
        df = pd.read_excel(input_file)

        # Ensure traceability column exists on original rows too
        if "Contact_Source" not in df.columns:
            df["Contact_Source"] = ""

        # Mark existing rows that already have a person as 'Conference'
        has_name_mask = df["Name"].notna() & (df["Name"].astype(str).str.strip() != "")
        df.loc[has_name_mask, "Contact_Source"] = "Conference"

        # ── Identify target companies ─────────────────────────────────────────
        # A "company-only" row = Name is blank/null AND Is_Company_ICP == "Yes"
        mask_no_name = df["Name"].isna() | (df["Name"].astype(str).str.strip() == "")
        mask_icp     = df["Is_Company_ICP"].astype(str).str.strip().str.lower() == "yes"
        target_rows  = df[mask_no_name & mask_icp]

        # Deduplicate by company — one search call per unique company
        # Use the first row for each company as the metadata template
        unique_companies = (
            target_rows
            .drop_duplicates(subset=["Company"])
            .reset_index(drop=False)   # keep original index as 'index' column
        )

        if unique_companies.empty:
            print("  [ContactFinder] No company-only ICP rows found. Nothing to do.")
            out = output_file or f"contacts_found_{os.path.basename(input_file)}"
            df.to_excel(out, index=False)
            return out

        print(f"  [ContactFinder] {len(unique_companies)} ICP companies with no contacts attached.")
        print(f"  [ContactFinder] Searching for decision-makers (max {self.max_contacts} per company)...")

        # ── Parallel search ───────────────────────────────────────────────────
        all_new_rows = []

        def _process(template_series):
            company = str(template_series.get("Company", "")).strip()
            if not company:
                return []
            contacts = self._find_contacts_for_company(company)
            print(f"  [ContactFinder] {company}: {len(contacts)} contact(s) found")
            return self._build_new_rows(template_series.to_dict(), contacts)

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(_process, row): row.get("Company", "")
                for _, row in unique_companies.iterrows()
            }
            for future in as_completed(futures):
                result = future.result()
                all_new_rows.extend(result)

        # ── Inject new rows ───────────────────────────────────────────────────
        if all_new_rows:
            new_df = pd.DataFrame(all_new_rows)
            # Align columns — new_df may have columns not in df and vice versa
            for col in df.columns:
                if col not in new_df.columns:
                    new_df[col] = ""
            new_df = new_df[df.columns]   # preserve original column order
            df = pd.concat([df, new_df], ignore_index=True)
            print(f"  [ContactFinder] Injected {len(all_new_rows)} new contact row(s).")
        else:
            print("  [ContactFinder] No contacts found across all companies.")

        out = output_file or f"contacts_found_{os.path.basename(input_file)}"
        df.to_excel(out, index=False)
        print(f"  [ContactFinder] Saved: {out}")
        return out


# ── Standalone execution ───────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    from dotenv import load_dotenv
    load_dotenv()

    if len(sys.argv) < 2:
        print("Usage: python contact_finder.py <comp_validated_file.xlsx>")
        sys.exit(1)

    input_path = sys.argv[1]
    finder = ContactFinder()
    result = finder.run(input_file=input_path)
    print(f"\nDone! Output: {result}")
