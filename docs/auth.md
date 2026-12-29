# Authentication notes

Registration verification uses a token link (24h TTL, hashed at rest, constant-time compare).
6-digit OTP is not implemented; token-link is the canonical mechanism.
"""