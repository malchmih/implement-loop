# Development and testing

## Prerequisites and checks

Install [mise](https://mise.jdx.dev/getting-started.html) and Git. From the
Implement Loop checkout, install the configured tools and run the same checks
used by CI:

```bash
mise install
mise run check
```

Use `mise tasks` to list the available tasks or `mise run test` to run only
pytest. Checks and tests use the locked uv environment. The primary tests
exercise the CLI in a temporary Git checkout with fake GitHub and OpenCode
commands; they make no live model calls or GitHub writes.

## Updating Python

Mise selects the latest stable CPython, but an existing uv environment keeps
its interpreter. When adopting a new minor series, update the Python, Ruff,
and mypy settings in `pyproject.toml`, run `mise upgrade python`, and regenerate
the lockfile with `mise exec -- uv lock`. Remove the local `.venv` and run
`mise run setup` to recreate it with the newly selected interpreter.

## Source installation smoke check

Run `mise run source-install` from the Implement Loop checkout to install it
as an editable command. Changes in that checkout take effect without
reinstalling. From a separate target checkout, run `implement-loop --help` to
verify that the command is on your `PATH`. See the
[README](../README.md#install-and-run) for user installation and runtime
requirements.

## Native OpenCode diagnostic

When evaluating an OpenCode upgrade or debugging transcript rendering, run
`mise run opencode-run-native` with an authenticated OpenCode CLI and an
available model. The task makes a live model call with the Loop's configured
model and variant and bypasses the Loop's transcript renderer. It asks for
one successful shell call, one deliberately failing call, and a Markdown
reply so you can inspect OpenCode's native output.

## CI

The [quality workflow](../.github/workflows/quality.yml) runs `mise run check`
on Linux and macOS for pull requests targeting `main` and on manual dispatch.
The maintainer is responsible for verifying hosted workflow runs.
