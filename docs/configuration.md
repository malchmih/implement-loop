# Configuration and private records

## User OpenCode preferences

The optional user TOML file is discovered at
`${XDG_CONFIG_HOME:-$HOME/.config}/implement-loop/config.toml`. A non-empty
`XDG_CONFIG_HOME` must be an absolute path. Implement Loop does not load
configuration from the target checkout.

The file accepts only the root OpenCode model and variant preferences.
The example shows the built-in defaults:

```toml
model = "github-copilot/gpt-6-luna"
variant = "max"
```

Omit either key to keep its default. Values must be nonempty strings without
whitespace or NUL characters. Delegated agents may choose different models.
Malformed TOML, unknown keys, and invalid values stop the run before the Loop
claims a ticket or invokes OpenCode. Set the
[Attempt limit](usage.md#run-a-spec) on the command line.

## Record location and privacy

Records are stored at
`${XDG_STATE_HOME:-$HOME/.local/state}/implement-loop`. A non-empty
`XDG_STATE_HOME` must be absolute. There is no separate records-path setting.
Use a dedicated record directory. The Loop rejects the home directory,
filesystem root, and any location inside, equal to, or containing the target
checkout.

A missing record directory is created with mode `0700`. An existing directory
must already have that mode; the runner will not change permissions on a
possibly shared directory. Run and attempt directories are private (`0700`),
and files are private (`0600`). Treat Ticket records as sensitive: they can
contain issue discussions, prompts, raw OpenCode output, and Agent reports.
See [recovery](usage.md#interrupted-or-failed-run) for which files to inspect.

## Retention

At startup, the runner removes only identifiable Implement Loop run directories
whose encoded start time is more than seven days old. Recent file activity does
not extend expiry, and failed runs follow the same policy on a later startup.
The seven-day period is fixed: it cannot be configured or disabled.

Cleanup is conservative: runs with an active marker are kept, as are symlinked
run directories and unrecognized entries. Cleanup errors warn without blocking
a new run. Retention applies only to Implement Loop records. OpenCode-native
sessions, logs, telemetry, and other storage are separate; manage them through
OpenCode's settings. OpenCode private-server mode does not disable native
session persistence.
