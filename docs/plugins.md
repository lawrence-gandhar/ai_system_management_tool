# Plug-ins

Services are pip-installable packages discovered through the `voice_agent.plugins` entry-point group. The host never imports a plug-in directly, so installing or uninstalling a package adds or removes its routes without host changes.

## Contract (`voice_plugin_sdk`)

A plug-in exposes `create_plugin(deps: PluginDeps) -> PluginInstance`:

- `deps.context("<service>")` is a FastAPI dependency returning a `ServiceContext`; `deps.admin` is an admin-only dependency.
- `PluginInstance.routers` is a list of `(prefix, APIRouter)`; `service` and `runtime` are optional.
- `runtime` is a `ModelRuntime` (download, remove, load, unload, loaded state). Local engines extend `LocalRuntime`.

Inside a route:

```python
spec = await ctx.authorize(requested_model)  # scope, rate limit, grants, availability, quota
async with ctx.track(spec) as usage:  # writes the request log and counters on exit
    ...
    usage.input_text = text  # what the user asked for
    usage.output.append(result_text)  # text produced, if any
    usage.characters = len(text)
```

`authorize` raises `ApiError` for denied calls and logs them. `track` records failures too, and records client disconnects as status 499.

## Adding a plug-in

1. Create a package depending on `voice-plugin-sdk` and declare the entry point:

   ```toml
   [project.entry-points."voice_agent.plugins"]
   my_service = "my_package.plugin:create_plugin"
   ```

2. `pip install -e packages/my_package` and restart. A plug-in that fails to load is skipped and listed as `failed` in the portal.
3. Services that take part in grants and quotas must be added to `SERVICES`, `SERVICE_UNITS` and `PROVIDER_BACKENDS` in `voice_plugin_sdk/catalog.py`.

Plug-ins can be disabled and re-enabled at runtime from the portal; changes to the installed set need a restart.
