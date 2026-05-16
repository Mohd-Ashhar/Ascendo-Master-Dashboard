"""
mastersheet_api.py — Slim FastAPI entry point for the Mastersheet filter tool.

This is what runs on Fly.io. It mounts ONLY the /mastersheet/* router, so the
container doesn't need google-genai, playwright, or any of the LLM-pipeline
dependencies. Image stays small (~150 MB vs ~600 MB for the full api.py).

The full api.py (with /scrape, /validate-*, /enrich, /emailgen, etc.) is the
right entry point if you want to host the LLM pipeline alongside; this file
is purpose-built for the always-on, low-RAM Mastersheet deploy.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import mastersheet_routes


@asynccontextmanager
async def lifespan(app: FastAPI):
    mastersheet_routes.load_mastersheet()
    yield


app = FastAPI(title="Ascendo Mastersheet Filter API", lifespan=lifespan)

_frontend_urls = [u.strip() for u in os.environ.get("FRONTEND_URL", "*").split(",") if u.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_frontend_urls,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(mastersheet_routes.router)


@app.get("/health")
def health():
    """Liveness probe used by Fly's health checks."""
    return {"status": "ok", "mastersheet_loaded": mastersheet_routes._mastersheet is not None}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run("mastersheet_api:app", host="0.0.0.0", port=port)
