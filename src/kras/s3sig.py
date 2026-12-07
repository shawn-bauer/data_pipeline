"""AWS Signature Version 4 for S3 requests (stdlib only), shared by the startup probes and
the pipeline runner's object store client."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping


def sigv4_authorization(
    *,
    method: str,
    path: str,
    headers: Mapping[str, str],
    payload_sha256: str,
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    amz_date: str,
    query: str = "",
) -> str:
    """AWS Signature Version 4 ``Authorization`` header value.

    ``path`` is the already URI-encoded request path. ``query`` is the canonical query string
    (parameters sorted by name, names and values percent-encoded); empty when there is none.
    """
    names = sorted(h.lower() for h in headers)
    lowered = {k.lower(): v.strip() for k, v in headers.items()}
    canonical_headers = "".join(f"{n}:{lowered[n]}\n" for n in names)
    signed = ";".join(names)
    canonical = "\n".join(
        [method, path, query, canonical_headers, signed, payload_sha256]
    )
    date = amz_date[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )

    def mac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k = mac(("AWS4" + secret_key).encode(), date)
    for part in (region, service, "aws4_request"):
        k = mac(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"
