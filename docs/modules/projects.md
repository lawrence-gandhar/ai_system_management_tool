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

Public repositories only; no token is stored or sent. The server calls `api.github.com` (`GITHUB_TIMEOUT_S`, default 10) and saves whatever README GitHub reports for the default branch as `README.md`, whatever its original format. Importing copies it immediately; it is then kept current as described under [Automatic sync](#automatic-sync). Each user may import `GITHUB_IMPORTS_PER_MINUTE` (10) times a minute, and GitHub limits anonymous requests to 60 an hour for the whole server.

## Automatic sync

Each repository refresh (see [Commit activity](#commit-activity)) also copies the README from the root of the default branch (`README.md`, `README.markdown` or `README`) into the project's `README.md`:

- It creates the file if the project has none, including after it was deleted in the portal.
- It updates the file only while its source is `github`. Editing it in the portal, or uploading or writing your own `README.md`, stops the sync; importing with replace resumes it.
- A repository README that is missing, empty, not UTF-8 or larger than `README_MAX_KB` leaves the project's file unchanged.
- It uses git, so it does not count against GitHub's API limit.

## Rendering

The project page shows `README.md`, or the first file by name when there is none; the others open from the file list. Raw HTML in markdown is shown as text. Only `http`, `https`, `mailto` and `#` links are active, so relative links to files in the repository do not work. Images appear as links because the content security policy blocks remote images.

## Commit activity

Shows how much has been pushed to each project's repository. Admins see it per person on the portal's **Staff activity** page (`/portal/activity`) and on each project; everyone else who can view a project sees only its totals and last commit date.

| Endpoint | Needs | Description |
| --- | --- | --- |
| `GET /api/v1/projects/{id}/activity` | view | Totals, last 7 and 30 days; `contributors` is null unless the caller is an admin |
| `POST /api/v1/projects/{id}/activity/refresh` | edit | Read the history now. A failure is reported in `error` and keeps the previous figures |
| `GET /api/v1/admin/project-activity` | admin | Projects and people: `inactive_days` (14), `inactive_only` |

### How it is collected

The server makes a temporary history-only clone (`git clone --bare --filter=tree:0`), reads `git log`, downloads only the README and deletes the clone. It needs `git` and HTTPS access to `github.com`, uses no token and no REST API quota, and ignores the server's git configuration and credentials. Renamed repositories are not followed: update the project's address.

A background task reads each project again after `ACTIVITY_REFRESH_HOURS` (0.25, the minimum), checking every minute, so changes appear within about 16 minutes and new projects within about a minute. Reload an open page to see them. `ACTIVITY_REFRESH_ENABLED=false` turns off the automatic sync of both. Manual refreshes are limited to `ACTIVITY_REFRESHES_PER_MINUTE` (5) per user and audited. One download may take `GIT_TIMEOUT_S` (120); repositories above 200,000 commits are not counted. `GIT_BIN` selects the executable.

### What the numbers mean

- Pushed, non-merge commits on all branches, by author date in UTC. "Last 7 days" includes today.
- Forks include the commits inherited from the original repository.
- Authors match accounts by email. Personal or GitHub "noreply" addresses show without a match, and the account then appears as having no commits.
- Across projects, a repository registered more than once counts once. Active staff with no matching commits are listed.
- Pull requests, reviews and comments are not tracked. Commit counts are only a rough measure of work.
