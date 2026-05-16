import pandas as pd
from ddgs import DDGS
import time
import re
import yaml
from urllib.parse import quote
# -- Selenium (member ID scraping) -- uncomment when Chrome is logged into LinkedIn
# from selenium import webdriver
# from selenium.webdriver.chrome.options import Options
# from selenium.common.exceptions import WebDriverException

class LinkedInFinder:
    def __init__(self, config_path="linkedin_url.yaml"):
        """Initializes the finder with search settings from YAML."""
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)
        # self.driver = self._connect_chrome()  # enable when LinkedIn is logged in

    def _connect_chrome(self):
        """Attach to the already-open Chrome on port 9222 (same session as scraper)."""
        try:
            opts = Options()
            opts.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
            driver = webdriver.Chrome(options=opts)
            print("[LinkedIn] Connected to Chrome via remote debug port.")
            return driver
        except WebDriverException as e:
            print(f"[LinkedIn] WARNING: Could not connect to Chrome — SN URLs will be skipped. ({e})")
            return None

    # -- Member ID scraping via Selenium (requires Chrome logged into LinkedIn) --
    # def _connect_chrome(self):
    #     """Attach to the already-open Chrome on port 9222 (same session as scraper)."""
    #     try:
    #         opts = Options()
    #         opts.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
    #         driver = webdriver.Chrome(options=opts)
    #         print("[LinkedIn] Connected to Chrome via remote debug port.")
    #         return driver
    #     except WebDriverException as e:
    #         print(f"[LinkedIn] WARNING: Could not connect to Chrome — SN URLs will be skipped. ({e})")
    #         return None

    # def to_sales_nav_url_memberid(self, linkedin_url, name=""):
    #     if not self.driver or not linkedin_url:
    #         return None
    #     try:
    #         clean_url = linkedin_url.split('?')[0].rstrip('/')
    #         self.driver.get(clean_url)
    #         time.sleep(3)
    #         source = self.driver.page_source
    #         match = re.search(r'urn:li:fs_miniProfile:(ACoA[A-Za-z0-9_-]+)', source)
    #         if match:
    #             profile_id = match.group(1)
    #             safe_name = re.sub(r'[^a-zA-Z0-9]', '-', name).strip('-').lower()
    #             return f"https://www.linkedin.com/sales/people/{profile_id},{safe_name}"
    #         return None
    #     except Exception as e:
    #         print(f"  [!] SN URL extraction failed: {e}")
    #         return None

    def to_sales_nav_url(self, linkedin_url, name="", company=""):
        """
        Builds a Sales Navigator people-search URL pre-filled with name + company.
        Opens directly to the right person in ~1 click.
        """
        try:
            keyword = f"{name} {company}".strip() if company else name
            encoded = quote(keyword)
            return (
                f"https://www.linkedin.com/sales/search/people"
                f"?query=(spellCorrectionEnabled%3Atrue%2CkeyWords%3A{encoded})"
            )
        except Exception:
            return None

    def find_profile(self, name, company):
        """Constructs a query and searches DuckDuckGo for LinkedIn profiles."""
        company_str = f'"{company}"' if pd.notna(company) else ""
        query = f'"{name}" {company_str} {self.config["search_settings"]["site_filter"]}'
        
        try:
            results = DDGS().text(query, max_results=self.config['search_settings']['max_results'])
            for result in results:
                url = result.get('href', '')
                if 'linkedin.com/in/' in url:
                    return url
            return None
        except Exception as e:
            print(f"  [!] Search error for {name}: {e}")
            return None

    def run(self, input_file, output_file="contacts_updated.xlsx"):
        """Iterates through leads to find and verify LinkedIn URLs."""
        print(f"Loading data from {input_file}...")
        try:
            df = pd.read_excel(input_file)
        except FileNotFoundError:
            print(f"Error: Could not find '{input_file}'.")
            return

        if 'LinkedIn_URL' not in df.columns:
            df['LinkedIn_URL'] = None
        if 'SN_URL' not in df.columns:
            df['SN_URL'] = None

        # Backfill SN_URL for rows that already have a LinkedIn URL but no SN_URL
        existing_ln = df['LinkedIn_URL'].notna() & (df['LinkedIn_URL'].astype(str).str.strip() != "") & \
                      (df['SN_URL'].isna() | (df['SN_URL'].astype(str).str.strip() == ""))
        for idx in df[existing_ln].index:
            sn = self.to_sales_nav_url(
                df.at[idx, 'LinkedIn_URL'],
                name=df.at[idx, 'Name'],
                company=df.at[idx, 'Company'] if 'Company' in df.columns else ""
            )
            if sn:
                df.at[idx, 'SN_URL'] = sn

        updated_count = 0
        # Only search for rows where name exists but LinkedIn is missing
        targets = df[df['Name'].notna() & (df['LinkedIn_URL'].isna() | (df['LinkedIn_URL'].astype(str).str.strip() == ""))]

        for index, row in targets.iterrows():
            name = row['Name']
            company = row.get('Company', 'Unknown Company')
            print(f"\nSearching for: {name} @ {company}...")
            
            new_url = self.find_profile(name, company)
            
            if new_url:
                print(f"  -> Found: {new_url}")
                # choice = input("  -> Press [Enter] to save, or 'n' to reject: ")
                # if choice.strip().lower() != 'n':
                df.at[index, 'LinkedIn_URL'] = new_url
                sn_url = self.to_sales_nav_url(new_url, name=name, company=company)
                if sn_url:
                    df.at[index, 'SN_URL'] = sn_url
                    print(f"  -> SN: {sn_url}")
                updated_count += 1
                print("  [Saved]")
                # else:
                #     print("  [Rejected]")
            else:
                print("  -> No profile found.")
            
            time.sleep(self.config['search_settings']['delay_seconds'])
            # Incremental save to prevent data loss
            df.to_excel(output_file, index=False)

        print(f"\nFinished. Updated {updated_count} profiles. Saved to {output_file}.")
        return output_file

if __name__ == "__main__":
    # For standalone testing
    finder = LinkedInFinder()
    finder.run(input_file="Final_FEMS_Attendee_Directory.xlsx")