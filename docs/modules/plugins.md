# Plugin administration (`app/modules/plugins`, `app/plugins.py`)

| Endpoint | Description |
| --- | --- |
| `GET /api/v1/admin/plugins` | Installed plug-ins with version, service, enabled state and load errors |
| `PATCH /api/v1/admin/plugins/{name}` | `{"enabled": bool}` |

Disabling a plug-in makes its routes return `404 service_disabled` immediately and is stored in `plugin_configs`. Installing or removing a package requires a restart. See [plug-ins](../plugins.md) for the contract.
