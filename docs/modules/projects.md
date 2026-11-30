# Projects (`app/modules/projects`)

Staff register a project's GitHub repository, keep markdown README files with it and share it. Portal pages are under `/portal/projects`. A signed-in session is required; API keys are not accepted.

## Access

| Who | View | Edit details and READMEs | Share, change visibility, delete |
| --- | --- | --- | --- |
| Owner, admin | yes | yes | yes |
| Member with `edit` | yes | yes | no |
| Member with `view`; anyone signed in when visibility is `staff` | yes | no | no |
| Anyone else | 404 | 404 | 404 |

A caller who can see a project but lacks the permission gets `403 project_forbidden`. Only people who can manage a project see its member list. Sharing is by the email of an active user. There are no anonymous links.

Soft-deleting a user keeps their projects. Permanently deleting a user also deletes the projects they own, including ones shared with others.

## API (`/api/v1/projects`)

| Endpoint | Needs | Description |
| --- | --- | --- |
| `GET /` | sign-in | List visible projects: `q`, `scope=all\|mine\|shared`, `page`, `size` |
| `POST /` | sign-in | Create `{name, github_url, description?, visibility?}` |
| `GET /{id}` | view | One project, with the caller's `access` |
| `PATCH /{id}` | edit (`visibility`: manage) | Change fields |
| `DELETE /{id}` | manage | Delete with its READMEs and sharing |
| `GET, PUT /{id}/members` | manage | List members; share with `{email, permission: view\|edit}` |
| `DELETE /{id}/members/{user_id}` | manage | Stop sharing |
| `GET /{id}/readmes`, `GET /{id}/readmes/{readme_id}` | view | List (without content), read |
| `POST /{id}/readmes` | edit | Create `{filename, content}` |
| `POST /{id}/readmes/upload` | edit | Multipart `file` |
| `POST /{id}/readmes/import` | edit | `{overwrite}`: copy the GitHub README into `README.md` |
| `PUT /{id}/readmes/{readme_id}` | edit | `{content, version}`; an outdated `version` returns `409 readme_conflict` |
| `DELETE /{id}/readmes/{readme_id}` | edit | Delete |

## Rules

- A project has one repository address, `https://github.com/owner/repository`. Names are unique per owner.
- A project holds up to 20 READMEs named `*.md` or `*.markdown` (unique regardless of case), UTF-8, at most `README_MAX_KB` (512) each.
- Changes are audited as `project.*`; README content is not recorded.

## GitHub import

Public repositories only; no token is stored or sent. The server calls `api.github.com` (`GITHUB_TIMEOUT_S`, default 10) and saves whatever README GitHub reports for the default branch as `README.md`, whatever its original format. It is a one-time copy: import again to refresh it. Each user may import `GITHUB_IMPORTS_PER_MINUTE` (10) times a minute, and GitHub limits anonymous requests to 60 an hour for the whole server.

## Rendering

Raw HTML in markdown is shown as text. Only `http`, `https`, `mailto` and `#` links are active, so relative links to files in the repository do not work. Images appear as links because the content security policy blocks remote images.
