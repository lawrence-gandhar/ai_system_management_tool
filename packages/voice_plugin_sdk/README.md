# voice-plugin-sdk

Contracts shared by the host app and service plug-ins. No host imports; safe to depend on from any plug-in.

| Module | Contents |
| --- | --- |
| `plugin` | `PluginDeps`, `PluginInstance`, `ServiceContext` protocol, `ENTRY_POINT_GROUP` |
| `runtime` | `ModelRuntime` (download, remove, load, unload, loaded state), `LocalRuntime` for in-process engines, `BackendUnavailableError` |
| `models` | `ModelSpec` (what a plug-in receives for a model), `Usage` (what a plug-in reports) |
| `catalog` | Services, units, provider/backend matrix and model reference validation |
| `downloads` | `hf_snapshot_download` with progress, `safe_remove` (deletes only inside the models directory) |
| `settings` | `PluginSettings` base (`MODELS_DIR`) |
| `errors` | `ApiError(status, code, message)` |

A runtime can opt in to automatic registration of models it finds on the host by setting `discovery_provider` and implementing `discover()` (returns `DiscoveredModel`s) and, if refs have aliases, `canonical_ref()`.

`LocalRuntime` keeps loaded backends per model, loads, runs and closes them on one dedicated thread (MLX arrays are bound to their creating thread), and turns a missing optional dependency into `BackendUnavailableError`.

See [docs/plugins.md](../../docs/plugins.md) for writing a plug-in.

```bash
pytest packages/voice_plugin_sdk
```
