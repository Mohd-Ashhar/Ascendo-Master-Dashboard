import os
import pandas as pd
import re
import yaml
import json
from api_tracker import record
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from google import genai
from google.genai import types
from key_manager import get_api_key

_VERSION_CONFIG = {
    "v1": "contact_icp_v1.yaml",
    "v2": "contact_icp_v2.yaml",
}

class ContactICPValidator:
    def __init__(self, config_path="contact_icp.yaml", prompt_version: str = None, api_key: str = None):
        """
        Initializes the Validator.
        prompt_version: "v1" or "v2" — overrides config_path if provided.
        Defaults to contact_icp.yaml (which is v1 baseline) if neither is given.
        """
        if prompt_version:
            config_path = _VERSION_CONFIG.get(prompt_version.lower(), config_path)
        with open(config_path, 'r') as f:
            config = yaml.safe_load(f)
            self.llm_config = config.get('llm', {})
            self.max_workers = config.get('max_workers', 25)

        # Vertex AI (commented out — using Gemini API instead)
        # self.client = genai.Client(
        #     vertexai=True,
        #     project="ascendo-gtm",
        #     location="us-central1"
        # )
        self.client = genai.Client(api_key=api_key or get_api_key())

    def _llm_check(self, name, title, company, about=None, linkedin_url=None):
        """
        Primary evaluator: grounded Gemini call using the Economic Buyer Filter.
        Uses Google Search grounding to look up the person's LinkedIn profile and
        any public information about their role and responsibilities.
        Returns a dict: {is_contact_icp, is_decision_maker, persona_type, reason}
        """
        about_clean = (about or "Not available")[:1500]
        prompt = (self.llm_config['prompt_template']
            .replace('{name}', str(name))
            .replace('{title}', str(title))
            .replace('{company}', str(company))
            .replace('{linkedin_url}', str(linkedin_url) if linkedin_url else "Not available")
            .replace('{about}', about_clean)
        )

        use_grounding = self.llm_config.get('grounded', False)
        tools = [types.Tool(google_search=types.GoogleSearch())] if use_grounding else []

        for attempt in range(3):
            try:
                cfg = types.GenerateContentConfig(
                    temperature=0,
                    max_output_tokens=self.llm_config.get('max_tokens', 1024),
                    tools=tools if tools else None,
                )
                response = self.client.models.generate_content(
                    model=self.llm_config['model'],
                    contents=prompt,
                    config=cfg,
                )
                record("contact_icp", model=self.llm_config['model'], usage_metadata=response.usage_metadata)
                text = response.text.strip()
                text = re.sub(r'^```json\s*', '', text)
                text = re.sub(r'```\s*$', '', text).strip()

                match = re.search(r'\{.*\}', text, re.DOTALL)
                if match:
                    data = json.loads(match.group())
                else:
                    icp_m     = re.search(r'"is_contact_icp"\s*:\s*"(Yes|No)"', text, re.IGNORECASE)
                    dm_m      = re.search(r'"is_decision_maker"\s*:\s*"(Yes|No)"', text, re.IGNORECASE)
                    persona_m = re.search(r'"persona_type"\s*:\s*"([^"]+)"', text, re.IGNORECASE)
                    reason_m  = re.search(r'"reason"\s*:\s*"([^"]+)"', text, re.IGNORECASE)
                    if icp_m or dm_m:
                        data = {
                            "is_contact_icp":    icp_m.group(1) if icp_m else "No",
                            "is_decision_maker": dm_m.group(1) if dm_m else "No",
                            "persona_type":      persona_m.group(1) if persona_m else "Irrelevant",
                            "reason":            reason_m.group(1) if reason_m else "",
                        }
                    else:
                        raise ValueError(f"No JSON found in response: {text[:300]}")

                return {
                    "is_contact_icp":    str(data.get("is_contact_icp", "No")).strip(),
                    "is_decision_maker": str(data.get("is_decision_maker", "No")).strip(),
                    "persona_type":      str(data.get("persona_type", "Irrelevant")).strip(),
                    "reason":            str(data.get("reason", "")).strip(),
                }
            except Exception as e:
                print(f"  [!] LLM error for {name} (attempt {attempt+1}): {e}")
                if attempt < 2:
                    time.sleep(5)

        return {"is_contact_icp": "No", "is_decision_maker": "No",
                "persona_type": "Irrelevant", "reason": "LLM call failed after 3 attempts"}

    def _process_row(self, index, row):
        """
        Process a single row via grounded LLM. Skips non-ICP company rows.
        Returns (index, is_contact_icp, is_decision_maker, persona_type, reason).
        """
        company_is_icp = str(row.get('Is_Company_ICP', '')).strip().lower() == "yes"
        is_speaker    = str(row.get('is_speaker', '')).strip().lower() == "yes"
        has_name      = bool(str(row.get('Name', '') or '').strip())
        # Process conference speakers at ICP companies OR agent-found contacts (Name set, is_speaker=No)
        if not company_is_icp or not (is_speaker or has_name):
            return index, "", "", "", ""

        name         = str(row.get('Name', '') or '')
        title        = str(row.get('Title_Conference_Site', '') or '')
        company      = str(row.get('Company', '') or '')
        about        = str(row.get('About', '') or '')
        linkedin_url = str(row.get('LinkedIn_URL', '') or '')

        result = self._llm_check(name, title, company, about, linkedin_url)

        icp     = result['is_contact_icp']
        dm      = result['is_decision_maker']
        persona = result['persona_type']
        reason  = result['reason']

        symbol = "✓" if icp == "Yes" else "✗"
        print(f"  [{symbol}] {icp:<3}  {persona:<16}  {name} | {title}")

        return index, icp, dm, persona, reason

    def run(self, df, prefix=""):
        """
        Validates all contacts at ICP companies using a single grounded LLM call per row.
        Adds three columns (prefixed): Is_Contact_ICP, Is_Decision_Maker, About.
        Use prefix="V2_" when running the V2 prompt alongside V1.
        Expects 'Is_Company_ICP' column to already exist (from compicp.py output).
        """
        icp_count = (
            (df['Is_Company_ICP'].str.strip().str.lower() == 'yes') &
            (
                (df['is_speaker'].str.strip().str.lower() == 'yes') |
                (df['Name'].astype(str).str.strip() != '')
            )
        ).sum()
        total = len(df)
        tag = f"[{prefix.rstrip('_')}] " if prefix else ""
        print(f"{tag}Contact ICP validation: {icp_count} speakers at ICP companies "
              f"({total - icp_count} skipped) | max_workers={self.max_workers}")

        df[f'{prefix}Is_Contact_ICP']     = ""
        df[f'{prefix}Is_Decision_Maker']  = ""
        df[f'{prefix}About'] = ""

        rows = list(df.iterrows())
        done = 0

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(self._process_row, index, row): index
                for index, row in rows
            }
            for future in as_completed(futures):
                index, icp, dm, persona, reason = future.result()
                df.at[index, f'{prefix}Is_Contact_ICP']    = icp
                df.at[index, f'{prefix}Is_Decision_Maker'] = dm
                df.at[index, f'{prefix}About'] = reason
                done += 1
                if done % 50 == 0:
                    print(f"  Progress: {done}/{total} rows processed")

        yes_count = (df[f'{prefix}Is_Contact_ICP'] == 'Yes').sum()
        print(f"  Done: {total} rows | {yes_count} {prefix}Is_Contact_ICP = Yes")
        df.drop(columns=['Contact_ICP_Method'], errors='ignore', inplace=True)
        return df

if __name__ == "__main__":
    INPUT_FILE  = "CMIA-Conference-Directory.xlsx"
    OUTPUT_FILE = "CMIA-Conference-Directory.xlsx"

    try:
        data = pd.read_excel(INPUT_FILE)

        # V1 — original ICP criteria
        print("\n=== Running V1 Contact ICP ===")
        v1 = ContactICPValidator(config_path="contact_icp.yaml")
        data = v1.run(data, prefix="")

        # V2 — updated ICP criteria (broader CIO/CTO/CDO, IT Champion persona)
        print("\n=== Running V2 Contact ICP ===")
        v2 = ContactICPValidator(config_path="contact_icp.yaml")
        data = v2.run(data, prefix="V2_")

        data.to_excel(OUTPUT_FILE, index=False)
        print(f"\nDone! Saved to {OUTPUT_FILE}")
    except FileNotFoundError:
        print(f"Error: Could not find {INPUT_FILE}. Run compicp.py first.")