"""
mastersheet_filter.py — Rule-based filter over the Industry Mastersheet.

Loads the `Pivot data` sheet of the Mastersheet workbook into memory once at
process start, then exposes a `filter(criteria)` method that AND-combines a
set of optional masks (seniority, function, industry, headcount, geography,
ICP flags) and returns the matching rows.

No LLM calls. Pure pandas + regex. Vocab lives in mastersheet_filter.yaml.
"""

from __future__ import annotations

import os
import re
import yaml
import pandas as pd
from dataclasses import dataclass, field
from typing import Optional


_DEFAULT_XLSX = os.path.join(
    os.path.dirname(__file__), "Industry based Mastersheet DASHBOARD FINAL.xlsx"
)
_DEFAULT_VOCAB = os.path.join(os.path.dirname(__file__), "mastersheet_filter.yaml")


@dataclass
class FilterCriteria:
    seniorities: list[str] = field(default_factory=list)          # ["vp", "chief", ...]
    functions: list[str] = field(default_factory=list)            # ["field_service", ...]
    industries: list[str] = field(default_factory=list)           # ["medical_devices", ...]
    countries: list[str] = field(default_factory=list)            # ["United States", ...]
    min_headcount: Optional[int] = None                            # e.g. 500
    company_icp_only: bool = False
    contact_icp_only: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> "FilterCriteria":
        return cls(
            seniorities=list(d.get("seniorities") or []),
            functions=list(d.get("functions") or []),
            industries=list(d.get("industries") or []),
            countries=list(d.get("countries") or []),
            min_headcount=d.get("min_headcount"),
            company_icp_only=bool(d.get("company_icp_only", False)),
            contact_icp_only=bool(d.get("contact_icp_only", False)),
        )


class MastersheetFilter:
    def __init__(self, xlsx_path: str = _DEFAULT_XLSX, vocab_path: str = _DEFAULT_VOCAB):
        with open(vocab_path) as f:
            self.vocab = yaml.safe_load(f)

        cols = self.vocab["source"]["columns"]
        self.col = cols  # alias

        sheet = self.vocab["source"]["sheet"]
        print(f"[mastersheet_filter] Loading {xlsx_path} (sheet={sheet})...")
        raw = pd.read_excel(xlsx_path, sheet_name=sheet)

        # The source workbook has ~36% duplicate rows by person_linkedin_url
        # (same person added multiple times across campaigns). Dedupe at load
        # time, keeping the first occurrence, so filter results reflect unique people.
        linkedin_col = "person_linkedin_url"
        before = len(raw)
        self.df = raw.drop_duplicates(subset=[linkedin_col], keep="first").reset_index(drop=True)
        print(f"[mastersheet_filter] Loaded {len(self.df):,} unique rows "
              f"(deduped {before - len(self.df):,} of {before:,}) × {len(self.df.columns)} cols")

        # Normalize the size column to numeric (the sheet mixes ints and '\xa0').
        size_col = self.col["company_size_from"]
        self.df["_size_from_num"] = pd.to_numeric(self.df[size_col], errors="coerce")

        # Pre-lowercase position text for cheap repeated regex matching.
        self.df["_pos_lc"] = self.df[self.col["current_position"]].astype(str).str.lower()

    # ──────────────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────────────

    def metadata(self) -> dict:
        """Return dropdown options for the frontend."""
        country_col = self.col["country"]
        countries = (
            self.df[country_col]
            .dropna()
            .astype(str)
            .map(str.strip)
            .replace({"0": None, "\xa0": None, "": None})
            .dropna()
            .value_counts()
            .index.tolist()
        )
        return {
            "seniorities": list(self.vocab["seniority"].keys()),
            "functions": list(self.vocab["functions"].keys()),
            "industries": list(self.vocab["industries"].keys()),
            "countries": countries,
            "default_countries": self.vocab["default_countries"],
            "default_min_headcount": self.vocab["default_min_headcount"],
            "total_rows": len(self.df),
        }

    def icp_preset(self) -> dict:
        """Return the default Ascendo ICP filter criteria as a plain dict."""
        return {
            "seniorities": ["vp", "president", "chief", "head_of", "director"],
            "functions": list(self.vocab["functions"].keys()),
            "industries": list(self.vocab["industries"].keys()),
            "countries": list(self.vocab["default_countries"]),
            "min_headcount": self.vocab["default_min_headcount"],
            "company_icp_only": False,
            "contact_icp_only": False,
        }

    def filter(self, criteria: FilterCriteria) -> pd.DataFrame:
        """Apply criteria as AND-combined boolean masks; return matching rows."""
        mask = pd.Series(True, index=self.df.index)

        if criteria.seniorities:
            mask &= self._mask_seniority(criteria.seniorities, criteria.min_headcount)
        if criteria.functions:
            mask &= self._mask_functions(criteria.functions)
        if criteria.industries:
            mask &= self._mask_industries(criteria.industries)
        if criteria.countries:
            mask &= self.df[self.col["country"]].isin(criteria.countries)
        if criteria.min_headcount is not None:
            # Applied as a hard floor on top of any seniority-specific floor
            # (e.g. director already requires 5000).
            mask &= self.df["_size_from_num"].fillna(-1) >= criteria.min_headcount
        if criteria.company_icp_only:
            mask &= self.df[self.col["company_icp"]].astype(str).str.strip().str.upper() == "ICP"
        if criteria.contact_icp_only:
            mask &= self.df[self.col["contact_icp"]].astype(str).str.strip().str.upper() == "ICP"

        output_cols = [c for c in self.vocab["output_columns"] if c in self.df.columns]
        return self.df.loc[mask, output_cols].reset_index(drop=True)

    # ──────────────────────────────────────────────────────────────────────
    # Mask builders
    # ──────────────────────────────────────────────────────────────────────

    def _mask_seniority(self, seniorities: list[str], global_min_headcount: Optional[int]) -> pd.Series:
        title_cat = self.df[self.col["title_category"]].astype(str)
        pos_lc = self.df["_pos_lc"]
        size_num = self.df["_size_from_num"].fillna(-1)

        per_seniority = []
        for key in seniorities:
            cfg = self.vocab["seniority"].get(key)
            if not cfg:
                continue

            sub = pd.Series(False, index=self.df.index)
            if "title_category" in cfg:
                sub |= title_cat == cfg["title_category"]
            if "regex" in cfg:
                sub |= pos_lc.str.contains(cfg["regex"], regex=True, case=False, na=False)
            if "exclude_regex" in cfg:
                sub &= ~pos_lc.str.contains(cfg["exclude_regex"], regex=True, case=False, na=False)

            # Director-only headcount gate.
            min_for_this = cfg.get("director_min_headcount")
            if min_for_this is not None:
                sub &= size_num >= min_for_this

            per_seniority.append(sub)

        if not per_seniority:
            return pd.Series(False, index=self.df.index)

        out = per_seniority[0]
        for s in per_seniority[1:]:
            out = out | s
        return out

    def _mask_functions(self, functions: list[str]) -> pd.Series:
        pos_lc = self.df["_pos_lc"]
        keywords: list[str] = []
        for key in functions:
            keywords.extend(self.vocab["functions"].get(key, []))
        if not keywords:
            return pd.Series(False, index=self.df.index)

        # Build one big regex with word boundaries — case-insensitive.
        pattern = r"\b(?:" + "|".join(re.escape(k) for k in keywords) + r")\b"
        return pos_lc.str.contains(pattern, regex=True, case=False, na=False)

    def _mask_industries(self, industries: list[str]) -> pd.Series:
        vert = self.df[self.col["industry_vertical"]].astype(str)
        pind = self.df[self.col["person_industry"]].astype(str)

        out = pd.Series(False, index=self.df.index)
        for key in industries:
            cfg = self.vocab["industries"].get(key)
            if not cfg:
                continue

            sub = pd.Series(False, index=self.df.index)
            if "industry_vertical" in cfg:
                sub |= vert.isin(cfg["industry_vertical"])
            if "person_industry" in cfg:
                sub |= pind.isin(cfg["person_industry"])
            if "keywords" in cfg:
                pattern = r"\b(?:" + "|".join(re.escape(k) for k in cfg["keywords"]) + r")\b"
                for col_name in cfg.get("keyword_columns", []):
                    if col_name in self.df.columns:
                        sub |= self.df[col_name].astype(str).str.contains(
                            pattern, regex=True, case=False, na=False
                        )

            out |= sub
        return out
