"""
mastersheet_routes.py — Shared FastAPI router for the rule-based Mastersheet
filter tool. Mounted by both:

  - api.py            (full pipeline service, includes LLM endpoints)
  - mastersheet_api.py (slim Fly.io entry point, no LLM deps)

The Mastersheet workbook is loaded once via `load_mastersheet()` from the host
app's lifespan handler; the route handlers read the module-level singleton.
"""

from __future__ import annotations

import os
import re
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from mastersheet_filter import FilterCriteria, MastersheetFilter
import mastersheet_export


router = APIRouter()

_mastersheet: Optional[MastersheetFilter] = None
_ASCENDO_EMAIL_RE = re.compile(r"^[^@\s]+@ascendo\.ai$", re.IGNORECASE)


def load_mastersheet(xlsx_path: Optional[str] = None) -> Optional[MastersheetFilter]:
    """Called from the host app's lifespan event. Idempotent."""
    global _mastersheet
    path = xlsx_path or os.environ.get(
        "MASTERSHEET_PATH",
        os.path.join(os.path.dirname(__file__), "Industry based Mastersheet DASHBOARD FINAL.xlsx"),
    )
    if not os.path.exists(path):
        print(f"[mastersheet_routes] WARNING: workbook not found at {path} — /mastersheet/* will 503.")
        _mastersheet = None
        return None
    _mastersheet = MastersheetFilter(xlsx_path=path)
    return _mastersheet


def verify_ascendo_email(x_user_email: str = Header(...)) -> str:
    if not x_user_email or not _ASCENDO_EMAIL_RE.match(x_user_email.strip()):
        raise HTTPException(status_code=401, detail="Access restricted to @ascendo.ai email addresses.")
    return x_user_email.strip().lower()


def _require_mastersheet() -> MastersheetFilter:
    if _mastersheet is None:
        raise HTTPException(
            status_code=503,
            detail="Mastersheet not loaded on the server. Set MASTERSHEET_PATH and restart.",
        )
    return _mastersheet


class FilterCriteriaModel(BaseModel):
    seniorities: list[str] = Field(default_factory=list)
    functions: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    min_headcount: Optional[int] = None
    company_icp_only: bool = False
    contact_icp_only: bool = False


@router.get("/mastersheet/metadata")
def mastersheet_metadata(_: str = Depends(verify_ascendo_email)):
    return _require_mastersheet().metadata()


@router.get("/mastersheet/icp-preset")
def mastersheet_icp_preset(_: str = Depends(verify_ascendo_email)):
    return _require_mastersheet().icp_preset()


@router.post("/mastersheet/filter")
def mastersheet_filter(
    body: FilterCriteriaModel,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: str = Depends(verify_ascendo_email),
):
    ms = _require_mastersheet()
    df = ms.filter(FilterCriteria.from_dict(body.model_dump()))
    total = len(df)
    page = df.iloc[offset : offset + limit]
    rows = page.where(page.notna(), None).to_dict(orient="records")
    return {"total": total, "limit": limit, "offset": offset, "rows": rows}


@router.post("/mastersheet/export")
def mastersheet_export_endpoint(
    body: FilterCriteriaModel,
    format: str = Query("csv", pattern="^(csv|xlsx|pdf)$"),
    _: str = Depends(verify_ascendo_email),
):
    ms = _require_mastersheet()
    df = ms.filter(FilterCriteria.from_dict(body.model_dump()))

    if format == "csv":
        payload = mastersheet_export.to_csv(df)
    elif format == "xlsx":
        payload = mastersheet_export.to_xlsx(df)
    else:
        payload = mastersheet_export.to_pdf(df)

    filename = f"mastersheet_filtered_{uuid.uuid4().hex[:6]}.{format}"
    return Response(
        content=payload,
        media_type=mastersheet_export.EXPORT_MEDIA_TYPES[format],
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
