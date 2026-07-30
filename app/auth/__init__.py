"""Authentication utilities: password hashing, JWT handling, route guards.

Three modules, split by what each one is allowed to touch:

- `security`     — pure crypto/JWT functions. No database, no request.
- `dependencies` — FastAPI guards that turn a bearer token into a `User`.
- `rate_limit`   — brute-force throttle for the credential endpoints.

Database work lives in `app.services.auth_service`, and the HTTP surface in
`app.routers.auth`.

Intentionally free of re-exports. `dependencies` imports `auth_service`, which
imports `security` from this package; a convenience import here would make that
a genuine import cycle, so callers name the module they want.
"""
