# Workflow and recovery

## Before a run

Follow the [installation instructions](../README.md#install-and-run).
The target checkout needs an existing commit and an attached branch, with no
staged, unstaged, untracked, or submodule changes. Check it with
`git status --short --branch --untracked-files=all --ignore-submodules=none`.

A run also requires:

- Git and GitHub CLI (`gh`), authenticated with permission to read native child
  issues and dependencies, assign issues, comment, and close issues. Check the
  session with `gh auth status`; a valid session does not guarantee repository
  write permission.
- OpenCode V2, with authentication and an available model.
- The external skill named `implement`. It is not bundled, installed, or
  configured by Implement Loop. OpenCode discovers personal skills in
  `~/.agents/skills/implement/SKILL.md`, `~/.claude/skills/implement/SKILL.md`,
  and `~/.config/opencode/skills/implement/SKILL.md`, and project skills in
  `.agents/skills/implement/SKILL.md`, `.claude/skills/implement/SKILL.md`, and
  `.opencode/skills/implement/SKILL.md`.

The runner does not install or configure these tools. A command being on `PATH`
does not confirm authentication, model access, or successful skill loading.

## Run a spec

Run from the target checkout:

```bash
implement-loop 123 --max-iterations 3
```

`123` is the parent issue number. Omit `--max-iterations` to use the default
limit of ten [Attempts](../GLOSSARY.md#language). The limit caps OpenCode
invocations and does not retry failed work. See
[configuration](configuration.md) to choose the root OpenCode model and variant.

The Loop considers native direct sub-issues in GitHub's returned order under
the open parent spec. All children must belong to the same repository. To
qualify, a ticket must be open, have no open blockers in GitHub's native issue
dependencies, be unassigned, and carry the `ready-for-agent` label. After each
confirmed closure the Loop refreshes the queue. It stops normally when no
ticket qualifies or the Attempt limit is reached, even if some children are
still open.

## Permissions, commits, and closure

Use only trusted repositories, issue content, and skills. The Loop runs
OpenCode unattended in automatic mode with OpenCode's configured permissions;
Implement Loop is not a sandbox and does not enforce a filesystem or network
boundary. The agent's scope is the selected ticket; the parent and issue
discussion provide requirements context.

The Loop assigns the ticket to the authenticated GitHub user and launches
OpenCode only after the assignment response confirms that user is the sole
assignee. It supplies a private reporting command outside the checkout, bound
to the current Attempt. The Attempt prompt and the command's `--help` provide
the submission syntax. If the prompt is lost, the active OpenCode invocation
can find the command in `IMPLEMENT_LOOP_REPORT_COMMAND`.

The agent reports completion after implementation, required review and
validation, any delegated work, and any needed local commit are complete. A
blocked report records why the agent could not complete the ticket. Identical
repeats are harmless; conflicting sequential reports prevent automatic
closure. See [report recovery](#blocked-or-conflicting-report) for what those
outcomes leave behind.

Reporting alone does not close the issue. Automatic closure requires a
successful OpenCode exit, persisted output and valid Agent attestation, the
original branch and a clean checkout, and HEAD unchanged or at a descendant
of the starting commit. Already-committed work can qualify; the completion
comment says when the Attempt made no new commit.

Before finalizing, the Loop checks that the ticket is still open and
exclusively assigned to the authenticated user. It does not recheck selection
rules such as blockers or the readiness label during an Attempt. The Loop
posts a completion comment and confirms closure from GitHub's write response.
Commits stay local; the operator handles pushing and pull requests. The
attestation and checks are not independent proof of correctness or human
approval.

## Troubleshoot missing output

The live transcript summarizes tool output. A `Running in background` line
means the tool call returned while delegated work is still running; waiting
messages show some of the pending jobs. For details missing from the
transcript, inspect the raw OpenCode output in the ticket's private `agent.log`.
A log-write error can leave it incomplete. See
[record location and privacy](configuration.md#record-location-and-privacy).

## Recovery

Failures do not automatically retry, roll back, stash, reset, resume, unassign,
or repair partial GitHub writes. Existing checkout changes, commits, and issue
assignments remain in place. Inspect them and resolve partial work deliberately
before rerunning.

### Interrupted or failed run

Start with the error and any printed run/ticket record paths. Check the checkout
and live issue, then inspect the records that exist:

```bash
TICKET=456
git status --short --branch
git log -5 --oneline
gh issue view "$TICKET" --comments
```

Use any printed record paths, even if your XDG state directory has changed.
Otherwise see [record location and privacy](configuration.md#record-location-and-privacy).
Ticket records can exist before OpenCode starts. Inspect the files that exist:

- `context.json` and `prompt.txt`: the selected requirements and the instructions
  supplied for that Attempt.
- `agent.log`: raw OpenCode output.
- `completion-result.json`: the submitted handoff, if any.
- `outcome.json`: process status, the Loop's report decision, final checks,
  commit, and closure status.

Before rerunning after an interruption, verify that the wrapper, OpenCode,
delegated agents, and any other background work have stopped. A report, record
marker, or released lock does not prove that the processes stopped or that
OpenCode exited successfully.

### Blocked or conflicting report

A blocked report stops the run without closing the ticket. Look for its reason
in `completion-result.json` and `outcome.json`. If OpenCode also failed, review
the process status alongside the reason. Conflicting reports retain the
competing claims in `completion-result.json`. For a missing or invalid report,
check `outcome.json` for diagnostics.

### Uncertain assignment, comment, or closure

An assignment, completion comment, or closure may have taken effect even
when the Loop could not confirm the write. Check GitHub before retrying:

```bash
TICKET=456
gh issue view "$TICKET" --json state,assignees --jq '{state, assignees: [.assignees[].login]}'
gh issue view "$TICKET" --comments
```

An issue still assigned to you is skipped on the next run. If it is open and
still assigned to you, remove your assignment deliberately before retrying:

```bash
gh issue edit "$TICKET" --remove-assignee @me
```

For an uncertain comment or closure, inspect the `closure` and `checks` sections
of `outcome.json` along with the live issue. A missing closure confirmation does
not prove that closure failed. If the issue is closed, do not close it again; if
it is still open, review the commit and records before retrying or
[manually finalizing approved work](#manually-finalize-approved-committed-work).

### Stale lock or active-run marker

The local lock is in the repository's Git common directory and coordinates
worktrees on this machine. From the target checkout, inspect its owner:

```bash
lock="$(git rev-parse --git-common-dir)/implement-loop.lock"
pid="$(cat "$lock/pid")"
ps -p "$pid" -o pid=,command=
```

Check that the PID is the expected wrapper and that OpenCode, agents, and
other background work have also stopped. Only then remove that specific stale
lock:

```bash
rm "$lock/pid"
rmdir "$lock"
```

An active Loop run has an `active.pid` marker in its run record; interruption
before cleanup can leave it behind. Retention keeps a marked run, even if the
marker looks stale. Inspect its owner and related work before removing only
that run's marker:

```bash
marker="/path/to/run-record/active.pid"
pid="$(cat "$marker")"
ps -p "$pid" -o pid=,command=
# Only after verifying the wrapper and all related work have stopped:
rm "$marker"
```

Never remove a lock or marker based on age or PID alone. Removing a marker does
not stop a process; if the PID file is missing or unreadable, investigate rather
than guessing.

### Manually finalize approved, committed work

If work needs human review or the run stopped after committing but before
closure, inspect the live issue, checkout, commit, records, and any surviving
agent work. Complete required review and validation and obtain human approval
before closing an issue yourself:

```bash
TICKET=456
gh issue view "$TICKET" --comments
git status --short --branch
git log -1 --oneline
# After review and approval, prepare an accurate comment about the commit and checks:
gh issue close "$TICKET" --comment "$(cat /path/to/reviewed-finalization-comment.txt)"
```

Manual finalization is a human action, not a successful attempt or
wrapper-verified completion. Do not infer correctness from a commit, manufacture
an empty commit, or rewrite history to satisfy completion checks.
