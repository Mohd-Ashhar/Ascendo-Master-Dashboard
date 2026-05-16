// Shape mirrors mastersheet_filter.py::FilterCriteria and the response
// from /mastersheet/metadata + /mastersheet/filter.

export type FilterCriteria = {
  seniorities: string[];
  functions: string[];
  industries: string[];
  countries: string[];
  min_headcount: number | null;
  company_icp_only: boolean;
  contact_icp_only: boolean;
};

export type Metadata = {
  seniorities: string[];
  functions: string[];
  industries: string[];
  countries: string[];
  default_countries: string[];
  default_min_headcount: number;
  total_rows: number;
};

export type MqlRow = Record<string, string | number | null>;

export type FilterResponse = {
  total: number;
  limit: number;
  offset: number;
  rows: MqlRow[];
};

export type ExportFormat = "csv" | "xlsx" | "pdf";

export function emptyCriteria(): FilterCriteria {
  return {
    seniorities: [],
    functions: [],
    industries: [],
    countries: [],
    min_headcount: null,
    company_icp_only: false,
    contact_icp_only: false,
  };
}
