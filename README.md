# Ascendo ICP pipeline

FastAPI service that powers the Ascendo ICP Bot's data enrichment pipeline.

## What It Does

Exposes REST endpoints for multi-step attendee data enrichment:
1. **Company ICP validation** — LLM-powered industry/business model analysis
2. **Contact finding** — Discovers decision-makers at ICP companies  
3. **Contact ICP validation** — Regex + LLM fallback for persona matching
4. **LinkedIn URL discovery** — DuckDuckGo search + Sales Navigator conversion
5. **Email generation** — Personalized outreach content
6. **Web scraping** — Automated conference directory extraction (Playwright)

## API Endpoints

| Endpoint | Method | Input | Output | Description |
|----------|--------|-------|--------|-------------|
| `/health` | GET | — | `{"status": "ok"}` | Health check |
| `/stats` | GET | — | Usage stats JSON | Gemini API calls, tokens, costs (persisted) |
| `/limits` | GET | — | Cost limit status | Current cost vs. configured limit |
| `/key-status` | GET | — | `{"configured": true/false}` | Whether a Gemini API key is set (does not return key) |
| `/setkey` | POST | `{"api_key": "..."}` | `{"status": "ok"}` | Set shared Gemini API key at runtime (persisted to `gemini_key.json`) |
| `/scrape` | POST | — | Excel file | Scrapes target conference site (requires `SCRAPE_URL` env var) |
| `/validate-company` | POST | Excel file | Excel file | Company ICP validation |
| `/find-contacts` | POST | Excel file | Excel file | Find decision-makers at ICP companies |
| `/validate-contact` | POST | Excel file + `?prompt_version=v2` | Excel file | Contact ICP + decision-maker validation |
| `/validate` | POST | Excel file | Excel file | Full validation (company → contacts → contact ICP) |
| `/find-linkedin` | POST | Excel file | Excel file | LinkedIn + Sales Navigator URLs |
| `/enrich` | POST | Excel file | Excel file | LinkedIn URLs only |
| `/emailgen` | POST | Excel file | Excel file | Outreach emails + LinkedIn messages |
| `/full-run` | POST | — | Excel file | Complete pipeline (scrape → validate → enrich → emails) |

## Expected Excel Columns

### Input (Minimum Required)
- `Company` — For company ICP validation
- `First Name`, `Last Name`, `Title` — For contact ICP validation

### Output (Added by Pipeline)
- `Is_Company_ICP` — Yes/No company fit
- `ICP_Verdict` — Detailed reasoning for company verdict
- `Is_Competitor` — Yes/No competitor flag
- `ICP_Notes` — Additional company analysis
- `Is_Contact_ICP` — Yes/No contact fit  
- `Is_Decision_Maker` — Yes/No decision authority
- `About` — LLM reasoning for Contact ICP decision
- `LinkedIn_URL` — Standard LinkedIn profile URL
- `SN_URL` — Sales Navigator profile URL
- `Email_Subject` — Personalized email subject
- `Email_Body` — Personalized email content
- `LN_Message` — LinkedIn connection message

## Local Development

### Prerequisites
- Python 3.11+
- Gemini API key

### Setup
```bash
cd ascendo-pipeline
pip install -r requirements.txt
playwright install chromium  # For web scraping
```

### Environment Variables (.env)
```bash
# Required
GEMINI_API_KEY=your-gemini-api-key

# Optional (for authenticated scraping)
SCRAPER_USERNAME=your@email.com
SCRAPER_PASSWORD=yourpassword

# Optional (for API authentication)
PIPELINE_API_KEY=shared-secret-with-bot
```

### Run Locally
```bash
python api.py
# Runs on http://localhost:8080
```

### Test Endpoints
```bash
# Health check
curl http://localhost:8080/health

# Company ICP validation
curl -X POST http://localhost:8080/validate-company \
  -F "file=@attendees.xlsx" \
  --output result.xlsx

# Full pipeline
curl -X POST http://localhost:8080/full-run \
  --output enriched.xlsx
```

## Azure Deployment

### App Service 
```bash
az webapp up --name ascendo-pipeline --resource-group your-rg \
  --runtime "PYTHON:3.11" --sku B2

# Set environment variables
az webapp config appsettings set --name ascendo-pipeline \
  --settings GEMINI_API_KEY=xxx PIPELINE_API_KEY=xxx
```

## Architecture

### Agent-Based Enrichment
Each step is a specialized "agent" with:
- **Prompt template** (YAML config)  
- **LLM client** (Gemini 2.5 Flash)
- **Tool access** (web search, structured output)
- **Retry logic** (validation + refinement loops)

### Agents
| Module | Agent | LLM | Tools |
|--------|-------|-----|-------|
| `company_icp.py` | CompanyICPValidator | Gemini 2.5 Flash | Google Search grounding |
| `contact_finder.py` | ContactFinder | Gemini 2.5 Flash | Google Search grounding |
| `contact_icp.py` | ContactICPValidator | Gemini 2.5 Flash | Regex pre-filtering |
| `linkedin_url.py` | LinkedInFinder | — | DuckDuckGo search API |
| `email_gen.py` | OutreachGenerator | Gemini 2.5 Flash | — |
| `scraper.py` | AttendeeScraper | Gemini 2.5 Flash | Playwright (headless browser) |

### Orchestration
`main.py` chains agents:
```
scrape() → validate(company → contacts → contact_icp) → enrich(linkedin) → emailgen()
```

Each agent:
1. Reads input Excel
2. Processes row-by-row (or batch where possible)
3. Calls LLM with structured prompts
4. Validates output format
5. Writes results to new Excel column(s)
6. Returns output file path

### API Layer
`api.py` wraps orchestrator:
- Handles file uploads (multipart form data)
- Saves to temp files
- Calls orchestrator methods
- Returns result Excel as file download
- Cleans up temp files

## Tech Stack

- **Framework:** FastAPI (async REST API)
- **Server:** Uvicorn (ASGI)
- **LLM:** Gemini 2.5 Flash (all agents)
- **Web scraping:** Playwright (headless Chromium)
- **Search:** DuckDuckGo API (LinkedIn finding)
- **Excel:** pandas + openpyxl

## Configuration Files

Each agent has a `.yaml` config:
```yaml
# company_icp.yaml
system_prompt: "You are an expert sales development analyst..."
user_prompt_template: |
  Company: {company}
  Industry: {industry}
  ...
  Determine if this matches Ascendo's ICP.

output_schema:
  is_company_icp:
    type: enum
    values: ["Yes", "No"]
  ascendo_industry:
    type: string
```

Prompts are version-controlled and can be tuned without code changes.

## Known Limitations

1. **Synchronous processing** — Rows processed serially (not parallelized)
   - Current: ~5-10 seconds per row for full enrichment
   - Future: Batch LLM calls or async processing

2. **Single-instance API calls** — No rate limiting or backpressure
   - Relies on Gemini's built-in rate limits
   - Future: Token bucket or semaphore-based throttling

3. **Stateless** — No job persistence across restarts
   - Each request is independent
   - Future: Azure Queue Storage for async job processing

4. **LinkedIn scraping limited** — DuckDuckGo search only (no direct API)
   - Accuracy depends on search result quality
   - No profile data beyond URL (just the link itself)
   - Future: Integrate Proxycurl or similar LinkedIn API

5. **Scraper site-specific** — `scraper.py` is tuned for Jujama-style conference sites
   - General-purpose scraper works on most sites but may need tweaking
   - Hardcoded assumptions about page structure

## Performance

### Typical Processing Times (100 rows)
| Step | Time | Gemini Calls |
|------|------|--------------|
| Company ICP | ~2 min | 100 |
| Contact Finder | ~3 min | 25 (ICP companies only) |
| Contact ICP | ~1 min | 50 (fallback only) |
| LinkedIn Finding | ~5 min | 0 (DuckDuckGo) |
| Email Generation | ~3 min | 50 (ICP contacts only) |
| **Full Pipeline** | ~14 min | ~225 total |


## API Usage Tracking & Cost Monitoring

The pipeline includes comprehensive cost tracking that **persists across restarts**.

### Features
- **Token usage tracking**: Input, output, and grounding tokens per API call
- **Per-model cost calculation**: pricing for Gemini Flash ($0.10/$0.30 per 1M tokens) and Pro ($1.25/$5.00)
- **Per-module breakdown**: Track which agents are using the most resources
- **Automatic limit enforcement**: Block API calls when cost limit is reached
- **Persistent storage**: Data saved to `api_usage.json` after each call

### Endpoints

#### `GET /stats`
Returns comprehensive usage statistics:
```json
{
  "counts": {
    "total": 225,
    "company_icp": 100,
    "contact_finder": 25,
    "contact_icp": 50
  },
  "token_usage": {
    "company_icp": {
      "input_tokens": 1250000,
      "output_tokens": 350000,
      "grounding_tokens": 50000
    }
  },
  "model_usage": {
    "gemini-2.0-flash": {
      "calls": 250,
      "input_tokens": 3000000,
      "output_tokens": 850000,
      "cost": 0.555
    }
  },
  "total_cost": 0.658
}
```

#### `GET /limits`
Returns cost limit status:
```json
{
  "current": 0.658,
  "limit": 20.00,
  "percentage": 3.29,
  "exceeded": false
}
```

### Cost Limit Configuration

Set `API_COST_LIMIT` in `.env` to enforce spending limits:
```bash
# .env
API_COST_LIMIT=20.00  # Block API calls after $20 total cost
```

When the limit is reached:
- All API calls are blocked with error message
- Bot users see: "API calls limit reached ($X.XX / $Y.YY). Contact your administrator..."
- Restart the service or increase the limit to resume

### Resetting Usage Data

Manually delete the persistence file to start fresh (e.g., new billing cycle):
```bash
rm api_usage.json
```

Or call `reset()` programmatically:
```python
from api_tracker import reset
reset()  # Clears all counters and deletes api_usage.json
```

### Persistence Details

- **File:** `api_usage.json` (written after each API call)
- **Location:** Same directory as `api_tracker.py`
- **Format:** JSON with atomic writes (using temp file + rename)
- **Survives:** Service restarts, container redeployments
- **Excluded:** `.gitignore` prevents accidental commits

## Security Considerations

### Add API Authentication
Currently no auth! Add shared secret:

```python
# api.py
from fastapi import Header, HTTPException, Depends

async def verify_api_key(x_api_key: str = Header(...)):
    if x_api_key != os.environ["PIPELINE_API_KEY"]:
        raise HTTPException(401, "Invalid API key")

@app.post("/validate-company", dependencies=[Depends(verify_api_key)])
def validate_company(file: UploadFile = File(...)):
    ...
```

Bot calls with header:
```python
headers = {"X-API-Key": os.environ["PIPELINE_API_KEY"]}
requests.post(url, headers=headers, files=...)
```

## Contributing

### Adding a New Enrichment Step

1. **Create agent module** (`my_agent.py`)
   ```python
   class MyAgent:
       def __init__(self):
           self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
       
       def run(self, input_file: str, output_file: str) -> str:
           df = pd.read_excel(input_file)
           # Process rows
           df["My_New_Column"] = results
           df.to_excel(output_file, index=False)
           return output_file
   ```

2. **Add to main.py orchestrator**
   ```python
   def step_X_my_agent(self, input_file):
       print(f"\n>>> [STEP X] My Agent on {input_file}")
       agent = MyAgent()
       return agent.run(input_file, f"my_agent_{input_file}")
   ```

3. **Add API endpoint** (`api.py`)
   ```python
   @app.post("/my-agent")
   def my_agent(file: UploadFile = File(...)):
       input_path = _save_upload(file)
       try:
           result = orchestrator.step_X_my_agent(input_path)
           return _xlsx_response(result, "my_agent")
       finally:
           os.unlink(input_path)
   ```

4. **Update bot** (`ascendo-bot/bot_app.py`)
   - Add command handler
   - Update help text

