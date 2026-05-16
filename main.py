import sys
import os
import asyncio
from dotenv import load_dotenv
load_dotenv()  # Loads GEMINI_API_KEY from .env if present
import pandas as pd
from scraper import LLMScraper
from company_icp import CompanyICPValidator
from contact_finder import ContactFinder
from contact_icp import ContactICPValidator
from linkedin_url import LinkedInFinder
from email_gen import OutreachGenerator
from key_manager import get_api_key

class AscendoOrchestrator:
    def __init__(self, api_key: str = None):
        # Use provided key, runtime key from key_manager, or env var (in that order)
        self.api_key = api_key or get_api_key()

    def step_1_scrape(self, output_name="raw_attendees.xlsx"):
        """Step 1: Scrape the conference directory using LLMScraper (Playwright + Gemini).
        
        Requires env vars:
          SCRAPE_URL    — target conference/directory URL to scrape
          SCRAPE_FIELDS — comma-separated fields to extract (default: name,title,company,linkedin)
        Optional:
          SCRAPER_USERNAME / SCRAPER_PASSWORD — for sites requiring login
        """
        print(f"\n>>> [STEP 1] Data Collection -> {output_name}")
        url = os.environ.get("SCRAPE_URL", "").strip()
        if not url:
            raise EnvironmentError(
                "SCRAPE_URL environment variable is not set. "
                "Set SCRAPE_URL to the target conference directory URL before running /scrape."
            )
        fields_raw = os.environ.get("SCRAPE_FIELDS", "name,title,company,linkedin")
        fields = [f.strip() for f in fields_raw.split(",") if f.strip()]
        credentials = {}
        if os.environ.get("SCRAPER_USERNAME"):
            credentials["username"] = os.environ["SCRAPER_USERNAME"]
        if os.environ.get("SCRAPER_PASSWORD"):
            credentials["password"] = os.environ["SCRAPER_PASSWORD"]
        scraper = LLMScraper(
            url=url,
            fields=fields,
            output=output_name,
            demo=False,
            credentials=credentials or None,
            api_key=self.api_key,
        )
        asyncio.run(scraper.run())
        return output_name

    def step_2_validate(self, input_file):
        """Step 2: Company ICP → Contact Finder → Contact ICP (full validation)."""
        print(f"\n>>> [STEP 2] ICP Validation on {input_file}")
        comp_file    = self.step_2a_validate_company(input_file)
        enriched     = self.step_2c_find_contacts(comp_file)
        return self.step_2b_validate_contact(enriched)

    def step_2a_validate_company(self, input_file):
        """
        Step 2a: Company ICP Validation only.
        Agent : CompanyICPValidator (compicp.py)
        Method: Claude claude-3-5-haiku + web_search tool
        Adds  : Is_Company_ICP, LLM_Ascendo_Industry
        """
        print(f"\n>>> [STEP 2a] Company ICP Check on {input_file}")
        output_name = f"comp_validated_{os.path.basename(input_file)}"
        comp_val = CompanyICPValidator(api_key=self.api_key)
        result = comp_val.run(input_file=input_file, output_file=output_name)
        print(f"Done! Company validation saved: {result}")
        return result

    def step_2c_find_contacts(self, input_file):
        """
        Step 2c: Contact Finder — for ICP companies with no people attached.
        Agent : ContactFinder (contact_finder.py)
        Method: Gemini gemini-2.5-flash with Google Search grounding
        Action: Injects new rows for found decision-makers at exhibitor-only ICP companies
        Adds  : Name, Title_Conference_Site, LinkedIn_URL rows; marks Contact_Source = 'Agent'
        """
        print(f"\n>>> [STEP 2c] Contact Finder on {input_file}")
        output_name = f"contacts_found_{os.path.basename(input_file)}"
        finder = ContactFinder(api_key=self.api_key)
        result = finder.run(input_file=input_file, output_file=output_name)
        print(f"Done! Contact finder saved: {result}")
        return result

    def step_2b_validate_contact(self, input_file, prompt_version="v2"):
        """
        Step 2b: Contact ICP Validation only (requires Is_Company_ICP column).
        Agent : ContactICPValidator (contacticp.py)
        Method: Regex patterns (Layer 1) → Gemini LLM fallback (Layer 2)
        Adds  : Is_Contact_ICP, Is_Decision_Maker, Contact_ICP_Method
        prompt_version: 'v1' (strict) or 'v2' (broader, default)
        """
        print(f"\n>>> [STEP 2b] Contact ICP Check on {input_file} [prompt={prompt_version}]")
        contact_val = ContactICPValidator(prompt_version=prompt_version, api_key=self.api_key)
        df = pd.read_excel(input_file)
        final_val_df = contact_val.run(df)
        output_name = f"validated_{os.path.basename(input_file)}"
        final_val_df.to_excel(output_name, index=False)
        print(f"Done! Contact validation saved: {output_name}")
        return output_name

    def step_3_enrich(self, input_file):
        """Step 3: LinkedIn URL Finding only (About column comes from Contact ICP)."""
        print(f"\n>>> [STEP 3] LinkedIn URL Enrichment on {input_file}")
        return self.step_3a_find_linkedin(input_file)

    def step_3a_find_linkedin(self, input_file):
        """
        Step 3a: LinkedIn URL finding only.
        Agent : LinkedInFinder (linkdurl.py)
        Method: DuckDuckGo search → LinkedIn /in/ URL match + Sales Navigator conversion
        Adds  : LinkedIn_URL, SN_URL
        """
        print(f"\n>>> [STEP 3a] LinkedIn Finder on {input_file}")
        output_name = f"linkedin_{os.path.basename(input_file)}"
        finder = LinkedInFinder()
        result = finder.run(input_file=input_file, output_file=output_name)
        print(f"Done! LinkedIn URLs saved: {result}")
        return result

    def step_5_message(self, input_file):
        """Step 5: Automated App Messaging (Human-in-Command)."""
        print(f"\n>>> [STEP 5] App Outreach on {input_file}")
        messager = AppMessager()
        messager.run_outreach(input_file=input_file)

    def step_6_email_gen(self, input_file):
        """Step 6: AI Outreach Generation (Multi-channel)."""
        print(f"\n>>> [STEP 6] AI Content Generation on {input_file}")
        generator = OutreachGenerator(api_key=self.api_key)
        # This preserves all 214 rows while only generating for ICPs
        return generator.run(input_file=input_file, output_file=f"final_ready_{input_file}")

if __name__ == "__main__":
    bot = AscendoOrchestrator()
    
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        user_file = sys.argv[2] if len(sys.argv) > 2 else "Final_FEMS_Attendee_Directory.xlsx"

        if cmd == "/scrape":
            bot.step_1_scrape(user_file)
        
        elif cmd == "/validate":
            bot.step_2_validate(user_file)

        elif cmd == "/validate-company":
            bot.step_2a_validate_company(user_file)

        elif cmd == "/find-contacts":
            bot.step_2c_find_contacts(user_file)

        elif cmd == "/validate-contact":
            bot.step_2b_validate_contact(user_file)

        elif cmd == "/enrich":
            bot.step_3_enrich(user_file)

        elif cmd == "/find-linkedin":
            bot.step_3a_find_linkedin(user_file)

        elif cmd == "/message":
            bot.step_5_message(user_file)
            
        elif cmd == "/emailgen":
            bot.step_6_email_gen(user_file)
            
        elif cmd == "/full-run":
            # Start to Finish Pipeline
            raw  = bot.step_1_scrape()
            val  = bot.step_2_validate(raw)   # 2a → 2c → 2b
            enr  = bot.step_3_enrich(val)
            bot.step_6_email_gen(enr)
            print("\n>>> FULL PIPELINE COMPLETED SUCCESSFULLY.")
    else:
        print("\nAscendo Pipeline Commands:")
        print("  python main.py /scrape             -> Step 1  : Selenium scraper")
        print("  python main.py /validate    <file> -> Step 2  : Company ICP -> Contact Finder -> Contact ICP")
        print("  python main.py /validate-company  <file> -> Step 2a: Company ICP only")
        print("  python main.py /find-contacts     <file> -> Step 2c: Find contacts for ICP companies")
        print("  python main.py /validate-contact  <file> -> Step 2b: Contact ICP only")
        print("  python main.py /enrich      <file> -> Step 3  : LinkedIn Only")
        print("  python main.py /find-linkedin <file>   -> Step 3a: LinkedIn URLs only")
        print("  python main.py /emailgen    <file> -> Step 6  : Outreach emails")
        print("  python main.py /message     <file> -> Step 5  : App messaging")
        print("  python main.py /full-run           -> All steps (Start to Finish)")