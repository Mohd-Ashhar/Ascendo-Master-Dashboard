import os
import pandas as pd
import json
import re
import yaml
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from api_tracker import record
from google import genai
from google.genai import types
from key_manager import get_api_key

class OutreachGenerator:
    def __init__(self, config_path="email_gen.yaml", api_key: str = None):
        """Initializes the generator with Karpagam's persona and Vertex AI Gemini."""
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)
        # Vertex AI (commented out — using Gemini API instead)
        # self.client = genai.Client(
        #     vertexai=True,
        #     project=self.config['project'],
        #     location=self.config['location']
        # )
        self.client = genai.Client(api_key=api_key or get_api_key())

    def generate_outreach(self, row):
        """Calls Gemini to generate personalized email + LinkedIn message."""
        llm_about = str(row.get('LLM_About') or '').strip()
        original_about = str(row.get('About') or '').strip()
        bio = llm_about if llm_about and llm_about.lower() not in ('nan', 'none', '') else original_about or 'N/A'

        user_input = f"""
{self.config['persona']}

--- CONFERENCE CONTEXT & KEY POINTS ---
{self.config['global_notes']}

--- LEAD DATA ---
Name: {row.get('Name')}
Title: {row.get('Title_Conference_Site')}
Company: {row.get('Company')}
Bio/About: {bio}

--- TASK ---
{self.config['prompt_template']}
"""
        for attempt in range(3):
            try:
                response = self.client.models.generate_content(
                    model=self.config['model'],
                    contents=user_input,
                    config=types.GenerateContentConfig(
                        max_output_tokens=self.config['max_tokens'],
                        temperature=self.config['temperature'],
                    )
                )
                record("email_gen", model=self.config['model'], usage_metadata=response.usage_metadata)
                text = response.text.strip()
                # Strip markdown code fences
                if text.startswith('```'):
                    text = re.sub(r'^```(?:json)?\s*\n?', '', text)
                    text = re.sub(r'\n?```\s*$', '', text).strip()
                return json.loads(text)
            except Exception as e:
                print(f"  [!] Attempt {attempt+1} failed for {row.get('Name')}: {e}")
                if attempt == 2:
                    return {"email_subject": "Error", "email_body": str(e), "linkedin_message": "Error"}

    def run(self, input_file, output_file="final_outreach_list.xlsx"):
        """Processes all ICP contacts in parallel with 20 workers."""
        print(f"Loading data from {input_file}...")
        df = pd.read_excel(input_file)

        df['Email_Subject'] = ""
        df['Email_Body'] = ""
        df['LN_Message'] = ""

        mask = (df['Is_Contact_ICP'].astype(str).str.lower() == "yes")
        targets = df[mask]
        total = len(targets)
        max_workers = self.config.get('max_workers', 20)
        print(f"Generating outreach for {total} ICP contacts (workers: {max_workers})...")

        lock = threading.Lock()
        completed = [0]

        def process_row(args):
            idx, row = args
            result = self.generate_outreach(row)
            with lock:
                df.at[idx, 'Email_Subject'] = result.get('email_subject', '')
                df.at[idx, 'Email_Body'] = result.get('email_body', '')
                df.at[idx, 'LN_Message'] = result.get('linkedin_message', '')
                completed[0] += 1
                df.to_excel(output_file, index=False)
                print(f"[{completed[0]}/{total}] {row.get('Name')} @ {row.get('Company')}")

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(process_row, (idx, row))
                       for idx, row in targets.iterrows()]
            for future in as_completed(futures):
                future.result()

        print(f"Done! Saved to {output_file}")

        # Generate all-rows lookup file (Name + 3 columns, blank for non-ICP)
        allrows_file = output_file.replace('.xlsx', '_allrows.xlsx')
        lookup = pd.DataFrame()
        lookup['Name'] = df['Name']
        for col in ['Email_Subject', 'Email_Body', 'LN_Message']:
            lookup[col] = df[col].fillna('').astype(str).str.replace('\n', ' ', regex=False).str.strip().replace('nan', '').replace('None', '')
        lookup.to_excel(allrows_file, index=False)
        print(f"All-rows lookup saved to {allrows_file}")

        return output_file

if __name__ == "__main__":
    generator = OutreachGenerator()
    generator.run(
        input_file="outputs/CONEXPO_Exhibitors_enriched.xlsx",
        output_file="outputs/CONEXPO_Outreach.xlsx"
    )