# Changelog

Manually maintained highlights of user-facing changes.

## Unreleased

- Replace standalone executable downloads and builds with source installation
  through uv.
- Require the `ready-for-agent` label, confirm assignment and closure from
  GitHub write responses, and stop repeating eligibility reads during an
  Attempt.
- Allow verified work at an unchanged HEAD to close automatically when the
  Attempt provides valid completion evidence; non-descendant history is still
  rejected.
- License the project under Zero-Clause BSD (0BSD), without attribution or
  license-notice retention requirements.
- Document the license in the README and project metadata, and add this changelog.
