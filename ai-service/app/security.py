"""Service-to-service authentication.

When SERVICE_API_KEY is set, the AI service only accepts requests that carry the same key in `X-Api-Key`.
The .NET gateway holds the key, so browsers can no longer call the AI service directly, and the
`X-User` header is only trusted because it comes from the authenticated gateway.
"""
from __future__ import annotations

import hmac


def api_key_ok(expected: str, provided: str | None) -> bool:
    if not expected:  # dev mode: no key configured
        return True
    return provided is not None and hmac.compare_digest(expected.encode(), provided.encode())
