# Auth (`app/modules/auth`, `app/core`)

Email and password sign-in for the portal and the management API. Roles: `admin`, `staff`.

| Endpoint | Description |
| --- | --- |
| `POST /api/v1/auth/login` | `{email, password}` → bearer token; also sets session cookies |
| `POST /api/v1/auth/logout` | Clears cookies |
| `GET /api/v1/auth/me` | Current user |
| `POST /api/v1/auth/password` | Change password (returns a fresh token) |

## Behaviour

- Passwords: bcrypt over a SHA-256 prehash; new passwords are 1–128 characters (no complexity rules). Admins create accounts with a temporary password and the user must change it before using anything else (`password_change_required`). This includes the first admin, seeded from `ADMIN_PASSWORD` or made with `create-admin`. `python -m app.cli reset-password --email <email>` sets a new temporary password and unlocks the account.
- Lockout: `LOGIN_MAX_ATTEMPTS` failures lock the account for `LOGIN_LOCKOUT_MINUTES`; logins are also rate limited per IP and email. Unknown users and wrong passwords return the same error.
- Tokens: HS256 JWT with expiry (`JWT_EXPIRE_MINUTES`) and a `tv` claim. Password changes, resets, role changes and deactivation bump `token_version`, which invalidates existing tokens.
- Sessions: bearer header or `access_token` HttpOnly cookie. Cookie-authenticated writes require the `X-CSRF-Token` header to match the `csrf_token` cookie.
- API keys authenticate only the service routes (`/v1`, `/api/v1/llm|embed|tts|stt`), never management routes.
- Authorization is enforced by dependencies in `app/core/deps.py`: `CurrentUser`, `Admin`, and `resolve_target` (staff can only act on themselves).

## Config

`JWT_SECRET` and `API_KEY_PEPPER` (32+ characters, required), `JWT_EXPIRE_MINUTES`, `COOKIE_SECURE`, `LOGIN_MAX_ATTEMPTS`, `LOGIN_LOCKOUT_MINUTES`.
