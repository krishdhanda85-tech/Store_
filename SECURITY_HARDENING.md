# Security hardening changes

## Changes in this build
- Reseller API credentials are accepted only in `Authorization: Bearer` or `X-API-Key` headers. URL, query-string, form, and JSON-body API keys are rejected.
- Added a per-process reseller API request throttle: 120 requests per IP per 60 seconds. For multi-worker deployments, use a shared Redis-backed limiter at the edge/application layer.
- Removed wildcard API CORS. Browser origins are allowed only when explicitly listed in `API_CORS_ORIGINS` (comma-separated exact origins). Server-to-server API clients do not need CORS.
- Encryption of reseller, supplier, and related stored credentials now requires a dedicated `API_KEY_SECRET`; it no longer falls back to `BOT_TOKEN`.
- Flask sessions no longer derive their signing key from `ADMIN_PASSWORD`. Set a stable random `SECRET_KEY` in deployment variables.

## Required deployment configuration
Set these in Railway (or your hosting provider) before deploying:
- `SECRET_KEY`: a long random secret (at least 32 random bytes).
- `API_KEY_SECRET`: a separate long random secret; keep it stable and back it up securely.
- `ADMIN_PASSWORD`: a unique password of at least 16 characters. The current app warns on short values; change it manually before production.
- `API_CORS_ORIGINS`: optional comma-separated exact browser origins, e.g. `https://panel.example.com`. Leave unset if only server-to-server clients use the API.

Generate secrets locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"` (run separately for each variable). Never paste secrets into chat or commit them to Git.

## Important key migration note
Because encryption now uses only `API_KEY_SECRET`, existing encrypted supplier/reseller credentials created while relying on `BOT_TOKEN` may no longer decrypt. Before deploying, set `API_KEY_SECRET` to the exact value previously used for encryption (if one was already set). If the old installation relied on the BOT_TOKEN fallback, either migrate/re-encrypt stored credentials before deploying or expect to re-enter supplier credentials and regenerate reseller API keys. Do not rotate this secret casually.

## Limits
The API throttle is in-process and is not shared across workers or restarts. Put a shared rate limiter/WAF in front of a multi-worker production deployment. This patch is code hardening, not a penetration test or a guarantee of security.
