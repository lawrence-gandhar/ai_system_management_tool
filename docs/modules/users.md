# Users (`app/modules/users`)

Admin-only user management. Staff never reach these endpoints.

| Endpoint | Description |
| --- | --- |
| `GET/POST /api/v1/admin/users` | List (search, role, `status=active\|inactive\|deleted`, paging) / create. Without `status`, deleted users are hidden |
| `GET/PATCH /api/v1/admin/users/{id}` | Read / update email, name, role, active |
| `DELETE /api/v1/admin/users/{id}?mode=soft\|permanent` | Soft delete or permanently delete (`mode` is required) |
| `POST .../{id}/restore` | Restore a soft-deleted user |
| `POST .../{id}/reset-password` | Set a temporary password |
| `POST .../{id}/unlock` | Clear a lockout |
| `PUT .../{id}/rate-limit` | Requests per minute (`null` = default) |
| `GET/PUT .../{id}/grants` | Services and models the user may use |
| `GET/PUT .../{id}/quotas` | Monthly quota per service, with usage |

## Rules

- A grant is a service (`llm`, `tts`, `stt`, `embed`) plus either all models or a list of models of that task. Admins can use every service and model.
- Quota units: `tokens` or `requests` for `llm`, `characters` or `requests` for `tts`, `audio_seconds` or `requests` for `stt`, `tokens` or `requests` for `embed`. Periods are calendar months in UTC.
- The last active admin cannot be demoted or deactivated. To block sign-in but keep the account, deactivate it instead of deleting it.
- Email changes are lowercased, must be unique, and sign the user out of existing sessions. The audit entry records the previous email.
- **Soft delete** (`mode=soft`) signs the user out, revokes their API keys, blocks sign-in and hides the account from the default list. Access, quotas, usage and history stay, and the email stays reserved. Deleted users cannot be edited until restored (`user_deleted`).
- **Restore** makes the account active again and signs out any old sessions. Revoked API keys stay revoked and the user keeps their previous password.
- **Permanent delete** (`mode=permanent`) also deletes their API keys, access grants, quotas and monthly counters, and frees the email. Request logs and audit entries are kept with the user link cleared (analytics show "(deleted)"); the audit entry records the deleted email. A soft-deleted user can be deleted permanently.
- You cannot delete your own account, soft or permanent.
- Inactive and soft-deleted users can both be filtered in the portal user list; inactive users stay fully editable.
- Every change is written to the audit log.

`python -m app.cli create-admin --email <email>` creates the first admin; `ADMIN_EMAIL`/`ADMIN_PASSWORD` seed one on startup when no admin exists.
