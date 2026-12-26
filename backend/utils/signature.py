import hashlib
import hmac


def valid_signature(secret: str, body: bytes, header: str) -> bool:
    """Check GitHub's X-Hub-Signature-256 header. False when either side is missing."""
    if not header or not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    # Compare bytes: compare_digest raises on non-ASCII str, and the header is untrusted.
    return hmac.compare_digest(expected.encode(), header.encode())
