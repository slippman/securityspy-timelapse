# SecuritySpy time-lapses — operating guide

## Update Today now

To update `Today.mp4` with the latest completed images, run these commands from the **securityspy-timelapse project folder**:

```sh
ss-timelapse collect
ss-timelapse render
```

Wait for processing to finish, then reopen `Today.mp4`. If a job says it is already running, wait for it to finish and try again.

This folder contains time-lapse movies from the Camera One and Camera Two cameras.

## Environment setup

Copy `config.example.json` to `config.json` and edit the storage paths, camera folder mappings, timezone, and capture resolution before running any jobs. The example values are placeholders. Keep `config.json` local; Git ignores it. `volume_uuid` can be set to the expected macOS volume UUID to prevent writing to the wrong drive.

Run `uv sync --locked` once from the project folder to create or update `.venv`. If you use Oh My Zsh, its optional `uv-env` plugin can activate the environment when you enter the project folder and deactivate it when you leave. Otherwise, prefix commands with `uv run --locked`.

If your terminal was open before the plugin was enabled, run `source ~/.zshrc` once, then leave and re-enter the project folder. New terminals load it automatically.

| Command | Description |
| --- | --- |
| `uv sync --locked` | Create or update the environment using `uv.lock`. |
| `ss-timelapse --help` | Verify the command is available and show its options. |
| `uv run --locked ss-timelapse status` | Run in the project environment without activating it first. |

The scheduled jobs use the same `.venv` directly, so they do not depend on an interactive shell.

## When movies update

**A new movie build starts every hour at five minutes past the hour.** The script processes Camera One first, then Camera Two. Each camera's movies are replaced as soon as that camera finishes, so they update at different times.

For example, Camera One might finish at 11:15 while Camera Two is still processing. Until Camera Two finishes, its previous movies remain available and will show an older update time. The "last successful run" time changes only after both cameras finish successfully.

| Movie | Update schedule | What it shows |
| --- | --- | --- |
| `Today.mp4` | Hourly; processing starts at :05 | Images captured so far today. |
| `This Week.mp4` | Hourly; processing starts at :05 | This week's images, sampled once per minute. The week starts Monday. |
| `This Month.mp4` | Hourly; processing starts at :05 | This month's images, sampled once per five minutes. |

For example, the 11:05 run starts building a new Today movie. Open Today.mp4 after that run finishes to see the update.

If a camera stops capturing images, its movies stay the same. The date and time printed on the pictures show when they were taken. Run `ss-timelapse manage status` to see when each movie was last updated.

Dated movies are saved in Daily, Weekly, and Monthly after the day, week, or month ends, during the next successful build. Finished movies are kept until you remove them.

## What runs

- `local.securityspy-timelapse.collect`: moves finished JPEGs and matching JPEG thumbnails every 15 minutes, at :00, :15, :30, and :45.
- `local.securityspy-timelapse.render`: builds new or changed sections and starts updating movies hourly at :05.
- Both run at login. The labels above are defaults; `launchagent_label_prefix` in the local configuration can override them. These are user LaunchAgents, so the installing user must be logged in. They catch up after sleep, restarts, camera downtime, or storage reconnection.
- Their plist files are in your user **Library → LaunchAgents** folder, named after the labels above with `.plist` appended.
- `config.json` in the project folder contains the storage locations, camera mappings, and encoding settings.
- Movies and source images are in **the configured Timelapse output folder**.
- The tool requires uv and FFmpeg with libx265. Its Python version is pinned in `.python-version`.

## Finding movies and images

Open Camera One or Camera Two to find `Today.mp4`, `This Week.mp4`, and `This Month.mp4`. Each update replaces the same file; you do not need to look for a new filename. Open Daily, Weekly, or Monthly to browse older movies by date.

- Daily/Today: every available capture; normally one image per five seconds.
- Weekly/This Week: first available image per minute; weeks begin Monday.
- Monthly/This Month: first available image per five minutes.
- All movies play at 30 fps, at full capture resolution, with no audio. Camera-native timecode is preserved. Missing capture periods are skipped.
- `Source Images/YYYY-MM-DD` contains original JPEG names and matching hidden thumbnails. Images stay for at least 48 hours, and longer if processing or verification fails.
- `Source Images/Quarantine` and `Source Images/Late Recovery` contain files needing investigation; they are not automatically deleted.
- Hidden `.work` contains reusable sections and manifests. Source images and hourly pieces are removed together once the newest image in a completed day is at least 48 hours old and its saved movies pass verification. Whole-day cleanup means some images remain for up to roughly 72 hours. Small daily pieces needed for the current week or month remain until that period ends and its saved movie passes verification; then they are removed. Tiny manifests stay for recovery. Finished Daily, Weekly, and Monthly movies are kept.
- Finished dated movies have no automatic expiration. Monitor free space and decide separately when to remove old movies.

## Command reference

Run the commands below from the **securityspy-timelapse project folder** in your dev folder. activate its uv environment or prefix commands with `uv run --locked`.

| Command | Description |
| --- | --- |
| `ss-timelapse manage status` | Show LaunchAgent state, job progress, movie sizes, and free space. |
| `ss-timelapse status` | Show processing status and published movies. |
| `ss-timelapse collect --dry-run` | Preview image collection without moving files. |
| `ss-timelapse render --dry-run` | List available image groups without creating movies. |
| `ss-timelapse collect` | Collect finished images and their thumbnails now. |
| `ss-timelapse render` | Build pending movies, update the movies, and clean up eligible source images. |

Status uses color in Terminal and plain text in redirected output. Set `NO_COLOR=1` to turn color off. Each camera table shows movie sizes, how long ago each movie was updated, and its final assembly time (joining and checking the movie). The job summary shows the full successful run time, including image encoding. Each camera also shows its own last successful render duration and finish time. Older timings appear when available in the log; otherwise they show `—` until the next build.

The timestamp on the pictures is the capture time. The status command shows when the movie file was last updated.

## Control scheduled jobs

| Command | Description |
| --- | --- |
| `ss-timelapse manage disable` | Disable and unload both jobs; keep them disabled after login. |
| `ss-timelapse manage enable` | Enable and load both jobs; resume their schedules. |

Disabling these jobs does not stop SecuritySpy capturing JPEGs. Images accumulate in the original camera folders until collection resumes. To stop creating images too, disable continuous image capture in SecuritySpy. Motion recording is independent.

Unloading a job can interrupt an encode. The last published movie stays intact; the next run rebuilds interrupted work.

## Installation and guide updates

| Command | Description |
| --- | --- |
| `ss-timelapse manage install` | Install LaunchAgent definitions and refresh the operating guide. |
| `ss-timelapse manage guide` | Refresh the Timelapse README from the source operating guide. |

## Logs and recovery

`timelapse.log` in this folder contains one-line, plain-English collection, movie-creation, cleanup, and failure messages. Movie entries report size and processing seconds. It rotates at 10 MB with five old files retained.

The project also has `logs/timelapse.log`, available when the output drive is disconnected. LaunchAgent startup errors and output are in `logs/collect-launchd.log` and `logs/render-launchd.log`, relative to the project folder.

If a job fails, read its last error and run the status command. Restore the drive or fix the error, then rerun the job or let the next schedule retry. Keep source images and manifests in place. Failed builds preserve the previous good movie. A per-camera processing budget prevents one camera's backlog monopolizing the hourly run.

Only verified source days whose newest image is at least 48 hours old are eligible for automatic image cleanup. Interrupted cleanup resumes from its manifest. Source changes, missing movies, or failed verification preserve the remaining images and report the problem. Late images for a retired source day go into Late Recovery instead of replacing that day's movie from incomplete inputs.

## Moving the installation

1. Disable both jobs.
2. Move the project folder, or the entire Timelapse folder including hidden `.work`. Keep a recoverable copy until the new location is verified.
3. Open the relocated project in Terminal and update `config.json`: `state_directory`, `source_root`, `output_root`, `volume_path`, `volume_uuid`, camera mappings, and the FFmpeg setting as needed.
4. Run `uv sync --locked`, leave and re-enter the project folder, then run `ss-timelapse manage install` to update the LaunchAgents and this guide.
5. If the Timelapse output folder moved, run the relocation command below before enabling jobs.
6. Dry-run collection and rendering, check status, then enable both jobs. Verify a real collection/render cycle and approve removable-volume access if macOS requests it.

| Command | Description |
| --- | --- |
| `ss-timelapse manage relocate --from-root "<previous-output-folder>"` | Update cached locations after moving the Timelapse folder. |

Replace `<previous-output-folder>` with the previous absolute location. Both LaunchAgents must be unloaded; movie contents stay unchanged.

A camera resolution change needs matching width and height settings and a deliberate rebuild strategy; do not mix incompatible cached sections. Removable-volume permissions must work for background jobs as well as Terminal commands.
