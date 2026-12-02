# Audit (`app/modules/audit`)

Record of security and administrative events, stored in the `audit` log files of each section (see [Logging](logging.md)). Admin-only: `GET /api/v1/admin/audit` (`actor_id`, `action`, `start`, `end`, `cursor`, `limit`) and the portal's [Logs page](logging.md) with Type set to `audit`. The response is `items` plus `next_cursor`; there is no total count.

`audit.record(session, ...)` stages an entry on the database session; it is written when that session commits and discarded on rollback.

Recorded actions: `auth.login`, `auth.login_failed`, `auth.login_locked`, `auth.password_changed`, `api_key.created|revoked|deleted|auth_failed`, `user.created|updated|soft_deleted|restored|deleted|password_reset|unlocked|rate_limit_set|grants_set|quotas_set`, `model.registered|updated|deleted|download_started|loaded|unloaded|default_set|synced`, `plugin.enabled_set`, `project.created|updated|deleted|member_set|member_removed|readme_added|readme_updated|readme_deleted|readme_imported|readme_synced|activity_refreshed`, `ollama.monitor_started|online|connectivity_failed|offline|restarted|model_loaded|model_unloaded|idle|active|memory_level_changed`.

Entries hold actor, target, details, client IP and request ID. Passwords, tokens and keys are never stored.
