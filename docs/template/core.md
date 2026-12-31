# The core (template-core)

<!-- managed by template-core: updated with the template; put your own notes elsewhere in docs/. -->

Every repo from template-core has the core; each other layer (a stack such as python or web, a
service such as db) adds its own directory, make file and doc ([README.md](README.md) lists the
ones this repo has).

## What it is

| Area or file | What it holds |
| --- | --- |
| `Makefile`, `make/` | the composite targets and the bridge that runs every target in the devcontainer |
| `project.mk` | this project's own targets, and the [settings and secrets](#passing-a-setting-or-a-secret) they get from the host (yours) |
| `.devcontainer/`, `compose.yaml` | the dev image and this checkout's compose project |
| `.github/` | CI (`core.yml` and one caller per layer), rulesets, repository settings |
| `tools/dev.py` | the host bootstrap (`make` on the host calls it) |
| `.vscode/settings.json`, `tools/editor.py` | the environment VS Code uses for each uv project ([below](#vs-code-on-the-host-and-in-the-devcontainer)) |
| `tools/protect_venv.py` | protects shared package files after setup |
| `REPO.md`, `*/PURPOSE.md` | the self-describing docs and their generated index |
| `docs/`, `data/`, `logs/` | your docs (bar `docs/template/`), local data, session output |

## Targets

The composites run the core's part and then every layer's: each layer's make file adds its own to
them, so the same command works in every repo.

| Target | Does |
| --- | --- |
| `make setup` | every layer's dependencies and the git hooks (the devcontainer runs it) |
| `make check` | the gate: everything CI checks |
| `make lint`, `make test`, `make fix` | each part of the gate, or the autofixes, over every layer |
| `make audit`, `make upgrade` | known vulnerabilities; dependency upgrades inside the cooldown |
| `make run` | any other command, in the devcontainer ([below](#running-a-command-of-your-own)) |
| `make up`, `make down`, `make clean`, `make urls` | this checkout's containers, and the dev servers' addresses (`make up` first: `urls` starts nothing); [idle stacks stop](#when-nobody-uses-it-the-stack-stops-itself) |
| `make editor`, `make editor-check` | VS Code's environments on the host; the versions it has in the devcontainer ([below](#vs-code-on-the-host-and-in-the-devcontainer)) |
| `make update`, `make drift`, `make regenerate` | take a template release; are we behind; re-apply the answers |
| `make add-stack`, `make remove-stack` | add or remove a layer (`STACK=python`) |
| `make template-why`, `make friction` | whose is this file; report a template problem |
| `make docs-index` | refresh REPO.md's index and required-checks table |
| `make repo-check`, `make repo-apply` | compare or apply `.github/`'s repository settings |

Run `make fix` before `make check`. The gate's hooks are the commit's, and some of them fix what they
find (Ruff, trailing whitespace; Prettier only reports). A hook that fixes a file fails the run,
which stops there and names the file: look at the change, then run it again. A commit does the same
(prek says `files were modified by this hook`): `git add` the fixed files and commit again. CI
fails too, and there the fix goes in a new commit.

In every layer the template owns, `make lint`, and so `make check`, takes every file git doesn't
ignore, the ones you have not added yet too: no `git add` first. It never writes to git's index. A
hook that changes a new file fails and names it. In a layer of your own, lint with
`python3 make/prek_lint.py <directory>/`; `prek run --all-files` there takes tracked files only, and `make lint` warns while the layer has new
ones. Files that only your own global gitignore covers count as new, since the devcontainer
doesn't see it: list them in `.gitignore`. Two checks look at staged files only, so for a new file
they first run at the commit: its size, and gitleaks' search for secrets. The git hooks take the
files being committed. A hook that reads the whole tree (typos, the import rules, the type
checkers) sees new files as well.

**Git hooks are a convenience, not the gate** (D228). A commit runs the quick checks, about 2 s
(Pyrefly is in, `tsc` is left out: `make check` and CI run it). A push runs no hook
and starts no container; to push is not to have run the gate, CI decides. A commit whose hooks take over
5 s says so and shows how to see each hook's time (`python3 tools/dev.py run prek run --verbose`): move a slow
check to `make check`. A project's own hook with `stages: [pre-push]` does not run on a push; `make
lint`, so `make check` and CI, runs it.

The first `make` with a new dev image pin needs the network: `tools/dev.py` checks that the pinned
devkit-core commit is its release tag's, and stops if it isn't. It remembers a proven pin in
`~/.cache/template-core/devkit-verified`, for every checkout on the machine. `make down` and
`make clean` always work.

### Running a command of your own

`make run ARGS="python -c 'print(1)'"` runs a command line in the devcontainer, from the repo's root,
on the host and in the devcontainer alike. Its stdin, stdout and stderr are the command's, and so is
your terminal if there is one.

- **Scratch scripts go in `logs/`**: git ignores it, so the hooks and the layers' linters, type
  checkers and coverage leave it alone. `make run ARGS="python logs/bench.py"`.
- **Python:** `python` and every tool of the stack are its venv's, and the package is importable.
- **Web:** a tool is `make run ARGS="pnpm --dir web exec tsc --version"`. Node looks for packages from
  the script's own directory, so hand a script in `logs/` to it on stdin, in `web/`:
  `make run ARGS="cd web && node --input-type=module < ../logs/x.mjs"` (`module-typescript` for a
  `.ts`).
- **Quoting:** your shell reads the line first, and takes `ARGS="..."` as it would any argument. The
  devcontainer's bash then reads what is in ARGS, once: pipes, `&&`, quotes and `$` work there, and
  make changes nothing. So in `ARGS='echo "$HOME"'` it is the devcontainer's `$HOME`, in
  `ARGS="echo $HOME"` the host's. It is one line; put more in a script. As in every recipe, an unset
  variable or a failure anywhere in a pipe fails the command (`bash -euo pipefail`).
- **Exit status:** 0 if the command succeeded. make itself exits with 2 for any failure, and prints the
  command's own status first (`Error 3`).

A `run` target of your own in `project.mk` replaces it.

### Passing a setting or a secret

On the host, a target that runs in the devcontainer sees nothing of your shell's environment, bar git's
own variables in a hook. A variable you set for it is dropped without a word: `make` can't tell which
of your shell's were meant. What does get there is declared in `project.mk`, outside its `ifeq`, and
arrives as an environment variable. The prod image that `make smoke` starts gets none of it: a python
app's made-up settings for that are in `python/smoke.toml` (`docs/template/python.md`).

**A setting:** add its name to `FORWARD_ENV`.

```make
FORWARD_ENV += E2E_PORT EXAMPLE_TOKENS
```

Then `E2E_PORT=4173 make <target>` works, and so does `make <target> E2E_PORT=4173`. The first arrives
exactly as you set it, also when it is empty, has several lines or is JSON; in the second make reads a
`$`, so write it `$$`. A name that isn't set stays unset. In a makefile, give a default with
`E2E_PORT ?= 3000`, since `:=` wins over the environment. The names that the devcontainer sets itself
(`PATH`, `HOME`, `IN_DEVCONTAINER`, ...) are refused; others that change how tools run, such as
`NODE_OPTIONS`, are yours to name. The variables of the template's own targets (`ARGS`, `NAME`,
`VERSION`, ...) are always passed on, so they don't go in the list.

**A secret:** name it, say where 1Password keeps it (in its app: Copy Secret Reference), and say which
target needs it.

```make
SECRET_EXAMPLE_API_KEY := op://<vault>/<item>/<field>
SECRETS_FOR_sync := EXAMPLE_API_KEY
```

`make sync` on the host then asks 1Password's CLI (`op`) for it, which may ask you, and the target has
`EXAMPLE_API_KEY` in its environment for that run. No other target gets it or makes 1Password ask. The
reference is committed: if its names say too much, 1Password takes their IDs as well. It needs the ID
for a name with anything but letters, digits, `-`, `_`, `.` and spaces, and make would change a `$` or a
`#`. A target that runs `sync` needs a line of its own (`SECRETS_FOR_all := $(SECRETS_FOR_sync)`).

- **It isn't written anywhere:** not to a file, `.env`, an argument, `docker inspect` or make's output.
  While the target runs, every process it starts has it, and other processes of the same user in the
  devcontainer, root and whoever controls Docker can read it there.
- **Let the program read it from its environment.** `--key=$(EXAMPLE_API_KEY)` in a recipe puts
  it in the output and the process list, and `make -p`, `env` or `set -x` in a recipe print it.
- **Never** put the value in `project.mk`, in `FORWARD_ENV` (arguments, which `ps` shows), in `.env` or
  on make's command line (your shell's history).
- **CI** doesn't ask 1Password, and the template's own jobs pass on none of yours: keep a target that
  needs a secret out of `make check`. In a workflow of your own, give the job's secret to
  workflows-python's `devcontainer-run` action, as a `NAME=value` line in its `env`. Name the action
  by its commit with the release as the comment, as `make lint` asks of every action.
- **A variable that is already set** on the host is used instead of 1Password's, and `make` says so.
- **When it can't be had,** the target doesn't start, and `make` says why: no `op`, not signed in, a
  wrong reference, an empty field, no answer within a minute, `IS_HEADLESS_HOOK=1` (it can't wait for
  you), or a `make` typed inside the devcontainer, which has no `op`.

### An end-to-end check of your own

A check that a pull request has to pass, beside the template's own, is a target in `project.mk` that
`SMOKE_CHECKS` names:

```make
SMOKE_CHECKS += e2e

ifeq ($(IN_DEVCONTAINER),1)
.PHONY: e2e
e2e: ## the end-to-end tests
	python3 tools/e2e.py
endif
```

It then runs in a CI job that is already required, and in the same `make` target on the host. In a repo
with a python app that is `make smoke`, after the app's own check (beside it with `make -j`). Any other
repo has no smoke job, so it runs in `make check-core`, and so in `make check`. If it fails, the job
fails. It runs beside the template's own check, not instead of it, and a name that isn't a target is an
error. The template's jobs pass on no secrets.

### Stopping a command

Ctrl-C, `kill`, `timeout` or a closed terminal ends a `make <target>` on the host and what it runs in
the devcontainer, with everything that started: a server's reloader and workers, a test run's
workers. They get the same signal, have 10 seconds to end, and are then killed; `make` returns after
that. Other commands in the same devcontainer aren't touched. A git hook works the same way, so a
commit you interrupt is refused and its checks stop.

`kill -9` can't be noticed, so it leaves the command running in the devcontainer. A program that both
detaches itself and clears its environment isn't found either. When Docker doesn't answer, or a
process can't be ended (one of root's, say), `make` says so. `make down` stops what is left.

### When Docker doesn't answer

A `make <target>` on the host or a commit first asks Docker about the devcontainer. If an
answer takes over 10 seconds, a line on stderr says so; after 60 seconds the command stops with an
error. Check whether `docker ps` hangs too. If it does, Docker has to be restarted, which stops every
project's containers. If you are an agent, ask the user to do that instead of trying again.

A slow step, such as the first image build, has no limit. While the devcontainer starts, `make` asks
Docker the same question once a minute and prints a line. If there is no answer after a minute it asks
a second time, and if neither question has one a minute later, it stops the step. Once your command
has begun in the devcontainer it is never stopped for this, as it may work all the same: a line now
and then says that Docker doesn't answer, and Ctrl-C ends the wait.

### `IS_HEADLESS_HOOK=1`: fail instead of waiting

On the host, `make` starts the devcontainer when it isn't running, and builds its image when that is
missing or out of date, which can take minutes. A caller that can't wait, such as a Claude Code hook,
sets `IS_HEADLESS_HOOK=1` in the environment. Every target that runs in the devcontainer, and
`make up`, then fails within a few seconds unless the devcontainer is up and current. It builds,
pulls, creates and starts nothing, a stopped container included, and prints one line with the reason
and the command for you to run (usually `make up`). When the devcontainer is ready, the target runs
as always, however long it takes, so give the hook a timeout too. `make bootstrap`, which sets a new
repo up, isn't covered: it can write before it stops.

The git hooks are gates: with the variable set and no devcontainer ready, a commit is
refused, never let through unchecked.

The template ships no Claude Code hook that formats before a commit: git's pre-commit hook already
runs the formatters, on what is being committed. If you want one for yourself, put this in
`.claude/settings.local.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "if": "Bash(git commit *)",
            "command": "IS_HEADLESS_HOOK=1 make -C \"$CLAUDE_PROJECT_DIR\" fix >&2 || true",
            "timeout": 60
          }
        ]
      }
    ]
  }
}
```

Keep the `|| true`: a failed `make` exits with 2, which tells Claude Code to block the call. It
changes files on disk, not what is already staged.

`make` alone lists every target, each layer's included. [lifecycles.md](lifecycles.md) maps each
lifecycle to its target and skill.

## When nobody uses it: the stack stops itself

A stack that nobody has used for 60 minutes, unless set otherwise, stops itself. Its containers and
volumes stay, so the next `make` starts it again with the data in place.

These count as use:

- a command run through `make`, or by the MCP bridge
- `make serve`, for as long as it runs
- an editor's server, a shell opened with `docker exec`, or an exec in another service
- a one-off container of the project
- an open MCP bridge connection, for as long as its client keeps it open, even after the app has
  ended (https://github.com/Richard-Lynch/template-core/issues/586 will end it by itself)

These do not:

- a browser on the web dev server alone

`docker compose top dev` lists the processes in the container; the ones that keep it up are in a
session of their own.

Set the time in whole minutes, in one of two places. `make update ARGS="-d idle_stop_minutes=120"`
sets it for the project. `git config --global template-core.idleStopMinutes 120` sets it on this
machine for every repo, and wins over the project; leave out `--global` for this clone and its
worktrees. A value of `0` never stops the stack. A change takes effect at the next `make`, in the
running container. A value that is not a whole number from 0 to 999999 is refused, and the error
names the setting and where it is set.

If Docker refuses to stop a service, or can't be asked, three times in a row, `dev` ends alone and
its log says so; the other services may still run until the next `make` or `make down`.

A command that arrives just as the stack stops is refused with a message. It did not run: run it
again. A git hook that is refused stops the commit; nothing passes unchecked. A headless
caller, such as a hook run by an agent, is told that the devcontainer is not running. Run
`make up`, which counts as use.

## Make targets Claude Code must ask about

`.claude/settings.json` lets Claude Code run every `make` target without asking. If some of yours
change things outside the repo (a deploy, an organisation's settings, secrets), name them:

```sh
make update ARGS="-d ask_targets=[deploy,org-apply]"
```

The answer is kept in `.copier-answers.yml`; to change it, give the whole list again (`[]` for none).
Each name becomes [`permissions.ask` rules](https://code.claude.com/docs/en/permissions), which win over
the `make:*` that allows the rest. They catch `make deploy`, `make deploy ARGS=...` and the name
anywhere after `make` (`make check deploy`, `make -C dir deploy`), after `&&` or an `A=b` in front too.
Claude Code then asks in every mode, auto mode included; where nobody can answer, the call is refused.

The rules read the command's text, so they are a prompt for the usual forms and no security boundary.
They don't catch:

- another target that runs the named one: name that one too;
- a name that isn't written out as it is: `make "deploy"`, `make $TARGET`;
- make started by something else: `sh -c "make deploy"`, `uv run make deploy`, `/usr/bin/make deploy`,
  a script;
- the command that the recipe runs.

They also ask when the name is only a word in an argument (`make test ARGS="-k deploy -x"`). What must
never happen by mistake needs a guard of its own: a credential that isn't there, or a CI environment.

## VS Code, on the host and in the devcontainer

`.vscode/settings.json` gives each uv project (`python/`, `ansible/`, or your own `ansible_project`)
the interpreter `<project>/.venv/bin/python`. The path is the same on the host and in the
devcontainer, in the first checkout and in every worktree; the environment there is each one's own:

| Where VS Code runs | What `<project>/.venv` is | Made by |
| --- | --- | --- |
| "Reopen in Container" | this checkout's environment in the shared volume, mounted over the directory | `make setup`, when the devcontainer is made |
| the host | a venv in this checkout, on the Python of `<project>/.python-version` | `make editor` (needs uv), again after a change of `uv.lock` |

- `make editor` on the host and `make editor-check` in the devcontainer print, for each project, the
  interpreter and the versions of Python, ansible-core, ansible-lint, Ruff and Pyrefly in it, and the
  configuration file Ansible uses. They fail when an environment is missing, is not what `uv.lock`
  says (a package is gone, say) or belongs to another checkout, and when Ansible does not use the
  project's own `ansible.cfg`. `make setup` ends with the same check. None needs credentials.
- The host's environments are for the editor alone: `make <target>` still runs in the devcontainer.
- On the host, install the extensions that `.devcontainer/devcontainer.json` lists.
- VS Code keeps an interpreter that you once chose by hand for a folder: "Python: Clear Workspace
  Interpreter Setting" returns to the project's.
- **An Ansible project of your own** (no `python` or `ansible` stack): `make update
  ARGS="-d ansible_project=ansible"` names its directory. It needs a `pyproject.toml` and a
  `uv.lock`; `make setup` then installs it, and in the devcontainer it is also `/opt/venv`.
- The `deploy` stack has no such environment: `make play` refuses untracked Python in `deploy/`.
- `.vscode/settings.json` is yours to add to, comments included: an update merges the template's
  changes into it. If your repo had the file before the template did, that update leaves a conflict in
  it: keep both sides' settings.
- An environment is never shared: the check and `make editor` refuse a `.venv` that is a link, or
  whose programs are another checkout's (a copied checkout's, say), and change nothing there.

### Shared Python package files

Docker Engine 26 or newer is needed for volume subpaths. The external `uv-shared` volume holds
uv's cache at `/uv/cache` and each checkout's own environments under `/uv/envs/<checkout id>/`.
A second checkout installs its own environment, but identical package files are hard-linked to the
cache, saving disk space. The first checkout after this change downloads packages once again.
`make clean` removes only this checkout's environments, after its containers stop; the shared cache
and other checkouts remain. `uv cache clean` removes cached links without breaking environments.

`make setup` makes shared package files read-only so an in-place edit cannot change another
checkout: an in-place edit fails with "Permission denied". To debug a file in a directory you own,
copy and replace it (`cp x y && mv y x`), then run `chmod u+w x` to make the copy writable.
It is this checkout's own until the next reinstall. Run `make setup` again after installing packages
to protect new shared files.
Metadata remains writable for uv. Root can still edit these files, so avoid editing them as root.

When the interpreter of `python/` or `ansible/` changes, `make setup` fails once and works the
second time.

The previous external `uv-cache` volume can be removed once every checkout has updated and no older
checkout needs it; Docker refuses to remove it while a container uses it.

### Check it in VS Code by hand

No test opens VS Code, so what it shows is for a person to confirm: after an update that changes any
of this, or when an editor disagrees with `make check`. Take a fresh checkout and a second worktree of
it (`git worktree add .claude/worktrees/second`), and do this in each of the two:

1. On the host, run `make editor` and note the versions it prints. Open the checkout's folder in VS
   Code, with the extensions of `.devcontainer/devcontainer.json` installed.
2. Open a Python file of each project. The status bar shows that project's `.venv`, in this checkout,
   and the Python version you noted.
3. **Go to definition:** F12 on an import of the project's own code (`ansible_collections...` in a
   collection) and on one of a dependency. Each opens the file itself, the second one in this
   checkout's `.venv`.
4. **Diagnostics:** the Problems panel has nothing for these files. Misspell an import: it is
   underlined and listed. Undo it: the panel is empty again.
5. Run "Dev Containers: Reopen in Container" and repeat steps 2 to 4, with the versions that
   `make editor-check` prints in the container's terminal.
6. **A missing dependency:** in that terminal, `uv pip uninstall --python <project>/.venv/bin/python
   <package>`. `make editor-check` fails and names the package; `make setup` puts it back. On the host
   it is `python3 tools/editor.py check` that fails and `make editor` that puts it back.

## A second devcontainer

`make` and the git hooks use the devcontainer of `.devcontainer/devcontainer.json`, and take no other one
of the same folder for it. But don't put a second one in `.devcontainer/<name>/`: `.env` sets
`COMPOSE_PROJECT_NAME` for this checkout, and the devcontainer CLI prefers that to a compose file's own
`name:`. The second one joins this checkout's compose project, and `make down` or `make clean` removes it.

Give it a folder of its own, with a compose file there that has its own `name:`, and includes the root
one if it needs those services:

```text
<name>/.devcontainer/devcontainer.json   "dockerComposeFile": ["../compose.yaml"]
<name>/compose.yaml                      name: <repo>-<name>
                                         include: [../compose.yaml]
```

Start it with `devcontainer up --workspace-folder <name>`. Both then run side by side.

## What git ignores

The root `.gitignore` gives the reason for each rule; a stack ignores its own build output in
`<stack>/.gitignore`. Your own rules go at the end of either: an update keeps them, and the last
match wins, so `!.env.shared` there commits a file that `.env.*` hides. A file git already tracks
stays tracked. `*.rej` is never ignored, so that `make lint` and the commit fail while an update's
rejections are unresolved.

## The secret scan

gitleaks looks for secrets in what you commit (the hook) and in every commit (`make check-core`), with
its own rules. The template exempts nothing. Two files at the repo's root are yours to add, and the
template never writes them:

- **For a single finding that is no secret:** put its fingerprint in `.gitleaksignore`, one a line
  (`gitleaks git --redact --verbose` in the devcontainer prints it).
- **For a data file full of them:** exempt their shape, in that file only, in `.gitleaks.toml`. For
  example, gitleaks takes a citation id such as `author1995-some-measurement` for an API key when its
  field is called `key`:

```toml
[extend]
useDefault = true

[[allowlists]]
description = "Citation ids, such as author1995-some-measurement"
targetRules = ["generic-api-key"]
condition = "AND"
paths = ['''^path/to/citations\.json$''']
regexTarget = "secret"
regexes = ['''^[a-z]+(19|20)[0-9]{2}(-[a-z0-9]{1,12})+$''']
```

Change the path and the shape, and keep the rest. Without `useDefault` gitleaks has no rules. Without
`condition = "AND"` the path or the shape is enough by itself. Without `targetRules` it applies to every
rule. Anchor both patterns with `^` and `$`; the path is from the repo's root.

**What it misses:** a real secret in a listed file whose whole value has that shape: a passphrase of a
word with a year and more lowercase words, or a UUID or another hyphenated token after a word with a year
(`prod2024-` and a UUID). So list only files that hold no secrets, and keep the shape narrow: the limit of
12 here is what still catches a long random token without hyphens after a citation id.

## Renovate rules of your own

`renovate.json5` is the template's: never edit it. Rules of your own go in a `renovate.json` at the
repo's root, which the template never writes. Renovate reads only the first config file it finds, and
`renovate.json` comes before `renovate.json5`, so yours extends the template's by the repo's own name:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["github><owner>/<repo>:renovate.json5"],
  "packageRules": [
    {
      "description": "No update of a package merges itself unless a rule below says so.",
      "matchPackageNames": ["/.*/"],
      "automerge": false
    },
    {
      "description": "GitHub's own actions: a patch at least 5 days old merges itself on green checks.",
      "matchManagers": ["github-actions"],
      "matchPackageNames": ["actions/**"],
      "matchUpdateTypes": ["patch"],
      "minimumReleaseAge": "5 days",
      "automerge": true
    }
  ]
}
```

- Your `packageRules` come after the shared preset's and the template's, and a later rule wins, so
  yours win over both. The two above are an example: write what your repo needs.
- **Adding the file to a repo that Renovate already runs on?** Renovate can remember which config
  file it used, and go on with `renovate.json5` for as long as that exists. After the merge, look at
  "Repository config" in the next job's log: until its `fileName` is `renovate.json`, your rules are
  not in force. A repo whose `renovate.json` Renovate already used is not affected.
- Keep the `extends` line. Without it nothing of the template's applies: Renovate opens PRs against
  template-owned files, and template releases stop arriving.
- Leave `ignorePaths` out: a list of yours replaces the template's instead of adding to it.

## Files without an ownership header

Every other file the template writes here says in its first lines whose it is: `managed by
template-core` (owned: an update changes it) or `Seeded by template-core` (yours: an update leaves it
alone). These can't say it themselves. `make template-why FILE=<path>` says the same of any file.

A file seeded before it had a header stays as it is, since an update leaves it alone, and `make
template-why` then calls it owned. Add the line `Seeded by template-core: yours.` as a comment at its
top to set that right.

| Files | Owner | Why there is no header |
| --- | --- | --- |
| `.claude/settings.json` | owned | JSON has no comments |
| `.github/repo-settings.json`, `.github/rulesets/*.json` | owned | JSON has no comments |
| `.devcontainer/devcontainer-lock.json` | owned | a lock file, in the devcontainer CLI's own format |
| `.copier-answers.yml` | owned | copier writes it, with a header of its own |
