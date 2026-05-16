import os
import re
import pandas as pd
import json
import time
import yaml
from concurrent.futures import ThreadPoolExecutor, as_completed

from google import genai
from google.genai import types
from key_manager import get_api_key

class CompanyICPValidator:
    def __init__(self, config_path="company_icp.yaml", api_key: str = None):
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)

        # Vertex AI (commented out — using Gemini API instead)
        # self.client = genai.Client(
        #     vertexai=True,
        #     project=os.environ.get("GOOGLE_CLOUD_PROJECT", "ascendo-gtm"),
        #     location=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"),
        # )
        self.client = genai.Client(api_key=api_key or get_api_key())

        self.model_name = self.config['model']
        self.model_layer1 = self.config.get('model_layer1', self.model_name)
        self.max_workers = self.config.get('max_workers', 10)

        # Verdict values that map to Is_Company_ICP = "Yes"
        self.icp_verdicts = set(self.config.get('icp_verdicts', ['STRONG ICP', 'WEAK ICP']))

    def _call_model(self, system_prompt, user_message, use_grounding=False, retries=3, model=None):
        """Shared model call with retry logic. Returns parsed JSON dict or {}."""
        config_kwargs = dict(
            temperature=self.config['temperature'],
            max_output_tokens=self.config['max_tokens_grounded'] if use_grounding else self.config['max_tokens'],
            system_instruction=system_prompt,
        )
        if use_grounding:
            config_kwargs['tools'] = [types.Tool(google_search=types.GoogleSearch())]

        gen_config = types.GenerateContentConfig(**config_kwargs)
        model_to_use = model or self.model_name

        for attempt in range(retries):
            try:
                response = self.client.models.generate_content(
                    model=model_to_use,
                    contents=user_message,
                    config=gen_config,
                )
                record("company_icp", model=model_to_use, usage_metadata=response.usage_metadata)
                raw = response.text or ""
                # Greedy match: captures from first { to last } — handles any preamble/postamble
                match = re.search(r'\{.*\}', raw, re.DOTALL)
                if not match:
                    raise ValueError(f"No JSON object found in response: {raw[:200]!r}")
                return json.loads(match.group(0))
            except Exception as e:
                print(f"  [!] Gemini error (attempt {attempt + 1}/{retries}): {e}")
                if attempt < retries - 1:
                    time.sleep(3)
        return {}

    # ------------------------------------------------------------------
    # Layer 1 — geography-only filter from address, no grounding
    # Returns: geography_qualifies, skip_layer2
    # ------------------------------------------------------------------
    def evaluate_layer1(self, company_name, address_text):
        """Geography-only filter using address. Cheaply eliminates non-qualifying geos."""
        user_message = (f"Company: {company_name}\n"
                        f"Address: {address_text or '(no address)'}")
        data = self._call_model(self.config['layer1_prompt'], user_message,
                                use_grounding=False, model=self.model_layer1)
        geo = data.get("geography_qualifies", "Unknown")
        skip_layer2 = data.get("skip_layer2", False)
        # Safety override: no/short address → cannot confidently skip
        if not address_text or len(address_text.strip()) < 5:
            skip_layer2 = False
        return {
            "geography_qualifies": geo,
            "skip_layer2": skip_layer2,
        }

    # ------------------------------------------------------------------
    # Layer 2 — deep qualification + competitor check, single grounded call
    # Returns: verdict, tier1_score, tier2_score, disqualifiers,
    #          recommended_action, ideal_contact_titles, is_competitor, notes
    # ------------------------------------------------------------------
    def evaluate_layer2(self, company_name, about_text):
        """Deep qualification + competitor check in a single grounded call."""
        user_message = f"Company: {company_name}\nDescription: {about_text or '(no description provided)'}"
        data = self._call_model(self.config['layer2_prompt'], user_message, use_grounding=True)
        # Normalize list fields to comma-joined strings
        titles = data.get("ideal_contact_titles", [])
        if isinstance(titles, list):
            titles = ", ".join(titles)
        disqualifiers = data.get("disqualifiers", [])
        if isinstance(disqualifiers, list):
            disqualifiers = ", ".join(disqualifiers) if disqualifiers else "None"
        return {
            "verdict":              data.get("verdict", "NOT ICP"),
            "tier1_score":          data.get("tier1_score", 0),
            "tier2_score":          data.get("tier2_score", 0),
            "disqualifiers":        disqualifiers,
            "recommended_action":   data.get("recommended_action", "Disqualify"),
            "ideal_contact_titles": titles,
            "is_competitor":        data.get("is_competitor", "No"),
            "notes":                data.get("notes", ""),
        }

    # ------------------------------------------------------------------
    # ICP mapping — rule-based check on Layer 2 results
    # ------------------------------------------------------------------
    def map_icp(self, l2):
        """Maps Layer 2 verdict to Yes/No for Is_Company_ICP."""
        verdict = l2.get("verdict", "NOT ICP")
        return "Yes" if verdict in self.icp_verdicts else "No"

    # ------------------------------------------------------------------
    # Main run
    # ------------------------------------------------------------------
    def run(self, input_file, output_file="icp_validated_data.xlsx"):
        print(f"Loading data from {input_file}...")
        df = pd.read_excel(input_file)

        if 'Company' not in df.columns:
            raise ValueError("Excel file must contain a 'Company' column.")

        os.makedirs("outputs", exist_ok=True)

        unique_companies = df.drop_duplicates(subset=['Company']).dropna(subset=['Company'])
        total_unique = len(unique_companies)
        company_about   = dict(zip(df['Company'], df.get('Company_About',   pd.Series(dtype=str)).fillna('')))
        company_website = dict(zip(df['Company'], df.get('Company_Website', pd.Series(dtype=str)).fillna('')))

        company_results = {}  # company_name -> {verdict, is_icp, is_competitor, notes, ...}

        # ── Layer 1 (geography filter) is disabled — all companies go straight to Layer 2 ──
        # To re-enable, uncomment the block below and remove the two lines after it.
        #
        # print(f"\n[Phase 1] Layer 1 classification for {total_unique} companies (no grounding)...")
        # needs_layer2 = []
        # skipped = []
        #
        # def run_layer1(row):
        #     name    = row['Company']
        #     address = company_address.get(name, '')
        #     result  = self.evaluate_layer1(name, address)
        #     return name, result
        #
        # with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
        #     futures = {executor.submit(run_layer1, row): row['Company']
        #                for _, row in unique_companies.iterrows()}
        #     done = 0
        #     for future in as_completed(futures):
        #         name, result = future.result()
        #         company_results[name] = {
        #             "l1_geography":   result["geography_qualifies"],
        #             "l1_skip_layer2": result["skip_layer2"],
        #             "verdict": "", "tier1_score": "", "tier2_score": "",
        #             "disqualifiers": "", "recommended_action": "",
        #             "ideal_contact_titles": "", "is_competitor": "", "notes": "", "is_icp": "",
        #         }
        #         if result["skip_layer2"]:
        #             company_results[name]["is_icp"] = "No"
        #             skipped.append(name)
        #         else:
        #             needs_layer2.append(name)
        #         done += 1
        #         if done % 100 == 0 or done == total_unique:
        #             print(f"  Layer 1: {done}/{total_unique} done  "
        #                   f"({len(skipped)} skipped, {len(needs_layer2)} queued for L2)")
        # print(f"  → {len(skipped)} skipped. {len(needs_layer2)} going to Layer 2.")
        # ckpt1 = pd.DataFrame([
        #     {"Company": n, "L1_Geography": r["l1_geography"], "L1_Skip_Layer2": r["l1_skip_layer2"]}
        #     for n, r in company_results.items()
        # ])
        # ckpt1.to_excel("outputs/checkpoint_layer1.xlsx", index=False)
        # print("  [Checkpoint] outputs/checkpoint_layer1.xlsx saved.")

        needs_layer2 = list(unique_companies['Company'])
        for name in needs_layer2:
            company_results[name] = {
                "verdict":            "",
                "tier1_score":        "",
                "tier2_score":        "",
                "disqualifiers":      "",
                "recommended_action": "",
                "ideal_contact_titles": "",
                "is_competitor":      "",
                "notes":              "",
                "is_icp":             "",
            }

        # ── Layer 2 — full ICP qualification with web search ──
        print(f"\n[Layer 2] ICP qualification (web search) for {len(needs_layer2)} companies...")

        def run_layer2(name):
            about = company_about.get(name, '')
            result = self.evaluate_layer2(name, about)
            return name, result

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {executor.submit(run_layer2, name): name for name in needs_layer2}
            done = 0
            for future in as_completed(futures):
                name, result = future.result()
                # Update with confirmed industry and all qualification fields
                company_results[name]["verdict"]              = result["verdict"]
                company_results[name]["tier1_score"]          = result["tier1_score"]
                company_results[name]["tier2_score"]          = result["tier2_score"]
                company_results[name]["disqualifiers"]        = result["disqualifiers"]
                company_results[name]["recommended_action"]   = result["recommended_action"]
                company_results[name]["ideal_contact_titles"] = result["ideal_contact_titles"]
                company_results[name]["is_competitor"]        = result["is_competitor"]
                company_results[name]["notes"]                = result["notes"]
                icp_verdict = self.map_icp(result)
                company_results[name]["is_icp"] = icp_verdict
                done += 1
                t1   = result.get("tier1_score", 0)
                t2   = result.get("tier2_score", 0)
                verd = (result.get("verdict") or "NOT ICP")[:16]
                flag = "✓ ICP" if icp_verdict == "Yes" else "✗"
                print(f"  [{done:>4}/{len(needs_layer2)}] {flag}  T1:{t1}/5 T2:{t2}/5  {verd:<16}  {name[:50]}")

        icp_companies = [n for n, r in company_results.items() if r["is_icp"] == "Yes"]
        print(f"\n  → {len(icp_companies)} ICP companies out of {len(needs_layer2)} processed.")

        # ── Checkpoint: save internal Layer 2 detail (not written to output file) ──
        ckpt2 = pd.DataFrame([
            {"Company": n, "Verdict": r["verdict"], "Tier1_Score": r["tier1_score"],
             "Tier2_Score": r["tier2_score"], "Disqualifiers": r["disqualifiers"],
             "Recommended_Action": r["recommended_action"], "Ideal_Contact_Titles": r["ideal_contact_titles"],
             "Is_Competitor": r["is_competitor"], "ICP_Notes": r["notes"], "Is_Company_ICP": r["is_icp"]}
            for n, r in company_results.items() if r["verdict"] != ""
        ])
        ckpt2.to_excel("outputs/checkpoint_layer2.xlsx", index=False)
        print("  [Checkpoint] outputs/checkpoint_layer2.xlsx saved.")

        # ── Write only 3 output columns to the final Excel ──
        # ICP_Verdict is also written; Ideal_Contact_Titles kept internal (checkpoint only):
        # df['Ideal_Contact_Titles'] = df['Company'].map(lambda x: company_results.get(x, {}).get('ideal_contact_titles', ''))
        print("\nFinalizing Excel file...")
        df['Is_Company_ICP'] = df['Company'].map(lambda x: company_results.get(x, {}).get('is_icp', ''))
        df['ICP_Verdict']    = df['Company'].map(lambda x: company_results.get(x, {}).get('verdict', ''))
        df['Is_Competitor']  = df['Company'].map(lambda x: company_results.get(x, {}).get('is_competitor', ''))
        df['ICP_Notes']      = df['Company'].map(lambda x: company_results.get(x, {}).get('notes', ''))

        df.to_excel(output_file, index=False)
        print(f"Success! Saved results to {output_file}")
        return output_file




if __name__ == "__main__":
    validator = CompanyICPValidator()
    validator.run(
        input_file="CMIA-Conference-Directory.xlsx",
        output_file="CMIA-Conference-Directory.xlsx",
    )

