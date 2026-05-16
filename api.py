"""
api.py — Ascendo Pipeline API
FastAPI wrapper that exposes each pipeline step as an HTTP endpoint.
The bot calls these endpoints; all AI work happens here.

Endpoints:
  POST /scrape                → runs scraper, returns output .xlsx
  POST /validate-company      → multipart .xlsx upload, returns .xlsx
  POST /find-contacts         → multipart .xlsx upload, returns .xlsx
  POST /validate-contact      → multipart .xlsx upload, returns .xlsx
  POST /enrich                → multipart .xlsx upload, returns .xlsx
  POST /find-linkedin         → multipart .xlsx upload, returns .xlsx
  POST /emailgen              → multipart .xlsx upload, returns .xlsx
  POST /full-run              → runs full pipeline, returns final .xlsx
  GET  /health                → liveness check

Mastersheet filter (rule-based, no LLM — see mastersheet_filter.py):
  GET  /mastersheet/metadata  → dropdown options for the UI
  GET  /mastersheet/icp-preset→ default Ascendo ICP filter values
  POST /mastersheet/filter    → JSON criteria → {total, rows}
  POST /mastersheet/export    → JSON criteria + ?format=csv|xlsx|pdf → file
"""
import os
import uuid
import tempfile
from contextlib import asynccontextmanager

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()

from main import AscendoOrchestrator
from api_tracker import get_counts, get_usage, get_limit_status, check_limit
from key_manager import set_api_key, is_configured
import mastersheet_routes


@asynccontextmanager
async def lifespan(app: FastAPI):
    mastersheet_routes.load_mastersheet()
    yield


app = FastAPI(title="Ascendo Pipeline API", lifespan=lifespan)

# Vercel frontend → backend (different origins). Set FRONTEND_URL in deploy
# env to the Vercel domain; multiple origins comma-separated.
_frontend_urls = [u.strip() for u in os.environ.get("FRONTEND_URL", "*").split(",") if u.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_frontend_urls,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(mastersheet_routes.router)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _save_upload(file: UploadFile) -> str:
    """Save an uploaded file to a temp path and return the path."""
    suffix = os.path.splitext(file.filename or "upload.xlsx")[1] or ".xlsx"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.write(file.file.read())
    tmp.flush()
    tmp.close()
    return tmp.name


def _xlsx_response(path: str, prefix: str) -> FileResponse:
    """Return the result file as an attachment download."""
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=500, detail=f"Pipeline did not produce output file: {path}")
    filename = f"{prefix}_{uuid.uuid4().hex[:6]}.xlsx"
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/stats")
def stats():
    """Returns comprehensive Gemini API usage: calls, tokens, costs by model."""
    return get_usage()


@app.get("/limits")
def limits():
    """Returns current cost vs configured API_COST_LIMIT."""
    return get_limit_status()


@app.get("/key-status")
def key_status():
    """Returns whether a Gemini API key is configured. Does NOT return the actual key."""
    return {"configured": is_configured()}


@app.post("/setkey")
def setkey(body: dict):
    """Sets the shared Gemini API key at runtime. Persists across restarts."""
    key = body.get("api_key", "").strip()
    if not key:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="api_key must not be empty")
    set_api_key(key)
    return {"status": "ok", "message": "API key updated successfully"}


@app.post("/scrape")
def scrape():
    """Step 1 — scrape conference directory. No file input needed."""
    orchestrator = AscendoOrchestrator()
    output_name = f"raw_attendees_{uuid.uuid4().hex[:6]}.xlsx"
    result = orchestrator.step_1_scrape(output_name=output_name)
    return _xlsx_response(result, "raw_attendees")


@app.post("/validate-company")
def validate_company(file: UploadFile = File(...)):
    """Step 2a — Company ICP validation."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_2a_validate_company(input_path)
        return _xlsx_response(result, "comp_validated")
    finally:
        os.unlink(input_path)


@app.post("/find-contacts")
def find_contacts(file: UploadFile = File(...)):
    """Step 2c — Contact finder for ICP companies with no named person."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_2c_find_contacts(input_path)
        return _xlsx_response(result, "contacts_found")
    finally:
        os.unlink(input_path)


@app.post("/validate-contact")
def validate_contact(file: UploadFile = File(...), prompt_version: str = "v2"):
    """Step 2b — Contact ICP validation. prompt_version: 'v1' (strict) or 'v2' (broader)."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_2b_validate_contact(input_path, prompt_version=prompt_version)
        return _xlsx_response(result, "validated")
    finally:
        os.unlink(input_path)


@app.post("/validate")
def validate(file: UploadFile = File(...)):
    """Step 2 — Full validation: company ICP + contact finder + contact ICP."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_2_validate(input_path)
        return _xlsx_response(result, "validated")
    finally:
        os.unlink(input_path)


@app.post("/find-linkedin")
def find_linkedin(file: UploadFile = File(...)):
    """Step 3a — LinkedIn URL + Sales Navigator URL finding."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_3a_find_linkedin(input_path)
        return _xlsx_response(result, "linkedin")
    finally:
        os.unlink(input_path)


@app.post("/enrich")
def enrich(file: UploadFile = File(...)):
    """Step 3 — LinkedIn URL enrichment (About column from Contact ICP)."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_3_enrich(input_path)
        return _xlsx_response(result, "enriched")
    finally:
        os.unlink(input_path)


@app.post("/emailgen")
def emailgen(file: UploadFile = File(...)):
    """Step 6 — AI outreach email + LinkedIn message generation."""
    orchestrator = AscendoOrchestrator()
    input_path = _save_upload(file)
    try:
        result = orchestrator.step_6_email_gen(input_path)
        return _xlsx_response(result, "final_ready")
    finally:
        os.unlink(input_path)


@app.post("/full-run")
def full_run():
    """Full pipeline: scrape → validate → enrich → emailgen."""
    orchestrator = AscendoOrchestrator()
    raw  = orchestrator.step_1_scrape()
    val  = orchestrator.step_2_validate(raw)
    enr  = orchestrator.step_3_enrich(val)
    result = orchestrator.step_6_email_gen(enr)
    return _xlsx_response(result, "final_ready")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run("api:app", host="0.0.0.0", port=port)
