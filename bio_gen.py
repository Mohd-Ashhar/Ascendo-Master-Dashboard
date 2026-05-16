import os
import pandas as pd
import time
import yaml
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from api_tracker import record
from google import genai
from google.genai import types
from key_manager import get_api_key

class ProfileEnricher:
    def __init__(self, config_path="bio_gen.yaml", api_key: str = None):
        """Initializes the Enricher with Vertex AI Gemini and YAML config."""
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)
        # Vertex AI (commented out — using Gemini API instead)
        # self.client = genai.Client(
        #     vertexai=True,
        #     project=self.config['project'],
        #     location=self.config['location']
        # )
        self.client = genai.Client(api_key=api_key or get_api_key())

    def research_person(self, name, title, company, linkedin_url):
        """Researches a single contact using Gemini with Google Search grounding."""
        prompt = self.config['prompt_template'].format(
            name=name,
            title=title,
            company=company,
            linkedin_url=linkedin_url
        )

        for attempt in range(3):
            try:
                response = self.client.models.generate_content(
                    model=self.config['model'],
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        tools=[types.Tool(google_search=types.GoogleSearch())],
                        max_output_tokens=self.config['max_tokens'],
                        temperature=0,
                    )
                )
                record("bio_gen", model=self.config['model'], usage_metadata=response.usage_metadata)
                text = response.text.strip()
                # Return None if model couldn't find reliable info
                if text == 'NO_DATA' or any(p in text.lower() for p in [
                    'unable to provide', 'i am unable', 'cannot provide',
                    'no information', 'could not find', 'no public information'
                ]):
                    return None
                # Detect boilerplate/dumped webpage content:
                # if many lines contain the same repeated pattern it's raw page content
                lines = [l.strip() for l in text.splitlines() if l.strip()]
                if len(lines) > 10:
                    repeated = sum(1 for l in lines if 'is a great place' in l.lower() or l.lower().startswith('general kinematics is'))
                    if repeated > 3:
                        return None
                return text
            except Exception as e:
                print(f"  [!] Attempt {attempt+1} failed: {e}")
                if attempt < 2:
                    time.sleep(self.config['retry_delay'])

        return None

    def run(self, input_file, output_file):
        """Enriches all Contact ICP leads, appending AI bio to any existing About."""
        print(f"Loading data from {input_file}...")
        df = pd.read_excel(input_file, sheet_name='Sheet1')

        # Process all rows where Is_Contact_ICP = Yes
        mask = (df['Is_Contact_ICP'].astype(str).str.lower() == 'yes')
        targets = df[mask].copy()
        total_targets = len(targets)
        max_workers = self.config.get('max_workers', 10)
        print(f"Generating bios for {total_targets} qualified contacts (workers: {max_workers})...")

        # Initialize LLM_About column — blank for all rows
        if 'LLM_About' not in df.columns:
            df['LLM_About'] = None

        lock = threading.Lock()
        completed = [0]

        def process_row(args):
            index, row = args
            name = row.get('Name', 'Unknown')
            bio = self.research_person(
                name=name,
                title=row.get('Title_Conference_Site', 'Professional'),
                company=row.get('Company', 'N/A'),
                linkedin_url=row.get('LinkedIn_URL', '')
            )
            if bio is None:
                new_llm_about = None
            else:
                new_llm_about = bio

            with lock:
                df.at[index, 'LLM_About'] = new_llm_about
                completed[0] += 1
                df.to_excel(output_file, index=False)
                print(f"[{completed[0]}/{total_targets}] {name} @ {row.get('Company')}")

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(process_row, (index, row))
                       for index, row in targets.iterrows()]
            for future in as_completed(futures):
                future.result()  # re-raise any exceptions

        print(f"Done! Enriched data saved to {output_file}")
        return output_file

if __name__ == "__main__":
    enricher = ProfileEnricher()
    enricher.run(
        input_file="CONEXPO_Exhibitors_ 2 copy.xlsx",
        output_file="outputs/CONEXPO_Exhibitors_enriched.xlsx"
    )