# Contributing

Thank you for helping improve SecuritySpy Timelapse. Bug reports, documentation fixes, and focused pull requests are welcome.

## Before opening an issue

Check existing [issues](https://github.com/slippman/securityspy-timelapse/issues) and the [troubleshooting guide](OPERATOR_README.md#troubleshooting). For a bug report, include:

- The command you ran, expected behavior, and observed behavior.
- macOS, Python, FFmpeg, and project versions or commit ID.
- Reproduction steps using synthetic filenames and images where possible.
- Relevant log excerpts with personal details and credentials removed.

Do not post footage, camera credentials, real camera names, local usernames, home-directory paths, network addresses, volume identifiers, or full unredacted configuration files. Report suspected vulnerabilities through the [security policy](SECURITY.md), rather than a public issue.

## Development setup

Fork the repository and clone your fork. From the checkout:

```sh
uv sync --locked
source .venv/bin/activate
python -m unittest discover -s tests -v
```

FFmpeg with `libx265` is required for the integration test. That test is skipped when its configured executable is unavailable; check the test summary before treating a run as full validation. Production jobs should not run against test data, and tests should use temporary directories rather than your live configuration or recordings.

The integration test discovers FFmpeg on PATH and generates its own sample images. No camera connection or private capture data is required.

## Project layout

| Path | Responsibility |
| --- | --- |
| `securityspy_timelapse/cli.py` | Public command-line interface. |
| `securityspy_timelapse/timelapse.py` | Collection, encoding, assembly, verification, cleanup, and job state. |
| `securityspy_timelapse/manage.py` | LaunchAgents, operating-guide publication, and relocation. |
| `securityspy_timelapse/status_output.py` | Terminal formatting and readable measurements. |
| `tests/` | Unit tests and the synthetic FFmpeg integration test. |
| `config.example.json` | Generic configuration template. |
| `OPERATOR_README.md` | Operating guide copied into configured output folders. |

## Submitting a pull request

1. Create a branch for one focused change.
2. Keep source files and examples free of installation-specific details.
3. Update documentation when changing commands, settings, output, or retention behavior.
4. Add regression coverage for changes to recovery, deletion, timestamp handling, and movie verification.
5. Run the test suite and `git diff --check`.
6. Open a pull request describing the problem, the change, validation performed, and any migration steps.

Preserve the existing safeguards: atomic replacement of published movies, verification before deletion, resumable cleanup, and independent collection/render locks. Never add tests that operate on real recordings or require camera credentials.

Do not commit `config.json`, environment files, logs, state, caches, virtual environments, or generated media. Review staged files before submitting; ignore rules do not protect files that were already tracked.

## Licensing

By submitting a contribution, you agree that it may be distributed under the project's [MIT License](LICENSE). Include appropriate attribution and compatible licensing for any third-party material you add.
