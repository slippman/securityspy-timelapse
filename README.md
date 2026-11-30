# SecuritySpy time-lapses

## Update Today now

To update `Today.mp4` with the latest completed images, run these commands from the **securityspy-timelapse project folder**:

```sh
ss-timelapse collect
ss-timelapse render
```

Wait for processing to finish, then reopen `Today.mp4`. If a job says it is already running, wait for it to finish and try again.

Move captured images into their own subfolders every 15 minutes and build time-lapse movies from them. Motion recordings keep their original format. Original JPEG names and camera timestamps are preserved.

Movies, source images, and the operating guide are in **the configured Timelapse output folder**. Read `OPERATOR_README.md` for schedules, retention, disabling jobs, recovery, and relocation. Edit `config.json` to change storage locations, camera mappings, or encoding settings.

Requires uv and FFmpeg with libx265. The Python version is pinned in `.python-version`, and `uv sync` creates the project environment. LaunchAgents use that environment directly.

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

## Recovery storage

Source JPEGs and hourly video pieces are removed after the newest image in a completed day is 48 hours old, once the saved movies pass verification. Because cleanup handles whole days, individual images can stay for about 48–72 hours. Failed verification keeps the recovery copies.

The small sampled pieces needed for the current week and month stay until those periods end and their finished movies pass verification. They are then deleted. Tiny recovery manifests and finished Daily, Weekly, and Monthly movies remain.

## Command reference

Run commands from the project folder after its uv environment activates.

### Status

Status uses color in Terminal and plain text in redirected output. Set `NO_COLOR=1` to turn color off. Each camera table shows movie sizes, how long ago each movie was updated, and its final assembly time (joining and checking the movie). The job summary shows the full successful run time, including image encoding. Each camera also shows its own last successful render duration and finish time. Older timings appear when available in the log; otherwise they show `—` until the next build.

| Command | Description |
| --- | --- |
| `ss-timelapse manage status` | Show LaunchAgent state, job progress, movie sizes, and free space. |

### Scheduled jobs

| Command | Description |
| --- | --- |
| `ss-timelapse manage enable` | Enable and load both jobs; resume their schedules. |
| `ss-timelapse manage disable` | Disable and unload both jobs; keep them disabled after login. |
| `ss-timelapse manage install` | Install LaunchAgent definitions and refresh the operating guide. |
| `ss-timelapse manage guide` | Refresh the Timelapse README from the source operating guide. |

### Preview and test

| Command | Description |
| --- | --- |
| `ss-timelapse collect --dry-run` | Preview image collection without moving files. |
| `ss-timelapse render --dry-run` | List available image groups without creating movies. |
| `python -m unittest discover -s tests -v` | Run the automated test suite. |

## Recovery and retained data

The jobs have independent nonblocking locks. Collection uses the filesystem as its recoverable journal: images moved before a crash are discovered by the next renderer. Identical duplicate sources can complete an interrupted move; conflicting data is preserved in Quarantine. Manifests cache source identities and encoding settings. Movies are published only after verification.

Keep hidden `.work` when relocating storage. Its manifests support safe image cleanup, and its sampled daily sections support rollups. Finished dated movies are never automatically deleted. 48-hour source cleanup records a pending transaction before deletion, so an interruption cannot trigger a rebuild from partially deleted images.

Missing captures are skipped, not duplicated. All dates use the configured timezone, including daylight-saving changes. Camera-native timecode shows the original capture time.

All processing is local. Footage, images, and logs are not uploaded.
