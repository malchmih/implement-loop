# Implement Loop

Implement prepared direct child GitHub issues sequentially from the target
checkout. Source-installed use is supported on Linux and macOS with the latest
stable supported CPython and [uv](https://docs.astral.sh/uv/). See
[workflow prerequisites](docs/usage.md#before-a-run) for GitHub and OpenCode setup.

## Install and run

Install the source command with uv:

```bash
uv tool install --from git+https://github.com/malchmih/implement-loop implement-loop
```

uv installs the command in an isolated environment using a system or uv-managed
supported CPython. This installs source code, not a bundled runtime executable;
Python and the installed package remain required at runtime. Ensure
uv's tool bin directory (usually `~/.local/bin`) is on your `PATH`. Upgrade with
`uv tool upgrade implement-loop`.

Review [permissions, commits, and closure](docs/usage.md#permissions-commits-and-closure)
before running in the target repository:

```bash
cd /path/to/target-repository
implement-loop 123
```

- [Configuration and private records](docs/configuration.md)
- [Workflow and recovery](docs/usage.md)
- [Development and testing](docs/development.md)

## License

[Zero-Clause BSD (0BSD)](LICENSE).
