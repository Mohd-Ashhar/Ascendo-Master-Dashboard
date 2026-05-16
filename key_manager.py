"""
key_manager.py — Runtime Gemini API Key Management

Provides get_api_key() and set_api_key() for runtime key management.
Key is persisted to gemini_key.json so it survives service restarts.
Falls back to GEMINI_API_KEY env var if no runtime key is set.

Persistence pattern follows api_tracker.py (atomic write with temp file + rename).
Thread-safe via threading.Lock.
"""

import os
import json
import threading

_lock = threading.Lock()
_KEY_FILE = os.path.join(os.path.dirname(__file__), "gemini_key.json")


def get_api_key() -> str | None:
    """
    Returns the Gemini API key.
    Priority: runtime key from gemini_key.json → GEMINI_API_KEY env var.
    Returns None if neither is configured.
    """
    with _lock:
        if os.path.exists(_KEY_FILE):
            try:
                with open(_KEY_FILE) as f:
                    data = json.load(f)
                    if data.get("api_key"):
                        return data["api_key"]
            except (json.JSONDecodeError, IOError):
                pass
        return os.environ.get("GEMINI_API_KEY")


def set_api_key(key: str) -> None:
    """
    Saves the Gemini API key to gemini_key.json (atomic write).
    New key applies to all subsequent pipeline operations immediately.
    """
    with _lock:
        temp = _KEY_FILE + ".tmp"
        with open(temp, "w") as f:
            json.dump({"api_key": key}, f)
        os.replace(temp, _KEY_FILE)


def is_configured() -> bool:
    """Returns True if a Gemini API key is available (runtime file or env var)."""
    return get_api_key() is not None
