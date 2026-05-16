"""
api_tracker.py — Process-level Gemini API call counter with cost tracking.

Usage in each pipeline module:
    from api_tracker import record
    ...
    response = self.client.models.generate_content(...)
    record("module_name", model=MODEL, usage_metadata=response.usage_metadata)

Expose via GET /stats in api.py.

Pricing source: https://ai.google.dev/pricing (as of March 2026)

Persistence: Usage data is saved to api_usage.json after each API call to survive restarts.
"""
import os
import json
import threading
from collections import defaultdict
from typing import Optional, Dict, Any

_lock = threading.Lock()
_counts: dict = defaultdict(int)
_token_usage: dict = defaultdict(lambda: {"input_tokens": 0, "output_tokens": 0, "grounding_tokens": 0})
_model_usage: dict = defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "grounding_tokens": 0, "cost": 0.0})
_total_cost: float = 0.0

# Persistence file
_PERSISTENCE_FILE = os.path.join(os.path.dirname(__file__), "api_usage.json")

# Gemini pricing per 1M tokens (USD)
MODEL_PRICING = {
    "gemini-2.0-flash": {"input": 0.10, "output": 0.30},
    "gemini-2.5-flash": {"input": 0.10, "output": 0.30},
    "gemini-2.0-flash-exp": {"input": 0.10, "output": 0.30},
    "gemini-2.5-pro": {"input": 1.25, "output": 5.00},
    "gemini-1.5-flash": {"input": 0.075, "output": 0.30},
    "gemini-1.5-pro": {"input": 1.25, "output": 5.00},
}


def _load_state() -> None:
    """Load usage data from JSON file on startup."""
    global _total_cost
    
    if not os.path.exists(_PERSISTENCE_FILE):
        return  # First run, no data to load
    
    try:
        with open(_PERSISTENCE_FILE, "r") as f:
            data = json.load(f)
        
        with _lock:
            # Restore counts
            _counts.clear()
            _counts.update(data.get("counts", {}))
            
            # Restore token usage
            _token_usage.clear()
            for module, tokens in data.get("token_usage", {}).items():
                _token_usage[module] = tokens
            
            # Restore model usage
            _model_usage.clear()
            for model, usage in data.get("model_usage", {}).items():
                _model_usage[model] = usage
            
            # Restore total cost
            _total_cost = data.get("total_cost", 0.0)
    
    except (json.JSONDecodeError, IOError) as e:
        # Corrupted file or I/O error - start fresh
        print(f"[api_tracker] Warning: Could not load {_PERSISTENCE_FILE}: {e}")


def _save_state() -> None:
    """Save usage data to JSON file for persistence across restarts."""
    try:
        with _lock:
            data = {
                "counts": dict(_counts),
                "token_usage": {k: dict(v) for k, v in _token_usage.items()},
                "model_usage": {k: dict(v) for k, v in _model_usage.items()},
                "total_cost": _total_cost,
            }
        
        # Write atomically using temporary file + rename
        temp_file = _PERSISTENCE_FILE + ".tmp"
        with open(temp_file, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(temp_file, _PERSISTENCE_FILE)
    
    except IOError as e:
        # Non-critical error - log but don't crash
        print(f"[api_tracker] Warning: Could not save {_PERSISTENCE_FILE}: {e}")


# Load persisted state on module import
_load_state()


def record(module: str, model: Optional[str] = None, usage_metadata: Optional[Dict[str, Any]] = None) -> None:
    """
    Record API call with optional token usage and cost tracking.
    
    Args:
        module: Name of the calling module (e.g., "bio_gen")
        model: Model name (e.g., "gemini-2.0-flash")
        usage_metadata: Response usage metadata containing token counts
    """
    global _total_cost
    
    with _lock:
        _counts["total"] += 1
        _counts[module] += 1
        
        # Track token usage and costs if metadata provided
        if usage_metadata and model:
            input_tokens = usage_metadata.get("prompt_token_count", 0)
            output_tokens = usage_metadata.get("candidates_token_count", 0)
            grounding_tokens = usage_metadata.get("grounding_token_count", 0)
            
            # Update per-module token usage
            _token_usage[module]["input_tokens"] += input_tokens
            _token_usage[module]["output_tokens"] += output_tokens
            _token_usage[module]["grounding_tokens"] += grounding_tokens
            
            # Update per-model usage
            _model_usage[model]["calls"] += 1
            _model_usage[model]["input_tokens"] += input_tokens
            _model_usage[model]["output_tokens"] += output_tokens
            _model_usage[model]["grounding_tokens"] += grounding_tokens
            
            # Calculate and accumulate cost
            if model in MODEL_PRICING:
                pricing = MODEL_PRICING[model]
                cost = (
                    (input_tokens / 1_000_000) * pricing["input"] +
                    (output_tokens / 1_000_000) * pricing["output"]
                )
                _model_usage[model]["cost"] += cost
                _total_cost += cost
    
    # Persist state to file after each update
    _save_state()


def get_counts() -> dict:
    """Return a snapshot of all call counters."""
    with _lock:
        return dict(_counts)


def get_usage() -> dict:
    """
    Get comprehensive usage statistics including tokens, costs, and models.
    
    Returns:
        dict: Complete usage report with counts, token usage, per-model stats, and total cost
    """
    with _lock:
        return {
            "counts": dict(_counts),
            "token_usage": {k: dict(v) for k, v in _token_usage.items()},
            "model_usage": {k: dict(v) for k, v in _model_usage.items()},
            "total_cost": round(_total_cost, 6),
        }


def check_limit() -> bool:
    """
    Check if the configured cost limit has been exceeded.
    
    Returns:
        bool: True if limit exceeded, False otherwise
    """
    limit = os.getenv("API_COST_LIMIT")
    if not limit:
        return False
    
    try:
        limit_value = float(limit)
        with _lock:
            return _total_cost >= limit_value
    except (ValueError, TypeError):
        return False


def get_limit_status() -> dict:
    """
    Get current cost status relative to configured limit.
    
    Returns:
        dict: Current cost, limit, percentage used, and exceeded flag
    """
    limit = os.getenv("API_COST_LIMIT")
    
    with _lock:
        current = _total_cost
    
    if not limit:
        return {
            "current": round(current, 6),
            "limit": None,
            "percentage": None,
            "exceeded": False
        }
    
    try:
        limit_value = float(limit)
        percentage = (current / limit_value * 100) if limit_value > 0 else 0
        return {
            "current": round(current, 6),
            "limit": limit_value,
            "percentage": round(percentage, 2),
            "exceeded": current >= limit_value
        }
    except (ValueError, TypeError):
        return {
            "current": round(current, 6),
            "limit": None,
            "percentage": None,
            "exceeded": False
        }


def reset() -> None:
    """Reset all counters and delete persistence file (e.g., for testing or billing cycle reset)."""
    global _total_cost
    with _lock:
        _counts.clear()
        _token_usage.clear()
        _model_usage.clear()
        _total_cost = 0.0
    
    # Remove persistence file
    try:
        if os.path.exists(_PERSISTENCE_FILE):
            os.remove(_PERSISTENCE_FILE)
    except IOError as e:
        print(f"[api_tracker] Warning: Could not delete {_PERSISTENCE_FILE}: {e}")
