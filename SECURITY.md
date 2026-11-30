# Security policy

## Reporting a vulnerability

Use GitHub's [private vulnerability reporting form](https://github.com/slippman/securityspy-timelapse/security/advisories/new). Do not disclose exploit details, credentials, or private recordings in a public issue.

Include the affected commit or version, the behavior you observed, potential impact, and reproduction steps using synthetic data. Remove usernames, network addresses, camera names, volume identifiers, and credentials from configuration and log excerpts.

Reports should target the current default branch. This project does not publish a separate security-support schedule for older revisions.

## Operational scope

This tool runs locally with the permissions of the user who launches it. It reads, moves, and eventually deletes configured source images, writes movies and logs, and invokes FFmpeg. Scheduled operation uses macOS user LaunchAgents. The application contains no built-in upload or telemetry service.

Use trusted local configuration and trusted capture directories. Treat configuration paths as privileged input; the tool is not a sandbox for untrusted users or arbitrary filesystem trees. Restrict access to configuration, captures, output, logs, and cached manifests according to your environment.

The example configuration contains placeholders. Keep the real `config.json`, credentials, logs, state, media, and caches outside version control. Review both staged files and Git history before publishing changes. Logs and manifests can contain identifying paths and capture times.

Movie verification checks decodability and frame counts; it is not a substitute for backups or a guarantee that a camera recorded every event. Keep independent backups when recordings matter.
