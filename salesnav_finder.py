import pandas as pd
import yaml
from urllib.parse import quote


class SalesNavFinder:
    def __init__(self, config_path="salesnav_finder.yaml"):
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)

    def to_sales_nav_url(self, linkedin_url, name="", company=""):
        """
        Builds a Sales Navigator people-search URL pre-filled with name + company.
        Opens directly to the right person in ~1 click.
        Note: linkedin_url is accepted for future member-ID based lookup but
        the current implementation uses name + company keyword search.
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

    def run(self, input_file, output_file="contacts_with_sn.xlsx"):
        """Generates SN URLs for all rows that have a LinkedIn URL but no SN URL."""
        print(f"Loading data from {input_file}...")
        try:
            df = pd.read_excel(input_file)
        except FileNotFoundError:
            print(f"Error: Could not find '{input_file}'.")
            return

        if 'SN_URL' not in df.columns:
            df['SN_URL'] = None

        # Only process rows that have a LinkedIn URL but are missing an SN URL
        targets = df[
            df['LinkedIn_URL'].notna() &
            (df['LinkedIn_URL'].astype(str).str.strip() != "") &
            (df['SN_URL'].isna() | (df['SN_URL'].astype(str).str.strip() == ""))
        ]
        print(f"  {len(targets)} rows with LinkedIn URL but missing SN URL.")

        updated_count = 0
        for index, row in targets.iterrows():
            name    = row.get('Name', '')
            company = row.get('Company', '')
            sn_url  = self.to_sales_nav_url(row['LinkedIn_URL'], name=name, company=company)
            if sn_url:
                df.at[index, 'SN_URL'] = sn_url
                updated_count += 1

        df.to_excel(output_file, index=False)
        print(f"Finished. Generated {updated_count} SN URLs. Saved to {output_file}.")
        return output_file


if __name__ == "__main__":
    finder = SalesNavFinder()
    finder.run(input_file="icp_with_linkedin.xlsx", output_file="icp_with_sn.xlsx")
