# SSTL

SecuritySpy Timelapse.

Turn SecuritySpy JPEG captures into daily, weekly, and monthly time-lapse movies. Keep motion recordings in their original format, organize source images automatically, and rebuild only the video sections that changed.

## Quick start

Requires macOS, Python 3.9 or later, uv, FFmpeg with `libx265`, and SecuritySpy configured to capture JPEG images. The examples assume you are working from the project folder with its environment activated.

```sh
git clone https://github.com/slippman/securityspy-timelapse.git
cd securityspy-timelapse
uv sync --locked
source .venv/bin/activate
cp config.example.json config.json
```

Edit `config.json` before continuing:

- Set `volume_path`, `source_root`, and `output_root` to your storage locations. Source images and output must be on the same filesystem.
- Map each output camera name to its SecuritySpy capture folder in `cameras`.
- Set `timezone` to the camera's local timezone and `width`/`height` to the JPEG dimensions. All cameras in one configuration must use the same dimensions.
- Set `ffmpeg` to the installed executable. Use an absolute path for scheduled jobs; `command -v ffmpeg` shows its location.

Preview collection, then build your first movies:

```sh
sstl collect --dry-run
sstl collect
sstl render
sstl status
```

Open the camera folders under `output_root` to find `Yesterday.mp4`, `This Week.mp4`, and `This Month.mp4`. Manual renders also create `Today.mp4`. Collection **moves** finished JPEGs and their matching thumbnails out of the original capture folders. Rendering also removes eligible recovery files after verification; the example configuration retains source images for at least 48 hours. Review [retention](OPERATOR_README.md#retention-and-verification) before enabling automation.

To schedule collection every two minutes and start movie builds daily at 12:05 AM local time:

```sh
sstl manage install
sstl manage enable
sstl manage status
```

Collection also runs when loaded and at login. Rendering checks whether a scheduled update was missed and catches up once if needed; otherwise it waits for the next scheduled time. Manual `sstl render` always runs immediately. They run in your logged-in user session. See the [operating guide](OPERATOR_README.md) for configuration, schedules, storage, and recovery.

## Hardware encoding on macOS

To use the Mac's dedicated H.265 encoder, set these options in your configuration:

```json
"encoder": "hevc_videotoolbox",
"video_bitrate": 24000000
```

`video_bitrate` is in bits per second: `24000000` means 24 Mbps. The portable default remains software H.265 (`libx265`), which uses `crf`, `preset` and `threads`. Hardware encoding uses the bitrate instead; `--fast` and `--threads` do not change its speed. If hardware encoding is unavailable or busy, the run reports an error and preserves the previous movies; it does not fall back to software.

After changing encoders, unchanged legacy video sections are converted once, verified, and cached before joining. Completed daily movies whose captures have not changed are preserved. New or changed captures use the selected encoder. Originals and finished archives are preserved. Conversion copies are removed when their source cache is retired or changed. This first run can take substantially longer than later daily updates. Source-image retention and movie verification still apply.

## Features

- Daily movies using every available capture, weekly movies sampled once per minute, and monthly movies sampled once per five minutes.
- Stable preview filenames that update in place, plus dated archives for completed days, weeks, and months.
- Cached video sections, atomic movie replacement, interrupted-job recovery, and verification before source cleanup.
- Per-camera render times, movie sizes, update ages, free space, and terminal colors that disappear when output is redirected.
- Local processing with no built-in upload or telemetry service.

## Requirements and input format

| Requirement | Details |
| --- | --- |
| Platform | macOS; scheduled jobs use LaunchAgents. |
| Python | 3.9 or later. uv uses the version pinned in `.python-version`. |
| FFmpeg | An executable with the `libx265` encoder. |
| Captures | SecuritySpy JPEG image capture, normally one image every five seconds. |
| Storage | Source and output on the same filesystem, with space for movies and temporary recovery copies. |

The collector expects SecuritySpy's dated folder structure and capture-time filenames:

```text
<source_root>/
└── Camera One - HD/
    └── 2026-01-15/
        ├── 01-15-2026 10-00-00 AM Camera One - HD.jpg
        └── .01-15-2026 10-00-00 AM Camera One - HD.jpg.thm
```

Keep the capture-time prefix in JPEG filenames. Existing timestamps drawn into the images are preserved; the tool does not add a timestamp overlay. Motion movies are left in their source folders.

## Movies and update timing

| Movie | Frames included | Availability |
| --- | --- | --- |
| `Yesterday.mp4` | All available captures from the previous calendar day | Updated by the nightly build and manual renders. |
| `Today.mp4` | All available captures today | Created or updated only by a manual `sstl render`. |
| `This Week.mp4` | First available capture per minute | Current week, starting Monday. |
| `This Month.mp4` | First available capture per five minutes | Current calendar month. |
| `Daily/YYYY-MM-DD.mp4` | All available captures that day | After the day ends. |
| `Weekly/Week of YYYY-MM-DD.mp4` | Once-per-minute captures | After the week ends. |
| `Monthly/YYYY-MM.mp4` | Once-per-five-minute captures | After the month ends. |

The example configuration produces H.265 MP4 movies at 30 fps with no audio. Cameras are processed in configuration order, so their movies can update at different times. Scheduled runs start daily at 12:05 AM in the Mac's local timezone; movies become available after processing finishes. Missing capture periods are skipped.

Every render collects stable images before encoding. The nightly run publishes Yesterday, Week and Month using captures through yesterday; it skips current-day images. To create or update Today, run `sstl render`, wait for completion, then reopen the movie. Manual runs also update Yesterday, Week and Month. A manual Today snapshot stays unchanged during later scheduled runs; status shows its capture date. If yesterday has no captures, the previous Yesterday movie is preserved with its original capture date.

## Faster on-demand rendering

Scheduled jobs use the worker count in `config.json`. To give a manual render more CPU without changing those defaults:

```sh
sstl render --fast
```

`--fast` uses four encoder workers for that run. To choose another count:

```sh
sstl render --threads 3
```

These options are mutually exclusive. They keep the configured compression quality and preset, reuse existing cached sections, and apply only to new or changed sections. More workers may finish sooner but do not guarantee proportional speedups or impose a strict CPU-percentage limit. If a render is already active, the new invocation is skipped; flags do not change a running job.

## Commands

| Command | Description |
| --- | --- |
| `sstl collect` | Move stable captures into per-camera source-image folders. |
| `sstl render` | Collect stable images, build changed movies, and clean up eligible recovery files. |
| `sstl status` | Show job progress, camera render times, movie sizes, and free space. |
| `sstl manage status` | Show status including scheduled-job state. |
| `sstl manage install` | Write LaunchAgent definitions and the output-folder operating guide. |
| `sstl manage enable` | Load and enable scheduled jobs. |
| `sstl manage disable` | Unload and persistently disable scheduled jobs. |
| `sstl manage guide` | Refresh the output-folder operating guide. |

`collect` and `render` accept `--dry-run`. All actions accept `--config <file>` after the action, for example `sstl manage status --config config.json`. Without activation, prefix a command with `uv run --locked`.

## Project layout

```text
securityspy-timelapse/
├── pyproject.toml
├── config.example.json
├── src/sstl/             # Python application
└── tests/
```

The command, distribution, and import package are all named `sstl`. The application code lives under `src` so it is separate from configuration, tests, and documentation.

## Documentation

- [Operating guide](OPERATOR_README.md): configuration reference, scheduling, retention, recovery, and relocation.
- [Contributing](CONTRIBUTING.md): development workflow, tests, and pull requests.
- [Security policy](SECURITY.md): private vulnerability reports and handling sensitive data.
- [Issues](https://github.com/slippman/securityspy-timelapse/issues): bug reports and feature requests. Remove private details before posting.

## Contributing

Bug reports, documentation improvements, and focused pull requests are welcome. Use synthetic camera names and sample data, keep installation configuration out of Git, and run the tests before submitting. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE). FFmpeg, its codecs, and SecuritySpy are separate products with their own licenses.
