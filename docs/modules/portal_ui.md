# Portal UI (`portal_ui/`)

Server-rendered Jinja2 pages with HTMX, plain CSS and a small JS file. One UI for both roles; navigation is role-aware and every route is enforced server-side. Pages call the same service functions as the JSON API.

| Page | Role |
| --- | --- |
| Dashboard, Projects (+ detail and README pages, see [Projects](projects.md)), API keys, Playground (LLM chat, TTS, STT with microphone), Password | all |
| System, Ollama (see [System](system.md)), Models, Users (+ detail: access, quotas, rate limit, keys), Analytics, Staff activity, Logs, Plugins | admin |

## Structure

`routes/` (pages, projects, admin, analytics, system, logs) · `templates/` and `templates/partials/` · `static/{css,js,vendor}` · `deps.py` (redirect-aware auth dependencies) · `rendering.py` (templates and the route class that turns errors into HTMX flash messages).

## Security

- Sign-in is a normal form post; every other write is an HTMX request carrying `X-CSRF-Token` (added in `portal.js`).
- Templates are auto-escaped. No inline scripts, inline styles or event attributes; the CSP is `script-src 'self'; style-src 'self'`.
- Assets are vendored (no CDN): htmx 2.0.4 (`e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447`) and Chart.js 4.4.7 (`206b6e8bb00fc7bba2c7ee80ca41db3e9e05ba7be0aa35abeba9cfd5357f5d0e`), SHA-256 of the files in `static/vendor`.

## Design system
`static/css/portal.css` is token based (colour, spacing, radius, shadow) with a single dark theme. There is no theme switch: the CSS has no light palette or `prefers-color-scheme` rule, and `<meta name="color-scheme" content="dark">` plus `color-scheme: dark` stop browsers from restyling or auto-darkening the page. Icons come from the `static/img/icons.svg` sprite via `macros.icon`. Shared macros: `header`, `stat`, `badge`, `level_badge`, `meter`, `bytes`. The CSP is unchanged: no inline script or style, so bars use `<meter>` and `<progress>` and chart colours come from CSS variables.

## Live pages
`/portal/system` (admin) polls `/portal/system/resources` every 5s and shows resources, history, model inventory and model adoption. `/portal/ollama` (admin) refreshes the server status every 5s and shows its history and life-cycle events. See [System](system.md).

Request, error and token counts on the dashboard, analytics and model-usage pages are shown in short form (`1.5K`, `1.3M`, `2.5B`); hovering shows the exact number (`compact` filter and `count` macro in `portal_ui`).
