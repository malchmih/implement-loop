# Issue tracker: GitHub

Find existing work and publish new issues in
[malchmih/implement-loop](https://github.com/malchmih/implement-loop/issues).
Use the GitHub CLI and pass `--repo malchmih/implement-loop` to every
`gh issue` command so the checkout's remotes don't determine the target.

- Search existing work with `gh issue list --repo malchmih/implement-loop`.
  Add `--state all` when checking for closed issues too.
- Read a ticket, its labels, and its discussion with
  `gh issue view <number> --repo malchmih/implement-loop --json number,title,body,labels,comments`.
- Publish a spec or ticket with `gh issue create --repo malchmih/implement-loop`.
  Use the [repo's triage labels](triage-labels.md).

**PRs as a request surface: no.**

## Preparing tickets for Implement Loop

Create the spec as a parent issue. Link its tickets as native GitHub
sub-issues in the same repository, and record blockers as native GitHub issue
dependencies. Markdown task lists and `Blocked by:` lines can provide context
but do not create the relationships the Loop reads.

Leave tickets intended for the Loop unassigned so it can claim them. See
[queue eligibility](../usage.md#run-a-spec) for the full selection rules.
