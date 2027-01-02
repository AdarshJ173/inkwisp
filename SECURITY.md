# Reporting a security or privacy problem

Please report issues affecting the latest release or the main branch.
Examples include unintended microphone activity, private words in logs,
clipboard delivery to the wrong field, or a pack accepted after a failed
checksum.

Do not publish recordings, transcripts, exploit details, personal paths or
private logs. If GitHub offers **Report a vulnerability** in this repository's
Security tab, use it. Otherwise, open a [contact request](https://github.com/AdarshJ173/inkwisp/issues/new)
titled “Private security contact requested” with no technical or personal
details. Ask the maintainer for a private channel before sharing a report.

In private, include the version, installation method, Linux distribution,
desktop and session type, expected and actual behaviour, and a minimal
reproduction using invented words. Say whether audio or text could have
left the intended application.

## Before sharing diagnostics

- Inspect output locally. Remove usernames, paths, device IDs, typed text,
  configuration files and any custom vocabulary.
- Use the [isolated QA harness](qa/README.md) for focus or paste checks.
  Do not use a password field with a real password.
- Download binaries only from [Inkwisp releases](https://github.com/AdarshJ173/inkwisp/releases).
  SHA-256 checksums check file integrity. The first release is unsigned.

The app processes audio locally. The system clipboard and other applications
are outside Inkwisp's control. See [focus and delivery](docs/focus.md) and
[the runtime design](docs/architecture.md) for the scope of its guarantees.
