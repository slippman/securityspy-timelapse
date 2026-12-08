# SSTL operating guide

This guide covers configuration, scheduled operation, storage management, and recovery. Commands assume the project environment is active and the current directory is the project folder. Alternatively, prefix commands with `uv run --locked`.

## Update Today now (manual only)

```sh
sstl render
```

The scheduled 12:05 AM build updates Yesterday, Week and Month and skips current-day images. `Today.mp4` is created only by manual renders and remains unchanged until the next manual render. Manual runs also update Yesterday, Week and Month.

Wait for the render to finish, then reopen `Today.mp4` in the appropriate camera folder under `output_root`. Rendering first collects the latest stable JPEGs, including the final captures from the previous hour. If collection is already running, the render waits up to two minutes to acquire its lock and then performs a fresh collection pass. A timeout stops the render and reports an error. If another render already holds the job lock, the new invocation is skipped. Wait for that job to finish before retrying.

## Per-run CPU settings

| Command | Behavior |
| --- | --- |
| `sstl render` | Use the encoder worker count from local configuration. |
| `sstl render --fast` | Use four encoder workers for this invocation. |
| `sstl render --threads 3` | Use a specific positive worker count for this invocation. |

The overrides leave scheduled-job defaults, compression quality, and encoding preset unchanged. Existing video sections are reused; changing the runtime worker count does not rebuild the archive. The render log records both the selected count and configured default. Overrides apply to the encoder worker pool; decoding and other FFmpeg threads are separate, so this is not a hard CPU limit. Do not combine `--fast` and `--threads`. Use `--dry-run` with either option to preview without modifying captures or movies.

An override starts with a new render. If a job is already running, another invocation is skipped and does not change that job.

## Configuration

Copy `config.example.json` to the ignored local `config.json` and replace the example values. Paths are not expanded from `~` or environment variables; use absolute paths for storage and executable settings. Keep `output_root` outside the camera capture folders. Source and output must remain on the same filesystem.

Camera mappings use output names as keys and SecuritySpy source folders, relative to `source_root`, as values:

```json
{
  "cameras": {
    "Camera One": "Camera One - HD",
    "Camera Two": "Camera Two - HD"
  }
}
```

The example above is a configuration fragment. Start with the complete example file for a working configuration. Use simple camera folder names without path separators or `..` components.

### Storage and input

| Setting | Example or default | Description |
| --- | --- | --- |
| `volume_path` | `/Volumes/Media` | Existing mounted volume containing the source folders. |
| `volume_uuid` | `null` | Optional expected macOS volume UUID. When set, a mismatch stops processing. |
| `source_root` | `/Volumes/Media/SecuritySpy` | Existing parent of the SecuritySpy camera capture folders. |
| `output_root` | `/Volumes/Media/SecuritySpy/Timelapse` | Output directory for movies, source images, working files, and the operating guide. Its parent must exist. |
| `state_directory` | Project `state` folder when omitted | Local job state, locks, and per-camera timing records. |
| `timezone` | `UTC` | IANA timezone matching the capture filenames, including daylight-saving rules. |
| `cameras` | Mapping shown above | Output camera names mapped to relative source-folder names. Order determines processing order. |
| `minimum_age_seconds` | `30` in the example | Ignore captures newer than this age. |
| `stability_seconds` | `2` in the example | Delay before rechecking file size and modification time during collection. |

Each source camera folder must contain `YYYY-MM-DD` directories. JPEG names must begin with `MM-DD-YYYY h-mm-ss AM ` or the corresponding PM time. Matching hidden `.jpg.thm` thumbnails are collected when available. Original names and modification times are preserved.

### Encoding and retention

| Setting | Example value | Description |
| --- | --- | --- |
| `ffmpeg` | `ffmpeg` | FFmpeg executable with the selected H.265 encoder. Set an absolute executable path before scheduling; LaunchAgents do not use your interactive shell's PATH. |
| `fps` | `30` | Movie playback frame rate, independent of JPEG capture interval. |
| `width`, `height` | `2688`, `1520` | Required dimensions of all input JPEGs in this configuration. Mismatches stop encoding and preserve sources. |
| `encoder` | `libx265` | `libx265` for software H.265, or `hevc_videotoolbox` for the Mac hardware encoder. |
| `video_bitrate` | `24000000` | Hardware bitrate in bits/sec (24 Mbps). Software encoding ignores this value. |
| `crf` | `24` | Software H.265 quality setting; lower values generally increase quality and file size. |
| `preset` | `medium` | x265 encoding preset. |
| `threads` | `2` | x265 worker-pool setting. Verification decoding separately uses two threads. |
| `source_retention_hours` | `48` | Minimum age of the newest capture in a completed day before source cleanup. |
| `render_budget_seconds` | `14400` | Four-hour processing budget divided equally between configured cameras, allowing for catch-up runs and encoder changes. A camera's remaining budget limits each FFmpeg invocation. |
| `launchagent_label_prefix` | `local.sstl` | Prefix for the `.collect` and `.render` LaunchAgent labels. |

Keep encoding settings consistent with existing caches. Changing resolution, playback rate, encoding settings, timezone, or camera mappings requires a deliberate migration or rebuild; changing the configuration alone does not migrate existing archives. The older `source_retention_days` setting remains a fallback when `source_retention_hours` is absent.

## Scheduling

```sh
sstl manage install
sstl manage enable
sstl manage status
```

`install` writes agent definitions and the output-folder guide; it does not load jobs. `enable` loads jobs and collection starts immediately. At load and login, rendering uses `--if-due`: it runs only if the last successful render finished before the most recent scheduled time (or there has never been a successful render). Several missed runs produce one catch-up render. Otherwise it waits for the next scheduled time. Manual `sstl render` always runs immediately. They require the installing user to be logged in.

| Job | Schedule | Default label |
| --- | --- | --- |
| Collection | Every two minutes: :00, :02, …, :58 | `local.sstl.collect` |
| Rendering | Daily at 12:05 AM local time | `local.sstl.render` |

Agent definitions are in `~/Library/LaunchAgents`. Jobs use the project `.venv/bin/sstl` directly, with Standard process type and Nice 10. The shell does not need to activate an environment for scheduled jobs. If macOS requests access to a removable volume, grant it to the process running the job.

Rendering runs daily at 12:05 AM in the Mac's local timezone; the configuration timezone controls capture dates and movie grouping, not LaunchAgent calendar triggers. Collection still runs every two minutes. Run `sstl render` for an on-demand update between scheduled runs. Cameras process sequentially in configuration order. Each movie is replaced when it is ready, so one camera may show a newer update time while another is still building. The overall successful-render timestamp changes only after a run finishes without reported problems.

To pause scheduling:

```sh
sstl manage disable
```

This unloads both jobs and keeps them disabled at login. It does not stop SecuritySpy capturing JPEGs; disable image capture separately if needed. Unloading an active job can interrupt processing. The previous published movie remains available and the next render resumes reusable work.

To apply changed job definitions, disable jobs, run `manage install`, and enable them again. Preserve an existing label prefix when updating an installation; changing it can leave older agents installed under their previous names.

## Output layout

```text
<output_root>/
├── README.md
├── timelapse.log
├── Camera One/
│   ├── Yesterday.mp4
│   ├── Today.mp4 (manual only)
│   ├── This Week.mp4
│   ├── This Month.mp4
│   ├── Daily/YYYY-MM-DD.mp4
│   ├── Weekly/Week of YYYY-MM-DD.mp4
│   ├── Monthly/YYYY-MM.mp4
│   └── Source Images/
│       ├── YYYY-MM-DD/
│       ├── Quarantine/
│       └── Late Recovery/
├── Camera Two/
└── .work/
```

Camera folders follow the names in your configuration. Hidden `.work` holds hourly video sections, sampled daily sections, and manifests. Hidden sidecar manifests beside public movies record their build signatures and frame counts.

| Movie | Sampling | When archived |
| --- | --- | --- |
| Yesterday / Daily | Every available capture from the previous calendar day; normally one per five seconds | Daily archives are finalized after the day ends. |
| Today | Every available capture today | Manual snapshot only; not updated by scheduled jobs. |
| This Week / Weekly | First available capture per minute; weeks start Monday | After the week ends. |
| This Month / Monthly | First available capture per five minutes | After the month ends. |

Archives are created during the next successful render after the period ends. Preview filenames stay the same across updates. Status shows the capture date for Yesterday and Today. If yesterday has no captures, Yesterday stays on its previous capture date. Today remains a snapshot from its last manual render and may show an older date. If no captures exist for a new day, week, or month, the previous preview stays available; check its update age and the timestamps visible in the images. Missing capture intervals are omitted, not filled with repeated frames.

JPEGs are encoded into reusable video sections. Assembly joins those sections without recompressing them. Output movies use H.265 in an MP4 container, at the configured playback frame rate, with no audio. Timestamp text already present in JPEGs is preserved; no timestamp overlay is added.

## Status and logs

```sh
sstl manage status
```

| Status field | Meaning |
| --- | --- |
| Last success | Local time when the job last completed without reported errors. |
| Last successful run took | Total job duration, including all cameras. |
| Last successful camera render | That camera's complete processing duration, including encoding, assembly, verification, and cleanup. |
| Updated | Time since the movie file's modification time; not the time of its newest captured image. |
| Size | Current movie size in decimal MB or GB. |
| Assembly | Time spent joining and checking the final movie; excludes earlier image encoding. |

New camera timings appear after their first completed render. Older assembly timings may be recovered from the log; unavailable values display `—`. Output is colored in a supported terminal and plain when redirected. Set `NO_COLOR=1` to disable color.

| Log | Contents |
| --- | --- |
| `<output_root>/timelapse.log` | Collection, movie creation, cleanup, and errors. |
| Local `timelapse.log` in the `logs` folder beside `state_directory` | Same application events, including when output storage is unavailable. With the default state directory this is project `logs/timelapse.log`. |
| Project `logs/collect-launchd.log` | Collection job output and startup errors. |
| Project `logs/render-launchd.log` | Render job output and startup errors. |

Application logs contain one-line events with local timestamps. Movie events include size and processing seconds. Camera completion events include total duration. Cleanup success reports verification and removed files or bytes; failures report the error and retain recovery copies. Verification has no separate duration entry. Application logs rotate at 10 MB with five backups. LaunchAgent output logs are not rotated by this tool.

## Retention and verification

With the example 48-hour retention setting, source JPEGs, matching thumbnails, and hourly caches become eligible for cleanup once the newest capture in a completed day is at least 48 hours old. Cleanup handles whole days, so individual captures normally remain for 48–72 hours, or longer until the next successful render and verification.

Small sampled daily pieces remain until their week or month has ended, every recorded day in that period has completed source retirement, and the corresponding archived movie passes verification. Then those pieces are removed. Small recovery manifests remain. **Finished Daily, Weekly, and Monthly movies are never automatically deleted.** Monitor free space and remove archives separately when appropriate.

Before deleting source images, the script checks movie existence and recorded size, fully decodes the daily outputs with FFmpeg, and compares the decoded frame count with the expected count. Before removing sampled caches, it also checks that the archived movie matches the expected daily build signatures and fully decodes that movie. Verification uses CPU and disk bandwidth; its time is included in the camera render duration. It checks file integrity and frame counts, not visual content or camera coverage.

An interrupted source cleanup resumes from a saved pending transaction. Hourly cache deletion is retried even after source retirement has completed; deletion failures are reported. Changed sources, missing movies, decode errors, or frame-count mismatches preserve remaining recovery files and report a problem. Late captures for already retired days go to `Late Recovery`; conflicting or damaged images are preserved in `Quarantine`. Neither folder expires automatically.

## Troubleshooting

| Symptom | Check or action |
| --- | --- |
| No images collected | Check camera mappings, dated folder names, capture-time filename prefixes, file age, and volume access. Run `collect --dry-run`. |
| Movies look out of date | Check job state and per-camera finish times. Run rendering, which collects first; wait and reopen the movie. |
| “Already running” | Another invocation holds that job's lock. Wait for it to finish before retrying. Collection and rendering have separate locks. |
| Prior run was interrupted | Check the log, then rerun or wait for the next schedule. Reusable completed sections are retained. |
| Volume unavailable or mismatched | Reconnect the expected volume and check configured paths/UUID. No substitute output folder is created on a missing volume. |
| Manual commands work but scheduled jobs fail | Check the absolute FFmpeg path, project environment, LaunchAgent output, logged-in user, and macOS storage permissions. |
| Processing exceeds its budget | Check the log and input backlog. The next run can reuse completed sections. Review capture resolution, encoder settings, or the configured budget. |
| Source images remain after 48 hours | Cleanup waits for the newest image in the whole day, a completed Daily movie, and successful verification. Review reported errors. |
| Missing or changed archive | Restore it from backup before continuing. Do not delete manifests or caches to suppress the error. |

Failed builds preserve the last published movie. Locks prevent duplicate invocations of the same job. Keep `.work`, source images, and manifests together while investigating a failure.

## Relocation and upgrades

1. Disable both jobs and allow active manual runs to finish.
2. Keep a recoverable copy of the project and output. Move the entire output folder, including hidden `.work` and sidecar manifests.
3. Update local configuration paths, expected volume UUID, camera mappings, and FFmpeg executable as needed.
4. From the project folder, run `uv sync --locked` and reactivate its environment. Run `sstl manage install` to regenerate agent definitions and the guide.
5. If `output_root` moved, run the command below before enabling jobs.
6. Dry-run collection and rendering, then perform a manual build and inspect the result. Enable scheduling once the new location works.

```sh
sstl manage relocate --from-root "<previous-output-folder>"
```

Use the previous absolute output path. The command rewrites stored paths in manifests; it does not move files or alter movie contents. Both scheduled jobs must be unloaded.

If the project directory moves, recreate its `.venv` at the new location before reinstalling jobs; installed command launchers can contain absolute paths to the previous environment. Remove obsolete LaunchAgent definitions only after unloading their old labels.

For an in-place code upgrade, disable jobs, update the checkout, run `uv sync --locked`, reinstall job definitions, test manually, and re-enable scheduling. Keep local `config.json` and recovery data; do not replace them with the example configuration.

## Changing encoders

Hardware H.265 uses `encoder: hevc_videotoolbox` and `video_bitrate: 24000000`. Software quality, preset and worker settings do not control hardware encoding. There is no automatic software fallback.

The first run preserves unchanged completed daily movies and converts older cached video sections when needed for assembly. New or changed captures use the selected encoder. Each conversion is fully decoded and frame-count checked before use. Verified copies under `.work/normalized` are reused; they are removed after their source cache disappears or changes. Existing published movies remain in place until replacements pass validation. Finished archives whose source caches have already been retired are preserved in their original encoding.
