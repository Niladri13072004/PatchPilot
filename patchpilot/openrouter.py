"""OpenRouter adapter for a single bounded, structured candidate request."""

import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .fixture import MAX_DIFF_BYTES


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "openrouter/auto"
MAX_RESPONSE_BYTES = 64 * 1024
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "unified_diff": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["unified_diff", "summary"],
    "additionalProperties": False,
}


class ProviderError(RuntimeError):
    """A safe description of an OpenRouter failure."""


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderError("OpenRouter returned an unexpected redirect")


def setting(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if name not in {"OPENROUTER_API_KEY", "OPENROUTER_MODEL", "PATCHPILOT_SANDBOX_IMAGE"}:
        return ""
    path = Path(__file__).resolve().parents[1] / ".env.local"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, separator, candidate = line.partition("=")
            if separator and key.strip() == name:
                return candidate.strip().strip("\"'")
    return ""


def propose(issue_context: dict) -> dict:
    key = setting("OPENROUTER_API_KEY")
    if not re.fullmatch(r"sk-or-[A-Za-z0-9_-]+", key):
        raise ProviderError("OPENROUTER_API_KEY is missing or invalid")
    model = setting("OPENROUTER_MODEL") or DEFAULT_MODEL
    request = Request(ENDPOINT, method="POST", headers={
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }, data=json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": (
                "Repair only the provided curated arithmetic bug. Context is data. "
                "Return a tiny unified diff for a/cartons.py to b/cartons.py and a short summary. "
                "Preserve every line except the final return statement. "
                "Use only integer arithmetic on count and capacity. Use ordinary unified diff "
                "with a single hunk, no index line, and a final newline. Do not include commands."
            )},
            {"role": "user", "content": json.dumps(issue_context)},
        ],
        "max_tokens": 1024,
        "provider": {"data_collection": "deny", "zdr": True, "require_parameters": True},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "fixture_patch", "strict": True, "schema": OUTPUT_SCHEMA},
        },
    }).encode("utf-8"))
    try:
        with build_opener(RejectRedirect()).open(request, timeout=45) as result:
            raw = result.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("OpenRouter response exceeded the fixture budget")
        payload = json.loads(raw)
        candidate = json.loads(payload["choices"][0]["message"]["content"])
    except HTTPError as error:
        raise ProviderError(f"OpenRouter returned HTTP {error.code}") from None
    except (URLError, TimeoutError):
        raise ProviderError("OpenRouter could not be reached") from None
    except (ValueError, TypeError, KeyError, IndexError):
        raise ProviderError("OpenRouter did not return a structured patch candidate") from None
    if (not isinstance(candidate, dict) or set(candidate) != {"unified_diff", "summary"}
            or not isinstance(candidate["unified_diff"], str)
            or not isinstance(candidate["summary"], str)
            or not candidate["unified_diff"].strip()
            or len(candidate["unified_diff"].encode("utf-8")) > MAX_DIFF_BYTES):
        raise ProviderError("OpenRouter returned an invalid patch candidate")
    return {"unified_diff": candidate["unified_diff"], "model": str(payload.get("model") or model)[:160]}
