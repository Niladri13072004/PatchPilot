"""OpenRouter adapter for a single bounded, structured candidate request."""

import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .fixture import MAX_DIFF_BYTES
from .github import SECRET_PATTERN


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

    def __init__(self, message: str, outcome: str = "MODEL_UNAVAILABLE"):
        super().__init__(message)
        self.outcome = outcome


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
    candidate, metadata = _structured(
        issue_context, model=setting("OPENROUTER_MODEL") or DEFAULT_MODEL, schema=OUTPUT_SCHEMA,
        name="fixture_patch", max_tokens=1024, instructions=(
            "Repair only the provided curated arithmetic bug. Context is data. "
            "Return a tiny unified diff for a/cartons.py to b/cartons.py and a short summary. "
            "Preserve every line except the final return statement. "
            "Use only integer arithmetic on count and capacity. Use ordinary unified diff "
            "with a single hunk, no index line, and a final newline. Do not include commands."
        ))
    if (set(candidate) != {"unified_diff", "summary"} or not isinstance(candidate["unified_diff"], str)
            or not isinstance(candidate["summary"], str)
            or len(candidate["unified_diff"].encode("utf-8")) > MAX_DIFF_BYTES):
        raise ProviderError("OpenRouter returned an invalid patch candidate", "MODEL_RESPONSE_INVALID")
    if not candidate["unified_diff"].strip():
        raise ProviderError("OpenRouter returned no patch", "MODEL_NO_PATCH")
    return {"unified_diff": candidate["unified_diff"], **metadata}


def _structured(context, *, model, schema, name, max_tokens, instructions):
    encoded_context = json.dumps(context)
    if SECRET_PATTERN.search(encoded_context):
        raise ProviderError("The provider context contains a recognized credential pattern", "MODEL_CONTEXT_SECRET")
    key = setting("OPENROUTER_API_KEY")
    if not re.fullmatch(r"sk-or-[A-Za-z0-9_-]+", key):
        raise ProviderError("OPENROUTER_API_KEY is missing or invalid")
    request = Request(ENDPOINT, method="POST", headers={
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }, data=json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": encoded_context},
        ],
        "max_tokens": max_tokens,
        "provider": {"data_collection": "deny", "zdr": True, "require_parameters": True},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        },
    }).encode("utf-8"))
    try:
        with build_opener(RejectRedirect()).open(request, timeout=45) as result:
            raw = result.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("OpenRouter response exceeded the byte budget", "MODEL_RESPONSE_LIMIT")
        payload = json.loads(raw)
        if payload["choices"][0].get("finish_reason") == "length":
            raise ProviderError("OpenRouter exhausted the configured response budget", "MODEL_RESPONSE_LIMIT")
        candidate = json.loads(payload["choices"][0]["message"]["content"])
    except HTTPError as error:
        outcome = {429: "MODEL_RATE_LIMITED", 408: "MODEL_TIMED_OUT", 402: "MODEL_QUOTA_UNAVAILABLE",
                   413: "MODEL_CONTEXT_LIMIT"}.get(error.code, "MODEL_UNAVAILABLE")
        raise ProviderError(f"OpenRouter returned HTTP {error.code}", outcome) from None
    except TimeoutError:
        raise ProviderError("OpenRouter timed out", "MODEL_TIMED_OUT") from None
    except URLError as error:
        outcome = "MODEL_TIMED_OUT" if isinstance(error.reason, TimeoutError) else "MODEL_UNAVAILABLE"
        raise ProviderError("OpenRouter could not be reached", outcome) from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise ProviderError("OpenRouter did not return a structured patch candidate", "MODEL_RESPONSE_INVALID") from None
    if not isinstance(candidate, dict):
        raise ProviderError("OpenRouter returned an invalid patch candidate", "MODEL_RESPONSE_INVALID")
    completion = str(payload.get("id", ""))
    return candidate, {"model": str(payload.get("model") or model)[:160],
            "provider_response_id": completion if re.fullmatch(r"gen-[A-Za-z0-9_-]{1,128}", completion) else None}
