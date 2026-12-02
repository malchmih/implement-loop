# Design boundaries

Implement Loop is a personal tool for processing tickets sequentially. The
boundaries below define what changes and tests should support, so ordinary
maintenance does not turn the Loop into a workflow engine. See
[Workflow and recovery](usage.md) for current operator behavior.

## Operating assumptions

- The operator runs at most one Loop per repository at a time. A fail-fast local
  lock catches accidental overlap between checkouts sharing a Git common
  directory, including linked worktrees. It cannot detect runs in separate
  clones of the same GitHub repository. Independent repositories can run
  independently.
- Agents are cooperative but fallible, not adversarial. An agent that delegates
  work is responsible for joining it and finishing reporting before its
  harness exits. The Loop does not supervise detached work.
- The persisted report is the sole source of Agent attestation. Mechanical
  checks can support automatic closure; they establish neither semantic
  correctness nor human approval. See the [glossary](../GLOSSARY.md) for Agent
  attestation and Manual finalization.

## Exclusions

The Loop does not provide a queue or coordination between runs, defense
against hostile same-user tampering, an independent channel for observing
reports, or supervision of detached workers or their process trees. Recovery
is inspect-and-rerun, without automatic retry, exact resume, automatic repair,
or exact historical recovery.

## Changing a boundary

Before adding machinery or a regression requirement, classify the scenario
against these assumptions: is it a failure within the supported model, or does
it require one of the excluded guarantees? Surface conflicts to the owner.
Explicit owner approval is required before broadening a guarantee, including
when a reviewer describes an excluded scenario as a correctness bug.

Tests enforce the supported model; they do not enlarge it. Small safe writes,
the fail-fast overlap guard, and concurrency used within the supported lifecycle
remain in scope. Tests for excluded concurrency, tampering, or detached-worker
guarantees require the same explicit approval.
