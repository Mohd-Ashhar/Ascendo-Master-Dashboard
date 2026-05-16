# Dockerfile — Fly.io image for the Mastersheet filter tool.
#
# Builds a slim image (~150 MB) running mastersheet_api.py. The LLM-pipeline
# code (api.py, main.py, scraper.py, etc.) is intentionally NOT installed here
# — that service has its own deploy target.

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

# Install runtime deps first so they cache between code changes.
COPY requirements-mastersheet.txt /app/requirements-mastersheet.txt
RUN pip install --no-cache-dir -r requirements-mastersheet.txt

# Only the files this service actually needs at runtime. Keep this list tight
# so the build context stays small and unrelated edits don't bust the cache.
COPY mastersheet_api.py        /app/mastersheet_api.py
COPY mastersheet_routes.py     /app/mastersheet_routes.py
COPY mastersheet_filter.py     /app/mastersheet_filter.py
COPY mastersheet_filter.yaml   /app/mastersheet_filter.yaml
COPY mastersheet_export.py     /app/mastersheet_export.py
COPY "Industry based Mastersheet DASHBOARD FINAL.xlsx" /app/mastersheet.xlsx

# Tell the loader where the workbook is. Override via `fly secrets set` if you
# later move the file (e.g. mount from a volume / object storage).
ENV MASTERSHEET_PATH=/app/mastersheet.xlsx

EXPOSE 8080

CMD ["sh", "-c", "uvicorn mastersheet_api:app --host 0.0.0.0 --port ${PORT}"]
