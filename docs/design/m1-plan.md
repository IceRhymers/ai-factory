# M1 plan: `aif doctor`, `plan`, `apply` and `retire`

**Status: accepted, 2026-12-04**, with decisions D1–D13 as proposed. T0 then
changed D7, D10 and D12, and settled that M1 supports Omnigent login off only
([below](#decisions)). The decisions are numbered D1, D2, … to keep them apart
from the ADR's.

M1 is the second milestone in [initializer.md](initializer.md#milestones). M0
turns `factory.yaml` into files; M1 makes them real. `aif apply` creates the
factory's repos, its GitHub App, its service principal, its factory host and
its Omnigent agents, projects and automations. `aif retire` takes them away
again. Nothing runs on its own yet: the automations are created paused, and
the Brain that switches them on is M2.

**Done when** `aif apply` creates a factory from a hand-written spec, and
`aif retire` takes it down to what stays. In detail:

1. `aif doctor` on this Mac passes its setup checks in `owner` mode, and
   refuses `principal` mode, naming the managed config it found. Once the
   factory host is made, it fails in `owner` mode too: the managed token
   helpers give the host no token ([Risks](#risks)).
2. `aif apply` on a test factory in `owner` mode creates everything M1 owns
   ([Resources](#resources)), including the four projects: the App installed
   on exactly the two repos, the principal with its secret, and the factory
   host connected under launchd. Every automation is paused.
3. `aif plan --detailed-exitcode` then exits 0, and a second `aif apply`
   changes nothing.
4. A chat started from the Plan project's "+" runs the intake agent on the
   factory host, in the clone. From it, `git push` and `gh pr create` act as
   the App's bot, and the Databricks CLI as the principal. Its Factory MCP
   tools fail until the Brain exists (M2). On this Mac the chat's turns fail
   on the managed config, so the commands run through a session's shell
   instead, and the turns run in item 8.
5. A second test factory applied to the same server clashes with nothing.
   Neither one's `apply` or `retire` touches the other's resources, or your
   own agents, projects and sessions.
6. `aif retire --list --write --keep identities`, then `aif retire --apply`,
   takes the first factory down to what stays plus its identities. `aif apply`
   then brings it back with no org owner, admin or browser step, on the same
   Omnigent host (the same host id).
7. `aif retire --apply` with the default plan leaves only the repos and the
   checklist's [what stays](operations.md#retiring-a-factory).
8. Items 2 to 4 also pass in `principal` mode on a Linux host with
   `systemd --user` and no managed config, where inference runs as the
   principal.
9. This repo's CI is green, with the plan, apply, retire and isolation tests.

**Results.** The list held at the end of T10, on its code. Each task's PR
has its run:

- Items 1 and 4 ran on this Mac in T2 and T7. In T10 item 1 ran again, on
  the final code, and `t2check`'s doctor failed only on the two managed token
  helpers.
- Items 2 and 3 ran in T8, on `t8check` in `owner` mode, and item 5 for
  `apply` and `--prune`, beside `t2check` and things of your own. In T10
  `t2check`, moved to the final code, planned 2 updates, applied them, then
  planned none, and nothing outside it changed.
- Item 6 ran in T9 on `t2check`, item 7 on `t8check`, and item 5 for
  `retire`.
- Item 8 ran in T10, on `t10check` in a Linux container with systemd
  ([spike-results.md](spike-results.md#m1-t10-principal-mode-on-a-linux-host)).
  The chat's turn ran as the principal. Its intake agent refused to run item
  4's commands, as its protocol says, so they ran through its session's shell
  route, as on this Mac. Item 7 held there too, and nothing outside
  `t10check` changed.
- Item 9 held on each PR.

## Scope

| In M1 | Not in M1 |
|---|---|
| `aif doctor`: the setup checks, then the factory's identities and host once applied | The Brain, its service, credential health, `aif status`, `aif list`, `aif drain` and `resume` (M2) |
| `aif plan` and `aif apply` for steps 1–6, 8, 9 (the factory's principal) and 11–14 of the [resource table](initializer.md#plan-and-apply) | Deploy environments, connections, the staging and prod principals, the usage view, the gateway rate limit, the dev catalog grants and `deploy.yml` (M4, D4c) |
| `aif retire --list [--write]` and `--apply` | The Architect's retire session (M3), and `aif init` and recipes (M3) |
| The stacks `dab-python` and `databricks-app-fastapi` (Q3), and the monorepo's files | `aif apply --rotate` (M2, with the credential checks); `aif upgrade` (later) |
| `aif credential github\|git` and the `gh` shim, moved from M2 (D4a) | `aif mcp-bridge` (M4) |
| `identity.databricks.workspace` (D1) and rule 19 (D2) | Omnigent login on: each host needs a password login of its own (T0) |

M4's resources show in `aif plan` as "later (M4)" and are skipped, so a full
spec such as acme's applies in M1 (D4c). The Brain's own step 15 is M2, but
M1 writes what the bundles and `aif list` need from it: the `mcp` and
`control` tokens, and the registration `factory.json` (D4b).

## Package layout

This follows the planned layout in
[initializer.md](initializer.md#this-repos-layout-planned), with one change:
the three REST clients share `clients/`, which takes the planned `omnigent/`'s
place (D3). M1 adds:

```
src/ai_factory/
  errors.py             AifError: a message and its fix
  cli/                  + doctor, plan, apply, retire, credential
  clients/
    command.py          runs gh, databricks, git and uv, behind one signature
    http.py             one httpx setup: timeouts, retries, tokens redacted from errors
    github.py           the REST calls aif makes; your token from `gh auth token`
    databricks.py       SCIM, rule sets, OAuth secrets, the AI Gateway's model list; your
                        token from your profile
    omnigent.py         /v1/info, hosts, agents, projects, scheduled tasks, sessions
    tokens.py           the factory's own: the App's JWT and installation tokens; M2M tokens
  doctor/
    checks.py           each check: pass, warn or fail, with a fix
    managed.py          org-managed Claude Code and Codex config, read only
    system.py           what doctor reads of the machine: memory, ports, commands
  provision/
    model.py            Resource, Change (create, update, delete, no-op, later, waiting), Plan
    context.py          what a provider is given, and the Provider protocol
    state.py            .aif/state.json
    paths.py            the machine paths, per factory
    registration.py     factory.json: which repo a factory name means
    pin.py              the ai-factory pin: its source, pyproject.toml and uv.lock (D7)
    git.py              git for the first commits and the adopt PR's branch, with your gh login
    github.py           repos and their files, labels, rulesets, settings, the control issue
    app.py              the manifest flow and the installation
    envfile.py          the factory's env file: each writer keeps the others' lines
    databricks.py       the principal, its entitlement and its secret
    host.py             clone, HOME, host.env, Omnigent config, service unit, owner login
    omnigent.py         agents, projects, automations
    run.py              plan and apply: the order, the prompt, the exit codes
    retire.py           the inventory, the retire plan, the steps in checklist order
  identity/
    credential.py       aif credential github|git, and the token cache
    shim.py             the gh shim
  render/
    monorepo.py         the monorepo's files: each stack's project, AGENTS.md, the issue
                        forms, the PR template, ci.yml and .gitignore
  catalog/
    stacks/<stack>/     monorepo templates, one directory per stack
    monorepo/           AGENTS.md, the PR template, ci.yml and .gitignore
tests/
  fakes/                in-memory GitHub, Databricks and Omnigent, as httpx transports; the
                        commands aif runs, with real git against the fake GitHub's bare repos
  golden/monorepo/      the monorepo's files for acme, which creates one, and for a spec
                        that adopts one
  golden/plans/         what plan and apply print, for the same two
  live/                 opt-in: `pytest -m live` against real systems
```

New dependencies: httpx, PyJWT and cryptography, all three already in the
environment through Omnigent. No SDKs (D3). `ai-factory` pins Omnigent 0.24,
with a cap, `opentelemetry-api<1.46`: a fresh resolution otherwise breaks
Omnigent's server, on FastAPI 0.165, which 0.24 still resolves ([T0](spike-results.md#m1-t0-the-app-the-principal-and-omnigent-for-apply)).
The Omnigent client sends `Origin: omnigent://internal`, as Omnigent's own
clients do.

Each provider reads its resources, plans their changes, applies one change at
a time, and deletes. The delete code serves both `--prune` and `retire`, so it
lands with the provider, not with `retire`.

## The spec

| Change | Why |
|---|---|
| `identity.databricks.workspace`: required, the workspace's `https://` URL | The spec doesn't say which workspace the factory lives in. The host's provider needs it for the AI Gateway's routes, `apply` for the principal, and the stacks for `databricks.yml`. `apply` finds your own profile by it (D1) |
| Rule 19: `repos.factory.name` and `repos.monorepo.name` have the same owner | The App is private to one account, and a private App installs only on the account that owns it (D2). With rule 12, the tracker repo has that owner too |
| `repos.monorepo.stacks`: only the catalog's stacks | An unknown stack is rule 1, like any other bad value; the JSON Schema lists them |

The annotated example in
[factory-spec.md](factory-spec.md#annotated-example), the sample specs and the
fixtures all gain a workspace. The golden trees don't change for it: no
generated file names the workspace. They change for `check.yml` (D7).

## Commands

| Command | Does | Exit codes |
|---|---|---|
| `aif doctor [--json]` | Runs the [checks below](#aif-doctor): the setup checks, then the factory's own once applied. Prints a fix for each failure and warning. Writes nothing but the sandbox check's agent and session, which it deletes | 0 nothing failed (warnings allowed), 1 a check failed, 2 can't read the spec, or it's invalid |
| `aif plan [--only <provider>] [--json] [--detailed-exitcode]` | Validates and renders in memory, reads the live state of each resource, and prints the changes. Writes nothing but `.aif/state.json` | 0; 1 an error; with `--detailed-exitcode`, 2 when there are changes |
| `aif apply [--only <provider>] [--prune] [--yes]` | Plans, shows the plan and asks once, then applies it one provider at a time. `--prune` also deletes what the spec no longer has (D8) | 0 done, 1 failed, 3 stopped: waiting on someone else (D10) |
| `aif retire --list [--write [--keep identities]]` | Lists what the factory has at each step of the checklist, and its open work, and writes them to `.aif/retire/inventory.json`. `--write` also writes the default [retire plan](#the-retire-plan); `--keep identities`, the one that keeps the identities. Writes nothing else | 0, 1 |
| `aif retire --apply [--confirm <name>]` | Lists again, then shows the retire plan with what each step removes, and asks you to type the factory's name. Then it stops the factory and carries out the plan | 0 done, 1 failed or cancelled, 3 stopped: a step needs rights you don't have |
| `aif credential github\|git --factory <name>` | For the `gh` shim and git, not for people: prints a fresh installation token, or answers git's credential protocol. It reads only the factory's env file, its key and its token cache, not the spec | 0, 1 |

`aif retire` with neither flag starts the Architect, in M3; until then it says
so. `--write` goes with `--list`, `--keep` with `--write`, and `--confirm` with
`--apply`. Every other command takes `--spec <path>` and `--factory <name>`, which
finds the factory repo through its registration. `doctor`, `plan`, `apply` and
`retire` take `--databricks-profile` when more than one of your profiles points
at the workspace. `apply` takes `--ai-factory-source <git url>@<commit>`, with the
commit's full id, for the `ai-factory` a new factory repo pins (D7). The
providers for `--only` (D9) are `github`, `app`, `databricks`, `host` and
`omnigent`, in the order `apply` runs them. With `--only`, a provider whose
dependency isn't applied yet shows its changes as waiting on it.

`aif plan` for the acme example, from nothing, as a workspace user who isn't
an admin:

```
acme: 33 to create, 1 waiting on someone else, 6 later (M4)

github
  + repo          acme/acme-factory        private; factory.yaml and the rendered tree
  + repo          acme/acme-monorepo       from dab-python, databricks-app-fastapi
  + labels        acme/acme-monorepo       35 labels
  + issue         acme/acme-monorepo       the control issue, pinned
  + rulesets      acme/acme-factory        ai-factory (main)
  + rulesets      acme/acme-monorepo       ai-factory (main), ai-factory-tags (v*)
  + settings      acme/acme-monorepo       squash only; delete branches on merge
  · environments  staging, prod            later (M4)
  · workflow      deploy.yml               later (M4)
app
  + github app    acme-factory             in the browser, as an owner of acme or an App manager
  + installation  acme-factory             on acme-factory and acme-monorepo only
databricks
  ! principal     acme-factory             needs a workspace admin (below)
  + secret        acme-factory             for 730 days, in the profile acme-factory
  · principals    acme-staging, acme-prod  later (M4)
  · grants        dev catalog, usage view  later (M4)
  · rate limits   strong, fast             later (M4)
  · connections   slack, jira, glean       later (M4)
host
  + host          acme                     clone, HOME, host.env, Omnigent config, launchd unit
omnigent
  + agents        acme-foreman             and 12 more
  + projects      Acme · Plan              and 3 more; "+" in Plan starts acme-intake in the clone
  + automations   acme:tick                and 4 more; paused

Waiting on someone else:
  principal acme-factory: ask a workspace admin to create the service principal acme-factory, with the workspace-consume entitlement, and to make you its manager
    https://acme.cloud.databricks.com/settings/workspace/identity-and-access/service-principals
```

`+` creates, `~` updates, `-` deletes (with `--prune` only), `!` waits on
someone else and `·` is later. `--json` prints the same as data. The summary
counts changes, not rows: a row such as `agents` holds several. Here `apply`
creates the repos and the App, then stops at the principal. Once an admin has
created it and made you its manager, the re-run makes its secret and carries
on from there.

**When `apply` needs someone else** (D10). It stops with exit 3 and prints
exactly what to ask for, with the link they need. Re-run it once they are
done.

| Step | Needs | `apply` |
|---|---|---|
| Create the App | an owner of the org, or an App manager. On a user account, you | runs the manifest flow in your browser. Without the right, GitHub's page refuses you, and once the wait runs out `apply` says to ask an owner to make you an App manager: the flow's callback is on your machine, so an owner elsewhere can't finish it for you |
| Install the App on the two repos | an owner of the org, or an admin of both repos, unless the org limits installs to owners. Not an App manager as such, but whoever creates a repo is its admin (T0) | opens the install page with the two repos preselected, and waits for the installation. It finds it with the App's own key, whoever installs it, and checks it. Without the right, stops with the page's link for someone who has it; the re-run finds their installation. When the org limits installs to owners, GitHub sends yours to them as a request, and `apply` stops until an owner approves it. An installation on other repos, or suspended, or with new permissions to accept, waits for a person in the browser: a `gh` login can't change one |
| Create the principal, with `workspace-consume` | a workspace admin | asks an admin to create it and make you its manager. An admin who runs `apply` creates it, and is its manager already. A principal without the entitlement waits for an admin to add it; an admin's `apply` adds it. `apply` knows an admin by the `admins` group in SCIM `Me` |
| Create the principal's OAuth secret | its manager, or a workspace admin (T0) | creates it, for 730 days, the most Databricks allows, and writes it to the profile. Without the right, asks an admin or a manager of the principal to make you its manager |
| Delete the repos (retire) | the `delete_repo` scope on your `gh` login | says to run `gh auth refresh -s delete_repo` |
| Delete the App (retire) | an owner of the org, or an App manager | prints the App's settings link; GitHub has no API for it |
| Delete the principal (retire) | a workspace admin, to remove it from the workspace. Then, where the workspace shares its identities with the account, an account admin, to delete it there (T0) | deletes its secrets, as its manager, or asks to be made its manager; deletes its profile on this machine; removes it from the workspace, or asks an admin to. What stays names its id, for an account admin |

## Resources

The steps are those of the [resource table](initializer.md#plan-and-apply);
the retire column names the step of the
[retiring checklist](operations.md#retiring-a-factory) that removes each.

| # | Resource | `apply` in M1 | `retire` in M1 | Task |
|---|---|---|---|---|
| 1 | Factory repo | create; commit `factory.yaml`, the rendered tree, `pyproject.toml` with its `uv.lock` (D7) and a `.gitignore` with `.aif/` and `.venv/` in your checkout, and push that as its first commit. What you have already is kept: your commits, your `pyproject.toml`, and your `.gitignore`, which gains the two lines. A repo of that name is the factory's when the state records it or the checkout's origin names it. After that it changes by PR, and `apply` warns when the checkout has changes not committed, isn't at the repo's `main`, has no origin or another one, or isn't a git checkout (D6) | 9: keep, archive or delete | T3 |
| 2 | Monorepo | `create`: a private repo, from the stacks, with `AGENTS.md`, the issue forms, the PR template, `ci.yml` and a `.gitignore` in its first commit. `adopt`: one PR, from the branch `ai-factory/files`, with the files its base branch lacks, but not `ci.yml` or `.gitignore`, since the repo has its own. The PR is opened once: closed or merged, it isn't opened again. After that the files are the monorepo's (D6). The issue forms go to the tracker repo, whichever of the two it is | 9; an adopted one is only kept or archived | T3 |
| 3 | GitHub App | the manifest flow, with a `setup_url` back to the same callback; the App's key and lines on this machine; the install page with the two repos preselected; the installation, checked as `selected` with exactly those two, not suspended and with the App's permissions accepted (T0). The plan stops on an App by the name that isn't the factory's, or one whose key this machine lacks or GitHub refuses | 2: uninstall it with its own key (T0); 10: by hand | T4 |
| 4 | Labels | on the tracker repo: a label per state and modifier, named with `tracker.label_prefix` (`<label_prefix><state>`), then `source:*`, `role:*` for each enabled role, and `epic`; 35 for acme. Create, and update the name's case, the colour and the description. `--prune` deletes the labels the factory no longer wants: those the state records, and those with the prefix | 8: the factory's, and no others | T3 |
| 5 | Rulesets | `ai-factory` on the base branch of both repos (the factory repo's is `main`): a PR, the required checks, no force-push or deletion. `ai-factory-tags` on `v*` of the monorepo: no change or deletion. Created after each repo's first commit, since with no bypass list they bind owners too (T0). They need an admin of the repo. GitHub Free has none for private repos: `apply` warns and goes on without them | 8 | T3 |
| 6 | Repo settings | on the monorepo: `pipeline.pr.merge_method` only, and delete branches on merge. They need an admin of the repo, and GitHub shows them only to those who can change them | none: left as set | T3 |
| 7 | Deploy environments | later (M4) | none | |
| 8 | Control issue | with `brain.control_issue`: create it on the tracker repo and pin it. It is the issue the state records, or else an open one with its title or its marker comment. Reopen it, set its title and body, and pin it again. GitHub pins at most 3 issues a repo, so with 3 pinned already `apply` fails and says to unpin one. With `brain.control_issue: false`, `--prune` unpins and closes it | 8: close and unpin it | T3 |
| 9 | Databricks principals | the factory's principal, in both inference modes: create it, or wait for an admin to (D10); the `workspace-consume` entitlement; an OAuth secret, written to its profile in the factory's Databricks file with `auth_type = oauth-m2m`. The principal is found by its name; several by that name stop the plan, unless the state records one of them. A secret's value comes only when it is made, so a profile that is missing, lacks a key, points at another workspace, is another principal's or is refused gets a new secret, and the one the state recorded is deleted. The new one must mint a token before `apply` goes on. The state records the principal's two ids, and the secret's id and expiry, never its value. Later (M4): the staging and prod principals, the grants (the test environments' catalogs, and the usage view in `principal` mode), the rate limits in `principal` mode, and the connections | 3: delete its secrets and its profile, then remove the principal from the workspace; an account admin deletes it from the account (T0) | T5 |
| 10 | Connections | later (M4) | none | |
| 11 | Host clone and factory host | everything in step 11, as one resource made of parts, in this order: the venv, synced with `uv sync --locked --no-dev` from the factory repo's `uv.lock`; the clone, as the App; its git config; the shim; the factory `HOME`; `host.env`; the host's Omnigent config, with its name, its host id and the `gateway` provider; in `owner` mode your login; and the unit. Each part is checked on this machine alone, so the plan works before the providers the host needs have applied. A change to the venv, `host.env`, the Omnigent config or the unit restarts the host at once: `apply` doesn't drain it first (M2). Then `apply` waits up to 90 seconds for the host to come online, as itself. The plan stops on a path at the clone that isn't a clone of the monorepo, or a config file that can't be read. The state records the host's id under `omnigent.host` | 7: stop the unit and remove it, then the files; `host_config` and `owner_login` can be kept | T6 |
| 12 | Omnigent agents | upload each bundle, a disabled role's too, as a `.tar.gz` with the `mcp` token filled in. Uploaded agents are listed only with `?scope=user` (T0). The state records each agent's id, the archive's hash and the version the server gave it, so a changed bundle or token, or a version changed on the server, uploads it again. `--prune` archives the open sessions of an agent the spec no longer has, then deletes it with `force=true` | 6, after its open sessions are archived, with `force=true` | T7 |
| 13 | Omnigent projects | create the four. With `intake.conversation`, Plan's config sets `agent_id`, `host_id`, `workspace` and `use_worktree: false`, so its "+" starts the intake agent on the factory host, in the clone. Only those four keys are aif's, and only in Plan: the rest of a project's config, such as its icon, stays as set. Without `intake.conversation`, Plan loses the four while they still name the intake agent. A new prefix renames the projects, with any config in the same PATCH (T0). A project deleted on the server is made again, and its open sessions and automations are moved into the new one. A move cut short goes on at the next `apply` | 6, last, once your sessions and automations filed in them are moved out | T7 |
| 14 | Automations | create each on the factory host, in the clone, in its phase's project, then pause it in the same step: a task is created `active`, and takes no `state` on create (T0). If the pause fails, the task is deleted again. The server checks the workspace on the host, so `apply` stops when the host isn't online. An update PATCHes every field but `state`, so one switched on stays on, and sends `workflow_id` null, so a saved workflow someone attached in the web UI comes off: while one is attached, Omnigent 0.24 refuses a new prompt without it. `--prune` deletes an automation the spec no longer has before any agent | 6, first: Omnigent deletes an agent even while a task names it (T0) | T7 |
| 15 | Brain | later (M2). M1 writes the `mcp` and `control` tokens and the `aif list` registration (D4b). The first agent's upload makes the tokens. When either is missing, it is made again and every agent is uploaded again. Neither is in the state or the plan | 6: the tokens; 7: the registration | T1, T7 |

Step 1 of the checklist, settling the work and stopping, is a minimal drain in
M1 (D11). `retire --apply` always runs it first, whatever the plan keeps. It
pauses the factory's automations, so with `omnigent: keep` they stay paused.
Then it waits up to 10 minutes for its agents' sessions to finish their turns,
and names them. It looks every 10 seconds. A session is in a turn while it is
`running` or `waiting`; Omnigent 0.24's lists show both as `running`. When the
wait runs out, `retire` interrupts those still running, as the web UI's stop
button does (`POST /v1/sessions/{id}/events` with `{"type": "interrupt"}`), and
goes on. Steps 4 and 5 have nothing to remove until M4.

Resources are found by deterministic names. `.aif/state.json`, git-ignored,
records their ids and the hash of each uploaded bundle. A name that is taken
on a server or account, but by nothing this factory's state or registration
knows, is a clash: `plan` and `doctor` refuse it rather than adopt it. So
losing the state stops the next plan. It finds the factory repo again through
the checkout's origin, an adopted monorepo, the factory host, and the principal
and its secret. But the agents, automations and projects on the Omnigent
server clash, and the fix says to delete them there first. A monorepo the
factory created clashes too, and the fix is `repos.monorepo.mode: adopt`. The
state keeps each resource by provider, kind and name, with the id the server
gave it: agents, automations and projects under `omnigent`, and the factory
host as `host`/`host`. A project's record names its phase too, so a new prefix
finds it. Doctor's names check reads those ids, so T6 and T7 keep to them, and
`plan` stops with the same message.

GitHub's rows run in this order: the two repos, the adopt PR, the labels and
the control issue, then the rulesets and the settings. `apply` stops at the
first change that waits on someone else, so what needs write access to a repo
comes before what needs an admin of it. Whoever creates a repo is its admin;
an adopted monorepo may need its admin (D10), and one you can only read waits
for write access. An existing repo by the monorepo's name that the state
doesn't record is a clash when the spec creates it: `repos.monorepo.mode:
adopt` works in it instead, as after losing `.aif/state.json`.

## Machine paths

Every path is per factory, under the factory host's Unix user. Directories are
`0700`, and files that hold a secret `0600`. `~` is that user's home, from the
password database, not `$HOME`: the factory host runs `aif credential` with a
`HOME` of its own.

| Path | Holds | Task | Kept with `--keep identities` |
|---|---|---|---|
| `~/.config/ai-factory/<factory>/env` | `AIF_MCP_TOKEN`, `AIF_CONTROL_TOKEN`, and the App's lines: `AIF_GITHUB_APP_ID`, `AIF_GITHUB_APP_KEY` (its key's path), `AIF_GITHUB_INSTALLATION_ID`, and `AIF_GITHUB_REPOS`, the two repos its tokens are minted for. Each writer keeps the others' lines | T4, T7 | the App's lines |
| `~/.config/ai-factory/<factory>/github-app.pem` | the App's private key. The docs put it in `env`; a key is several lines, so it gets a file of its own | T4 | yes |
| `~/.config/ai-factory/<factory>/databrickscfg` | the principal's M2M profile, named by `identity.databricks.profile`: `host`, `client_id`, `client_secret` and `auth_type`. In `owner` mode, your login's profile too, `<factory>-owner`, which `identity.databricks.profile` can't be, and the CLI's setting `auth_storage = plaintext`, in `[__settings__]`, so that it keeps your login's tokens in a file, not the OS keyring ([operations.md](operations.md#whose-login-runs-inference)). Each writer keeps the others' profiles. Removing the last profile removes the file: the settings, and the empty `[DEFAULT]` the CLI's login adds, are no profiles | T5, T6 | yes |
| `~/.config/ai-factory/<factory>/databrickscfg.bak` | the Databricks CLI's copy of `databrickscfg` from before it last wrote it. In `owner` mode its login leaves one, which holds the principal's profile and its secret. aif never writes it. Retire's step 7 removes it with `databrickscfg` | T9 | yes |
| `~/.config/ai-factory/<factory>/host.env` | the factory host's environment ([operations.md](operations.md#several-factories-on-one-omnigent)), one `KEY=value` a line, as the shell reads it. Its `TMPDIR` is the factory's own unless that is too long for tmux's socket, which must stay under 104 bytes on macOS (T0) and 108 on Linux; then it is `/tmp`, where Omnigent makes each terminal's directory private. Its `PATH` is the shim's directory, then the directories of the tools the host runs, as found on your `PATH`, then the system's | T6 | no: rewritten |
| `~/.config/ai-factory/<factory>/omnigent/` | the host's `OMNIGENT_CONFIG_HOME`: its `config.yaml`, with its name, its host id and the `gateway` provider. aif sets those three and keeps the rest, comments too, and keeps a host id that is there already | T6 | yes, so the host reconnects as itself |
| `~/.config/ai-factory/<factory>/factory.json` | the registration: the factory repo's path, the Brain's URL | T1 | no |
| `~/.local/share/ai-factory/<factory>/home/` | the factory `HOME`: Claude Code's config (`.claude`), Codex's (`.codex`, whose `config.toml` sets `allow_login_shell = false`), `gh`'s (`.config/gh`) and git's (`.gitconfig`, empty: the clone's own config names the App), and in `owner` mode the Databricks CLI's token cache, `.databricks/token-cache.json`. That file holds your login's refresh token in plaintext, since the OS keyring has no keychain under this `HOME`. Its directories are `0700`, `.config` too | T6 | the token cache, in `owner` mode |
| `~/.local/share/ai-factory/<factory>/bin/gh` | the shim, first on the host's `PATH`. T4 made it; the host provider writes it | T4, T6 | no |
| `~/.local/share/ai-factory/<factory>/venv/` | the pinned `ai-factory` and its Omnigent, synced from the factory repo's `uv.lock`, which the host and git's helper run (D7, D13). `.aif-uv-lock` holds the lock's sha256, so a new lock syncs it again. `ai-factory` depends on `databricks-sdk` for Omnigent's token helper, rather than on Omnigent's `databricks` extra, which brings a database server's drivers | T6 | no |
| `~/.local/share/ai-factory/<factory>/omnigent-data/` | the host's `OMNIGENT_DATA_DIR` | T6 | no |
| `workspace.clone`, and `<clone>-worktrees/` | the clone; by default `~/.local/share/ai-factory/<factory>/monorepo` | T6 | no |
| `~/.local/state/ai-factory/<factory>/` | the host's log, `host.log`; its `TMPDIR`, `tmp/`; the Brain's store (M2). No sandbox keeps sessions out of it (Q18): doctor's sandbox check writes to it to tell | T6 | no |
| `~/.cache/ai-factory/<factory>/` | installation tokens, until five minutes before they expire | T4 | no |
| `~/Library/LaunchAgents/ai-factory-<factory>-host.plist`, or `~/.config/systemd/user/ai-factory-<factory>-host.service` | the host's unit. It runs `/bin/sh -c 'set -a; . host.env; set +a; exec <venv>/bin/omnigent host-service-entry --server <url>'`, since launchd's own `PATH` has no tmux (T0). `host-service-entry` is what `omnigent host enable` puts in its own unit: it runs the host without prompts, waits while another daemon serves the same host id, and exits 0 rather than 78 when the host can't sign in. So the plist's `KeepAlive {SuccessfulExit: false}` with `ThrottleInterval 10`, and systemd's `Restart=on-failure`, restart a host that crashed but leave stopped one that can't sign in. Both log to `host.log` | T6 | no |

## The retire plan

`aif retire --list --write` writes `.aif/retire.yaml`. In M3 the Architect
writes it instead. One entry per step of the
[checklist](operations.md#retiring-a-factory), with the repos' choices under
step 9:

```yaml
retire_version: 1
factory: acme
steps:
  installation: delete      # 2: uninstall the App
  principals: delete        # 3: the factory's principal and its secret
  omnigent: delete          # 6: automations, sessions (with delete_worktree), agents, projects
  machine: delete           # 7: the units, ~/.config/ai-factory/acme/, the factory HOME, the clone
  github: delete            # 8: factory labels, the ai-factory rulesets, the control issue
  repos:                    # 9: keep | archive | delete
    factory: keep
    monorepo: keep
  app:                      # 10
    action: by_hand
    who: an owner of the acme organisation
    link: https://github.com/organizations/acme/settings/apps/acme-factory/advanced
```

With `--keep identities`, `installation`, `principals` and `app` are `keep`,
and `machine` becomes
`{action: delete, keep: [app_key, databricks_file, host_config, owner_login]}`,
which keeps the files in the last column [above](#machine-paths).

- Each entry is `delete`, `keep` or `{action: by_hand, who, link}`. Only
  `machine` takes a list of what to keep, and only `repos` a choice per repo.
  `app` can't be `delete`: GitHub has no API for it.
- `--apply` refuses, before it asks, a plan that is missing or isn't valid
  YAML; one for another factory or another `retire_version`; an unknown key,
  action or choice; a by-hand step without who does it or the link; a `keep`
  that step 7 can't keep; and a missing entry for a step that has something
  to remove. It refuses to delete an adopted monorepo, and to archive or
  delete a repo the state doesn't record, since then it can't tell the repo is
  the factory's. Steps 4 and 5 get entries in M4.
- A name typed wrong, or none, cancels it: nothing changes, and it exits 1.
- Step 1 has no entry: `--apply` always stops the factory first (D11). In M3
  the Architect adds a `work` entry, with what to finish, hand over or drop.
- `--apply` carries out the steps in the checklist's order, credentials first.
  The state is saved after each step. Each step reads the live state again,
  so a re-run after a stop skips what is already gone. It ends with the
  by-hand steps, then what stays: the checklist's list, then what the plan
  keeps.
- Step 6 moves your sessions and automations filed in the factory's projects
  out of them, archived sessions too, before it deletes the projects: a
  deleted project's sessions show nowhere (S13). Nothing else of yours
  changes.
- Step 7 removes the factory's files in the [table above](#machine-paths) but
  what the plan keeps, then its directories once they are empty.
- Where the workspace shares its identities with the account, a principal
  removed from the workspace stays in the account (T0). What stays gives its
  id, for an account admin to run
  `databricks account service-principals delete <id>`.

`--list` prints a row for each thing a step would remove, and the open work:
the tracker's open issues by their state label, the open PRs on both repos,
and the factory's sessions in a turn. The Brain's notices, questions and
release gates come in M2, and it says so. `.aif/retire/inventory.json` holds
the same, with the factory host's and the principal's ids. Once one is gone,
the last inventory's id is kept, so a re-run still names what stays.
`--apply` writes the inventory again before it asks.

## `aif doctor`

The checks in [initializer.md](initializer.md#commands), less the Brain's and
the connections'. The setup checks run first; the factory's own run once
`apply` has created what they check. Each provider task adds its own.

| Check | Fails when | Task |
|---|---|---|
| Omnigent | the server can't be reached, is older than 0.24, or lacks `automations_enabled`, `inbox_items_available`, `session_orchestration` or `archive_worktree_cleanup` in `/v1/info`, at its top level or under `features`. Also when `accounts_enabled` is true: M1 supports login off only (T0), and the names on the server go unchecked | T2 |
| Your logins | `gh` has no login, or lacks a scope `apply` needs: `repo`, `read:org` and `workflow`. Warns when GitHub lists no scopes for the token, as for a fine-grained one. No Databricks profile of yours points at the workspace, or its token is refused | T2 |
| Names | the `factory.name` is registered to another repo; another factory on this machine, on the same server, uses the `project_prefix` or `omnigent.host`; any uses the Brain's port, or something listens on it. On the server: agents with the bundles' names, automations named `<factory>:…`, the four projects' names, or a connected host with the `omnigent.host`, that `.aif/state.json` doesn't record as the factory's own, by id. An offline host warns: a retired factory's stays listed | T2 |
| GitHub | you can't create the repos where the spec names them: you aren't a member of the org, or are invited but haven't accepted, or the owner is another user's account or no account at all. A repo by either name that isn't the factory's; a checkout whose origin is another repo; a monorepo to adopt that doesn't exist, or has no base branch. Warns when GitHub Free gives a private repo no rulesets, and when you aren't an admin of a repo, so `apply` will wait for one | T3 |
| Managed config | in `principal` mode, Claude Code's or Codex's org-managed config pins inference's route or login, turns bypass mode off, or can't be read. Bypass mode is off when Claude Code's `permissions.disableBypassPermissionsMode` is `disable`, or Codex's approval policy or sandbox allows less than `never` and `danger-full-access`. In `owner` mode these warn, and say what applies instead. Once the host check has read `host.env`, a pinned route's token helper also runs with it, as the host's sessions would, for up to 30 seconds: Claude Code's `apiKeyHelper` with `/bin/sh -c`, or the `auth` command and args of Codex's managed `model_provider`. It fails when the helper exits non-zero, prints nothing, isn't found or doesn't finish; what it prints is never shown. Other managed keys warn, by name: values are never shown. The sources are Claude Code's managed settings, their drop-ins and `managed-mcp.json`; Codex's `managed_config.toml` and `requirements.toml`; and on macOS, both harnesses' managed preferences | T2, T7 |
| Models | a model the spec names, in `inference.models` or as a role's or automation's `model`, isn't in the AI Gateway's list, `GET /ai-gateway/v1/models`. Warns when a model's `api_types` lacks the harness's route; the list isn't strict, so that doesn't fail (T0) | T2 |
| Tools | a tool is missing or too old: a harness the spec uses (Codex 0.146 or newer for `codex-native`), `git`, `gh`, the Databricks CLI, `tmux` 3.3 or newer, or a service manager (launchd, or `systemd --user` with lingering on). On Linux with `agents.sandbox: default`, `bwrap` too: without it no session starts its terminal, though the bundles declare no sandbox (S10d) | T2, T10 |
| The machine | never fails. Totals `max_concurrent` (with the automations) and `max_worktrees` across the machine's factories, and the memory they need: 0.5 GB a session and 0.5 GB a factory host ([operations.md](operations.md#where-to-run-it)). Warns when that's more than the machine's memory, or a container's limit, or when the memory can't be read. Recommends a Unix user per factory when two that share one have different owners | T2 |
| The App | it can't mint a token for the two repos by name, or its installation isn't `selected` with exactly those two. Also when the installation is suspended or has new permissions to accept, or when its key is missing or GitHub refuses it. It acts with the App's own key, not your login, and checks nothing until `apply` has recorded the App on this machine | T4 |
| The principal | its profile lacks a key or points at another workspace; the workspace refuses its secret or its tokens; SCIM `Me` isn't the principal, whose `Me` gives its application id as `userName`; or the principal lacks `workspace-consume`, which is read with your login. Warns `identity.warn_before` ahead of the secret's `expire_time`, as the state records it, or else as the principal's one active secret lists it. It signs in with the profile, not your login, and checks nothing until `apply` has written it | T5 |
| The factory host | its Omnigent config lacks its name, its host id or the provider as aif writes it; it isn't connected, or has never connected. A `host.env` setting isn't aif's, its `PATH` doesn't start with the shim's directory or lacks a tool, or its `TMPDIR` is missing; the shim isn't the factory's, or Codex's config doesn't set `allow_login_shell = false`. A `state.json` that names the workspace is in a dot-directory of its `HOME`, as per-user gateway setup leaves; `.claude`, `.codex`, `.config` and `.databricks` are the `HOME`'s own, and skipped. The provider's `auth_command`, run with `host.env`, gives no token, or one the workspace refuses, or one for anyone but the principal, or in `owner` mode you. Warns about plugins, hooks, MCP servers or skills in Claude Code's or Codex's config under its `HOME`, or in its `.agents/skills`; their own `CLAUDE.md` and `AGENTS.md` aren't checked. It checks nothing until `apply` has made the host | T6 |
| The sandbox | doctor uploads `<factory>-doctor`: the first enabled role's bundle, with no guardrails or timers, every tool group off, and `os_env: {sandbox: {type: none}}`, which the shell route needs. The factory's own bundles declare no sandbox either, and Omnigent confines only an agent that declares one. A session of it, `aif doctor: <factory>`, runs on the factory host in the clone, and a command runs there through the session's shell route, with no model turn: `pwd`, then a write to the factory's state directory. It fails when the command fails or times out, runs outside the clone, or can't write. It passes with `agents.sandbox: none`, and warns with `default`, whose sessions can reach whatever your user can (Q18). The shell is tried 3 times on `409`, `502` and `503`, while the session's runner starts. Doctor deletes the session and the agent after (T0), and warns when it can't. It is skipped unless the host check found the host connected. No role may be named `doctor` (rule 1) | T6, T7 |
| The services | the unit is missing, launchd hasn't loaded it or systemd doesn't enable it, or the host isn't running | T6 |

Each finding passes, warns or fails, with a fix for each failure and most
warnings. One that needs what failed is skipped: the models and the
principal's entitlement without your Databricks login, the factory's repos
without your `gh` login, and the names on the server when it can't be read. `--json`
prints each finding with its check, its result (`pass`, `warn`, `fail` or
`skip`), its message and its fix. Doctor names the keys of managed config,
never their values. It writes nothing but the sandbox check's agent and
session, which it deletes.

## Tests

| Test | Checks |
|---|---|
| Clients | each call against its fake; errors and logs carry no token; retries on `5xx`, on GitHub's secondary rate limit, and on a new principal's refused token requests (S10). A `DELETE` that gets `404` when tried again is done: the attempt before deleted it. A check of a secret made earlier retries only S10's `400`, so a wrong secret fails at once |
| Plan | a golden transcript for acme, and for a spec that adopts its monorepo: `plan`, each `--only` and `--json` against empty fakes, then `apply`, then the same plans once applied. The later rows. The sample [above](#commands) is checked against what `plan` prints |
| Apply | every provider, in order; a second apply changes nothing. Exit 3 at each wait on someone else: an install request, the principal, and its manager. Exit 1 when the App flow's wait runs out. Each re-run carries on where the last stopped. `--prune` deletes only what the spec dropped, and nothing is deleted without it |
| GitHub | the first commits and the adopt PR, with real git against the fake GitHub's bare repos; the monorepo's files for acme and for a spec that adopts one (golden files); the D6 warnings, the clashes, GitHub Free, and the waits for write access and for an admin |
| Isolation | two factories beside things of your own on the same fakes: a repo and an App in the factory's org, a principal, a host, agents, a project, an automation, sessions (one in a factory's project) and files. Neither factory's `apply`, `--prune` or `retire` changes anything but its own, or starts another's unit, and `retire` starts none. `retire` only moves your session out of the factory's project |
| Retire | for both samples: `--apply` takes the factory down to what stays, in the steps' order, and a re-run finds nothing to do; `--keep identities`, after which `apply` brings the factory back with no admin, org owner or browser step, as the same host. On solo, `--list`'s rows and open work, and that it writes only the inventory and the plan. The default plan, checked against the one [above](#the-retire-plan). On acme: what each `keep` leaves; the drain's wait and its interrupt, with your session left running; a re-run after a stop; the name, typed, wrong or `--confirm`ed. The refusals, and the flags |
| App | the manifest flow and the install page, with a test browser against the fake GitHub; the App's lines and key on the machine; the waits for an owner, a request to install and a wrong installation; the stops: a name taken, a key missing or refused, the wait running out |
| Databricks | the principal, its entitlement and its secret against the fake workspace, as an admin and as someone who isn't; the profile, `0600`, with the file's other profiles kept; the waits for an admin and for a manager; the profiles that get a new secret; a lost state; several principals by the name; retiring; doctor's check of the principal |
| Credential | git's credential protocol; the token cache; tokens minted for the two repos by name; the shim, run as a real script: it passes `gh auth token` through, skips itself on `PATH`, and exits 127 without a real `gh` |
| Host | `host.env`, the Omnigent config and the unit, for each mode and platform (golden files), and Omnigent's own readers of the config; each part, what restarts the host, and its id kept; the venv's sync; launchd's and systemd's commands, against a fake of each; the wait to come online; `owner` mode's login; what stops the plan; retiring, and what each `keep` leaves; doctor's checks of the host, the sandbox and the services |
| Doctor | each check's pass, warning, failure and skip, against the fakes, managed config files under a test root, and a test machine's platform, commands, memory and ports; the Omnigent and names checks against a real server too. No values from managed config in the output |
| Omnigent | the provider against the fake server: the agents and the tokens, the four projects and Plan's config, the paused automations, a saved workflow attached on the server taken off, a project deleted and made again, what stops the plan, pruning, retiring with your sessions and automations moved out of its projects first, and doctor's names check after an apply. The client's agents, projects and automations against the fake and against a real Omnigent 0.24 server the test starts, with `opentelemetry-api` below 1.46 (T0), so the fake answers as the real one does. A session's interrupt against the fake, and on the real server an unknown session's `404`. `pytest --omnigent` runs the real server's; CI always does, and a plain `pytest` skips them |
| Live | `pytest -m live`, never in CI: a test org or account, a workspace and an Omnigent server named by environment variables |

Fakes are in-memory servers behind httpx transports. They keep state, so a
test can apply, change the spec, and plan again (D12).

## Tasks

Each task is one PR, in this order. Sizes are relative. Each provider task
brings its delete code and its doctor checks. The real runs used three test
factories: `t2check` from T3, `t8check` from T8, and `t10check` on a Linux
host in T10. `t2check` was retired with its identities kept, and came back as
the same host. The other two were retired with the default plan, and each
left its host listed offline ([Risks](#risks)).

| # | Task | Size | Done when |
|---|---|---|---|
| T0 | Real-system checks (below), on throwaway resources deleted afterwards | M | the answers are in [spike-results.md](spike-results.md#m1-t0-the-app-the-principal-and-omnigent-for-apply) |
| T1 | Foundations: the clients and their fakes; the provider model; `aif plan` and `apply` with `--only`, the prompt and the exit codes, and no providers yet; `.aif/state.json`; the machine paths and `factory.json`; the spec's workspace field and rule 19; `check.yml`, `pyproject.toml` and `uv.lock` (D7); the `opentelemetry-api` cap, and a real Omnigent server in this repo's CI (D12) | M | `aif plan` runs against the fakes; the golden trees are rendered again; CI starts the server and reads `/v1/info` |
| T2 | `aif doctor`: the setup checks | M | `doctor`'s setup checks pass on this Mac in `owner` mode, and refuse `principal` mode, naming the managed config |
| T3 | GitHub: the two repos and their files, the two stacks, labels, rulesets, repo settings and the control issue | L | `aif apply --only github` creates the test factory's repos for real, and a second run is a no-op |
| T4 | The App: the manifest flow, the installation and its check; `aif credential github\|git`; the `gh` shim | M | the test factory's App is installed on exactly its two repos, and a push through `aif credential git` comes from its bot |
| T5 | The principal: create it, or wait for an admin; its entitlement and secret | M | `aif apply --only databricks` creates it, and a token from its profile is the principal's |
| T6 | The factory host: the venv, the clone and its git config, the factory `HOME`, `host.env`, the Omnigent config and its provider, the owner login, the unit | L | the test factory's host connects under launchd, comes back with the same host id after a restart, and doctor's host checks pass |
| T7 | Omnigent: the tokens, agents, projects with Plan's config, and paused automations | M | done-when item 4 holds |
| T8 | `apply` end to end: every provider in order, the waits and the re-run, `--prune`, the isolation tests | M | done-when items 2 and 3 hold on the test factories, and item 5 for `apply` and `--prune` |
| T9 | `aif retire --list [--write]` and `--apply`, and the minimal drain | M | done-when items 6 and 7 hold, and item 5 for `retire` |
| T10 | The done-when run, `principal` mode included, and the docs | M | the done-when list at the top holds; the docs match what was built |

**T0's checks.** All eight ran on 2026-12-04; the results are in
[spike-results.md](spike-results.md#m1-t0-the-app-the-principal-and-omnigent-for-apply).

| # | Check | If not | Result |
|---|---|---|---|
| 1 | **The App.** The manifest flow on an org and on a user account. Who can create the App, and who can install it on two repos: an org owner, an App manager, a repo admin. Whether the install page can preselect the two repos. Whether the App can uninstall itself with its own key (`DELETE /app/installations/{id}`) | `apply` opens the plain install page and checks the selection afterwards, as the docs say now; retire's step 2 asks a repo admin | The flow works on an org and on a user account. The install page preselects the two repos, and `setup_url` returns the installation's id. The App uninstalls itself. From GitHub's docs: an owner or App manager creates it, and an owner or an admin of both repos installs it. A `gh` login can't change an installation's repos |
| 2 | **The principal over REST.** As a workspace admin, and as a user who isn't one but is the principal's manager: create the principal and its entitlement, create and list its OAuth secrets with their expiry, delete them and the principal | the admin creates the secret in the workspace UI, and `apply` asks you to paste it, without echo | Works. The creator of a principal is its manager, and a manager creates, lists and deletes its secrets. Only an admin changes entitlements or removes the principal, and only an account admin deletes it from the account |
| 3 | **Models.** How to list the models the AI Gateway serves, so `doctor` can check `inference.models` | `doctor` checks only that a serving endpoint of each name exists | `GET /ai-gateway/v1/models`, which the principal can read too |
| 4 | **Omnigent in CI.** Whether an Omnigent server runs in a GitHub Actions job, and takes agents, projects and scheduled tasks with no host connected | the Omnigent tests run in the live suite only | Yes, in about 10 s, with `opentelemetry-api` held below 1.46 |
| 5 | **Projects.** `PATCH /v1/projects/{id}` with a new name and config, as step 13 needs | delete and re-create the project, moving its sessions and automations | Works. The config is replaced whole |
| 6 | **A terminal for doctor.** Starting a terminal on a host over REST, and ending it, without a model turn | `doctor` checks the sandbox's own tools instead (`bwrap` on Linux) | Works, through a session of an agent with an `os_env`, with no model turn |
| 7 | **The host as a service.** `omnigent host --server` under launchd, with `host.env`: it starts at login, restarts after a crash, and keeps its host id | a wrapper script that the unit runs | Only with the wrapper: launchd's `PATH` has no tmux. It restarts after a crash and keeps its host id |
| 8 | **Login on.** How a factory host signs in to a server with Omnigent login on, and which token `aif`'s REST calls use | M1 supports login off only, and `doctor` says so | Each host needs `omnigent login` with a password; REST calls use a token from `/auth/login`. So M1 supports login off only |

S13b already showed that a host restarted with the same config folder keeps
its host id. T6 checks it again under the service, and T9 after a retire.

## Decisions

Accepted on 2026-12-04, as proposed. T0 then changed D7, D10 and D12, and
their rows say how. ADR decisions 1–24 and M0's decisions 1–8 stand.

| # | Question | Decision | Alternatives |
|---|---|---|---|
| D1 | Which workspace does the factory live in? The spec doesn't say | A required `identity.databricks.workspace`, the workspace's URL. `apply` finds your own profile by it, and `--databricks-profile` picks one when several match | read it from a profile at apply time (then the spec doesn't say where the factory runs, and two machines can disagree); a top-level `databricks:` section |
| D2 | Can the two repos have different owners? | No: new rule 19. The App is private, and a private App installs only on its own account | a public App (anyone could install it, though it acts only where installed); an App per repo (two bots, two keys) |
| D3 | How does `aif` call GitHub, Databricks and Omnigent? | httpx against their REST APIs, with no SDKs. Your tokens come from `gh auth token` and from your Databricks profile through the Databricks CLI. `aif` mints the factory's own itself: the App's JWT with PyJWT and cryptography, installation tokens, and M2M tokens with the client-credentials grant | the Databricks SDK and a GitHub library (every auth type for free, but two large dependencies, and fakes must patch them instead of serving HTTP); the `gh` and `databricks` CLIs for every call (slow, and their output is harder to fake) |
| D4a | When do `aif credential` and the `gh` shim come? | M1, not M2. Step 11 writes them into the clone's git config and the host's `PATH`, the clone fetches through them, and done-when item 4 needs them | M2, as planned (then M1's host has no working GitHub identity) |
| D4b | Is the Brain in M1? | No, step 15 stays in M2. M1 writes what others need from it: the `mcp` and `control` tokens, and `factory.json` | the Brain's service in M1 without its MCP tools (a service with nothing to serve) |
| D4c | What does M1 do with M4's resources: deploy environments, connections, the staging and prod principals, the usage view, the gateway rate limit, the dev catalog grants and `deploy.yml`? | `plan` shows them as "later (M4)", and `apply` skips them. It doesn't refuse the spec | refuse specs that set them (then acme's example can't be applied); build the rate limit in M1 too, as a backstop before M2's canary |
| D5 | Should the factory repo's `check.yml` run `aif plan --detailed-exitcode`, as the docs say? | No. Actions can't reach a local Omnigent server or use your logins, so the plan can't run there | a plan of `--only github` with the App's token (puts the App's key in Actions) |
| D6 | How do the repos change after they are created? | `apply` pushes only the factory repo's first commit; after that, you change it by PR, and `apply` warns when the checkout has changes not committed, isn't at the repo's `main`, or has no origin or another one. The monorepo's files are written once, on create or in the adopt PR, and are the monorepo's after that | `apply` opens a PR whenever a rendered file differs (on the monorepo, it would fight the factory's own agents' edits) |
| D7 | How does the factory repo get `ai-factory`? It isn't on PyPI | Its `pyproject.toml` depends on `ai-factory==<version>`, with a `[tool.uv.sources]` git entry for the same commit. `aif` reads that entry from its install metadata, or, when it was installed from a checkout, from the checkout's `origin` and pushed `HEAD`. `--ai-factory-source` overrides both, and is needed when neither works. `check.yml` runs `uv run aif …`. **Changed by T0**: the factory repo commits a `uv.lock`, and `check.yml` and the host's venv sync from it with `--locked`. A fresh resolution of Omnigent 0.23 can pick a release that breaks its server, so each factory pins what it was tested with | publish `ai-factory` to PyPI first; `uvx --from git+https://…@<sha>` in `check.yml` (then nothing in the repo pins the version) |
| D8 | How careful is `apply`? | It shows the plan and asks once; `--yes` skips the question. Deletes happen only with `--prune`. Exit 3 means it stopped waiting on someone else. `retire --apply` has no `--yes`: you type the name, or pass `--confirm <name>` | no question, as `terraform apply -auto-approve`; a question per delete |
| D9 | How is each provider tested for real before the whole `apply` works? | `--only <provider>` on `plan` and `apply` | the live suite only (then the real systems are first met in T8) |
| D10 | What happens without the rights for a step? | A non-owner is made an App manager by an org owner, then runs the flow. A workspace admin creates the principal with its entitlement and makes you its manager, then `apply` creates the secret (T0 confirms a manager can). Either way `apply` prints the request and exits 3. **Changed by T0**: an App manager can create the App, but installing it needs an owner or an admin of both repos. `apply` creates the repos as you, which makes you their admin, so you can install it too, unless the org limits installs to owners. An adopted monorepo may need its admin. As proposed, a manager can create the secret | the admin runs `aif apply --only app` or `--only databricks` (then the key or secret is made on their machine) |
| D11 | How does M1's `retire` stop the factory without the Brain? | A minimal drain: pause the automations, then wait until no factory session is running, as `aif drain` will. After 10 minutes, it interrupts those still running | refuse to retire while a factory session runs (no way out for a stuck session) |
| D12 | How are the providers tested? | In-memory fakes; a real Omnigent server in CI; an opt-in live suite. **Changed by T0**: the server runs in Actions, with `opentelemetry-api` held below 1.46 | a recorded-response library (brittle across API changes); live tests only |
| D13 | What does the factory host run? | A venv of its own per factory, with the pinned `ai-factory` and so its Omnigent. `apply` syncs it from the factory repo's `uv.lock` (D7); git's helper and the provider's `auth_command` run from it too | the factory repo checkout's `.venv` (changes under the host when you switch branches); the Omnigent on `PATH` (upgrades on its own) |

D1 and D2 are recorded in [factory-spec.md](factory-spec.md#sections), whose
annotated example gains the workspace in T1, with the schema. D4a to D4c are
in initializer.md's [milestones](initializer.md#milestones), and D5 and D7 in
its [factory repo layout](initializer.md#org-factory). Q3 is decided in
[open-questions.md](open-questions.md#open-questions).

## Risks

- **Browser steps.** The manifest flow, the install page, fixing an
  installation's repos and the `owner` login need a person. The fakes cover
  the code around them; the real flows run in the live runs only.
- **Inference can't run on this Mac.** Its org-managed config wins over the
  factory host's own config, so `principal` mode can't run. Nor can `owner`
  mode: under the factory host's own `HOME`, the managed token helpers exit 1
  (T7; Codex's got `401` in spike S10c), so no turn runs. So done-when item 8
  needs a Linux host with `systemd --user` and no managed config, and item 4's
  turns run there too. S10d's container had no service manager. T10's ran
  systemd as its first process, so the factory host ran under
  `systemd --user`, as on a VM.
- **Rulesets on private repos need a paid plan.** On GitHub Free, `apply`
  warns and skips them, and `doctor` says so. GitHub shows an org's plan only
  to its owners, so for anyone else `apply` learns it when the rulesets API
  refuses.
- **A lock from a mirror.** `uv lock` resolves from your default index, which
  may be a mirror of PyPI that Actions can't reach. `apply` rewrites such a
  lock to name PyPI and its files, whose hashes stay the same. A lock from any
  other index, or from a mirror that doesn't keep PyPI's file paths, fails,
  and `apply` removes it.
- **Each new host stays listed offline.** Omnigent 0.24 can't delete one.
  Keeping the host's config folder across retires, and reusing the same
  test factories, keep the count down.
- **Omnigent internals.** The host's config format and
  `omnigent.inner.databricks_token` aren't public APIs. The pin and the host
  tests contain them, as for rule 13.
- **A new principal's first minutes.** In S10 its token requests failed about
  half the time at first. M1's T0, in another workspace, didn't see it.
  `plan`, `apply` and `doctor` still retry before they fail.
- **Fresh resolutions.** Omnigent's own requirements let a fresh install
  pick a release that breaks its server, as `opentelemetry-api` 1.46 did with
  0.23. 0.24 resolves the same FastAPI, so the cap stays. It holds that one
  back, and the factory repo's `uv.lock` the rest. This
  repo commits no lock, so its CI resolves fresh and meets the next break
  first.
- **Omnigent login on.** M1 refuses it. A host signs in with a password, and
  `omnigent.token_env` has no long-lived token to name: `/auth/login` gives one
  for 8 hours. A later milestone decides how a factory signs in.
- **The `mcp` token sits in Omnigent's copy of each bundle**, as
  [brain.md](brain.md#credentials) says. Rotating it means uploading the
  agents again.
- **Secrets.** `aif` never prints a token or key. The clients redact them
  from errors, and the files that hold them are `0600`.
