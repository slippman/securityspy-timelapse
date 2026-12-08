#!/usr/bin/env python3
"""Collect SecuritySpy JPEGs and publish recoverable time-lapse movies."""
import argparse
import contextlib
from datetime import datetime, date, timedelta
import fcntl
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo
from .status_output import Terminal, duration, size_text

PROJECT = Path(__file__).resolve().parents[2]
VARIANTS = {'all': 0, 'minute': 60, 'five-minute': 300}
LABEL_PREFIX = 'local.sstl'
RENDER_HOURS = (0,)


def latest_render_slot(timestamp, zone=None):
    """Most recent calendar trigger in the Mac's timezone, independent of TZ."""
    if zone is None:
        with Path('/etc/localtime').open('rb') as stream:
            zone = ZoneInfo.from_file(stream)
    local = datetime.fromtimestamp(timestamp, zone)
    slots = [datetime.combine(local.date() - timedelta(days=day),
                              datetime.min.time(), zone).replace(hour=hour, minute=5, fold=fold)
             for day in (0, 1) for hour in RENDER_HOURS for fold in (0, 1)]
    return max(slot.timestamp() for slot in slots
               if slot.timestamp() <= timestamp
               and datetime.fromtimestamp(slot.timestamp(), zone).replace(tzinfo=None) == slot.replace(tzinfo=None))


def read_json(path, default=None):
    if not Path(path).exists():
        return default
    return json.loads(Path(path).read_text())


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def local_time_text(timestamp, zone):
    local = datetime.fromtimestamp(timestamp, zone)
    return f"{local:%b} {local.day}, {local.year} at {local.hour % 12 or 12}:{local:%M %p %Z}"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def same_file_bytes(a, b):
    if a.stat().st_size != b.stat().st_size:
        return False
    def sha(p):
        h = hashlib.sha256()
        with p.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                h.update(chunk)
        return h.digest()
    return sha(a) == sha(b)


def capture_time(path, tz):
    match = re.match(r'^(\d{2}-\d{2}-\d{4} \d{1,2}-\d{2}-\d{2} [AP]M) ', path.name)
    if not match:
        raise ValueError('Unrecognized capture date/time in ' + path.name)
    naive = datetime.strptime(match[1], '%m-%d-%Y %I-%M-%S %p')
    # During a repeated DST hour, the original capture mtime disambiguates the fold.
    options = [naive.replace(tzinfo=tz, fold=fold).timestamp() for fold in (0, 1)]
    return min(options, key=lambda stamp: abs(stamp - path.stat().st_mtime))


def identity(path, base, tz):
    stat = path.stat()
    return {'path': str(path.relative_to(base)), 'size': stat.st_size,
            'mtime_ns': stat.st_mtime_ns, 'time': capture_time(path, tz)}


def choose_frames(frames, interval):
    if not interval:
        return frames
    chosen, used = [], set()
    for item in frames:
        bucket = int(item['time'] // interval)
        if bucket not in used:
            chosen.append(item)
            used.add(bucket)
    return chosen


class App:
    def __init__(self, config, config_path=None, dry_run=False, render_threads=None):
        self.cfg = config
        self.encoder = config.get('encoder', 'libx265')
        if self.encoder not in ('libx265', 'hevc_videotoolbox'):
            raise ValueError('encoder must be libx265 or hevc_videotoolbox.')
        self.video_bitrate = config.get('video_bitrate', 24_000_000)
        if not isinstance(self.video_bitrate, int) or isinstance(self.video_bitrate, bool) or self.video_bitrate < 1:
            raise ValueError('video_bitrate must be a positive integer in bits per second.')
        self.render_threads = config['threads'] if render_threads is None else render_threads
        if not isinstance(self.render_threads, int) or self.render_threads < 1:
            raise ValueError('Encoder worker count must be a positive integer.')
        self.config_path = Path(config_path or PROJECT / 'config.json').resolve()
        self.root = Path(config['output_root'])
        self.source = Path(config['source_root'])
        self.state = Path(config.get('state_directory', PROJECT / 'state'))
        self.zone = ZoneInfo(config.get('timezone', 'UTC'))
        self.now = time.time
        self.dry_run = dry_run
        self.include_today = True
        self.errors = []
        self.render_deadline = None
        self.log = logging.getLogger('timelapse.' + str(id(self)))
        self.log.setLevel(logging.INFO)
        self.log.propagate = False
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter('%(message)s'))
        self.log.addHandler(console)
        # Runtime worker overrides are not part of cache identity: they change
        # execution capacity, not the requested movie contents or quality.
        self.profile = {key: config[key] for key in ('fps', 'crf', 'preset', 'threads', 'width', 'height')}
        if self.encoder == 'hevc_videotoolbox':
            self.profile = {key: config[key] for key in ('fps', 'width', 'height')}
            self.profile.update(encoder=self.encoder, video_bitrate=self.video_bitrate, bframes=0)
        self.encoding = digest(self.profile)

    def mounted(self):
        volume = Path(self.cfg['volume_path'])
        if not volume.is_dir() or not self.source.is_dir():
            raise RuntimeError('The configured volume or source folder is unavailable; no folders were created.')
        expected = self.cfg.get('volume_uuid')
        if expected:
            result = subprocess.run(['/usr/sbin/diskutil', 'info', '-plist', str(volume)],
                                    capture_output=True, check=True)
            info = plistlib.loads(result.stdout)
            if info.get('VolumeUUID', '').upper() != expected.upper():
                raise RuntimeError('The mounted volume does not match the configured volume identity.')
        if os.stat(volume).st_dev != os.stat(self.source).st_dev:
            raise RuntimeError('Source folder is not on the expected volume.')

    def setup_logging(self):
        if self.dry_run:
            return
        self.state.mkdir(parents=True, exist_ok=True)
        local = self.state.parent / 'logs'
        local.mkdir(exist_ok=True)
        for target in [local / 'timelapse.log'] + ([self.root / 'timelapse.log'] if self.root.is_dir() else []):
            handler = RotatingFileHandler(target, maxBytes=10_000_000, backupCount=5)
            handler.setFormatter(logging.Formatter('%(message)s'))
            self.log.addHandler(handler)

    def say(self, message):
        stamp = datetime.fromtimestamp(self.now(), self.zone).strftime('%Y-%m-%d %H:%M:%S %Z')
        self.log.info(stamp + ' ' + ('DRY RUN: ' if self.dry_run else '') + message.replace('\n', ' '))

    def fail(self, message):
        self.errors.append(str(message))
        self.say(str(message))

    @contextlib.contextmanager
    def lock(self, command, wait_seconds=0):
        self.state.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + wait_seconds
        announced_wait = False
        with (self.state / (command + '.lock')).open('a') as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not wait_seconds:
                        self.say(command.capitalize() + ' is already running; this invocation was skipped.')
                        yield False
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f'Timed out waiting for {command}; no new render was started.')
                    if not announced_wait:
                        self.say('Waiting for the active ' + command + ' job before continuing.')
                        announced_wait = True
                    time.sleep(min(0.25, remaining))
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def camera_dir(self, name):
        return self.root / name

    def work(self, name):
        return self.root / '.work' / name

    def day_manifest(self, name, day):
        return self.work(name) / 'days' / day / 'manifest.json'

    def move(self, source, destination):
        if self.dry_run:
            return True
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            raise RuntimeError('Refusing to move a symbolic link: ' + str(source))
        if os.stat(source.parent).st_dev != os.stat(destination.parent).st_dev:
            raise RuntimeError('Collection requires source and destination on the same filesystem.')
        if destination.exists():
            if same_file_bytes(source, destination):
                source.unlink()  # Complete a previously interrupted, identical move.
                return True
            quarantine = destination.parent.parent.parent / 'Quarantine' / destination.parent.name
            quarantine.mkdir(parents=True, exist_ok=True)
            destination = quarantine / (destination.stem + '.collision-' + str(time.time_ns()) + destination.suffix)
            source.rename(destination)
            self.fail('Isolated conflicting image at ' + str(destination) + '; the existing image was preserved.')
            return False
        source.rename(destination)
        return True

    def collect(self):
        self.mounted()
        for name, relative_source in self.cfg['cameras'].items():
            source = self.source / relative_source
            moved = thumbs = 0
            day_states = {}
            try:
                if not source.is_dir():
                    self.fail('Could not find ' + str(source) + '; will retry.')
                    continue
                candidates = []
                for day_dir in sorted(source.iterdir()):
                    if not day_dir.is_dir() or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day_dir.name):
                        continue
                    for item in day_dir.iterdir():
                        if item.is_file() and not item.is_symlink() and item.suffix.lower() == '.jpg' and not item.name.startswith('.'):
                            stat = item.stat()
                            if self.now() - stat.st_mtime >= self.cfg['minimum_age_seconds']:
                                candidates.append((item, stat.st_size, stat.st_mtime_ns))
                if candidates and not self.dry_run:
                    time.sleep(self.cfg['stability_seconds'])
                for item, size, modified in candidates:
                    try:
                        stat = item.stat()
                        if (stat.st_size, stat.st_mtime_ns) != (size, modified):
                            continue
                        stamp = capture_time(item, self.zone)
                        day = datetime.fromtimestamp(stamp, self.zone).date().isoformat()
                        if day not in day_states:
                            day_states[day] = read_json(self.day_manifest(name, day), {})
                        manifest = day_states[day]
                        archived = self.camera_dir(name) / 'Source Images'
                        if manifest.get('cleanup') in ('pending', 'complete'):
                            destination = archived / 'Late Recovery' / day / item.name
                            self.fail('Preserved late image for an already retired source day: ' + item.name)
                        else:
                            destination = archived / day / item.name
                        if self.move(item, destination):
                            moved += 1
                        thumbnail = item.with_name('.' + item.name + '.thm')
                        if thumbnail.is_file() and not thumbnail.is_symlink() and self.now() - thumbnail.stat().st_mtime >= self.cfg['minimum_age_seconds']:
                            self.move(thumbnail, destination.with_name(thumbnail.name))
                            thumbs += 1
                    except (OSError, ValueError) as exc:
                        self.fail('Could not collect ' + item.name + ': ' + str(exc) + '; will retry.')
                # SecuritySpy can write its thumbnail after the JPEG has already moved.
                for thumbnail in source.glob('????-??-??/.*.jpg.thm'):
                    original_name = thumbnail.name[1:-4]
                    destination_dir = self.camera_dir(name) / 'Source Images' / thumbnail.parent.name
                    if (destination_dir / original_name).is_file() and not thumbnail.is_symlink() and self.now() - thumbnail.stat().st_mtime >= self.cfg['minimum_age_seconds']:
                        self.move(thumbnail, destination_dir / thumbnail.name)
                        thumbs += 1
                self.say(f'{"Would move" if self.dry_run else "Moved"} {moved} {name} images and {thumbs} matching thumbnails into Source Images.')
            except Exception as exc:
                self.fail(f'Could not collect {name}: {exc}; other cameras will continue.')

    def run_ffmpeg(self, arguments):
        remaining = max(1, self.render_deadline - time.monotonic()) if self.render_deadline else 14400
        result = subprocess.run([self.cfg['ffmpeg'], '-hide_banner', '-nostdin'] + arguments,
                                capture_output=True, text=True, timeout=remaining)
        if result.returncode:
            raise RuntimeError(result.stderr[-2000:].replace('\n', ' '))
        return result

    def verify(self, path, expected, full=False):
        if full:
            result = self.run_ffmpeg(['-v', 'error', '-xerror', '-threads', '2', '-i', str(path),
                '-map', '0:v:0', '-an', '-fps_mode', 'passthrough', '-progress', 'pipe:1', '-nostats', '-f', 'null', '-'])
            counts = re.findall(r'^frame=(\d+)$', result.stdout, re.MULTILINE)
            count = int(counts[-1]) if counts else 0
        else:
            result = self.run_ffmpeg(['-v', 'error', '-xerror', '-i', str(path), '-map', '0:v:0', '-an',
                                     '-c:v', 'copy', '-f', 'framecrc', '-'])
            count = sum(bool(line) and not line.startswith('#') for line in result.stdout.splitlines())
        if count != expected:
            raise RuntimeError(f'Frame count mismatch for {path.name}: expected {expected}, found {count}.')

    @contextlib.contextmanager
    def staging(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.build-', dir=directory) as temp:
            yield Path(temp)

    @staticmethod
    def jpeg_dimensions(path):
        with path.open('rb') as stream:
            if stream.read(2) != b'\xff\xd8':
                raise RuntimeError('Invalid JPEG header: ' + path.name)
            while True:
                prefix = stream.read(1)
                if not prefix:
                    raise RuntimeError('Missing JPEG dimensions: ' + path.name)
                if prefix != b'\xff':
                    continue
                code = stream.read(1)
                while code == b'\xff':
                    code = stream.read(1)
                if not code:
                    raise RuntimeError('Incomplete JPEG header: ' + path.name)
                marker = code[0]
                if marker in (0x00, 0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
                    continue
                raw = stream.read(2)
                if len(raw) != 2:
                    raise RuntimeError('Incomplete JPEG segment: ' + path.name)
                length = int.from_bytes(raw, 'big') - 2
                if length < 0:
                    raise RuntimeError('Invalid JPEG segment: ' + path.name)
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    data = stream.read(5)
                    if len(data) != 5:
                        raise RuntimeError('Incomplete JPEG dimensions: ' + path.name)
                    return int.from_bytes(data[3:5], 'big'), int.from_bytes(data[1:3], 'big')
                stream.seek(length, 1)

    def encoder_options(self, frame_count):
        if self.encoder == 'hevc_videotoolbox':
            # Fail rather than silently falling back to an expensive software encode.
            # A consistent no-B-frame stream keeps independent sections joinable.
            return ['-c:v', self.encoder, '-allow_sw', '0', '-b:v', str(self.video_bitrate), '-bf', '0']
        return ['-c:v', 'libx265', '-preset', self.cfg['preset'], '-crf', str(self.cfg['crf']),
                '-x265-params', f"pools={self.render_threads}:frame-threads=1:log-level=error:level-idc=5.1"
                + (':bframes=0' if frame_count < 64 else '')]

    def normalize_part(self, part):
        """Convert an incompatible cached movie once before joining it with new sections."""
        if part.get('encoding') == self.encoding or (self.encoder == 'libx265' and 'encoding' not in part):
            return part
        source = Path(part['path'])
        if source.is_symlink() or not source.resolve().is_relative_to(self.root.resolve()):
            raise RuntimeError('Refusing to convert a cached movie outside the output folder.')
        stat = source.stat()
        if stat.st_size != part['size']:
            raise RuntimeError('Cached movie changed before conversion: ' + str(source))
        identity = {'source': str(source), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
                    'frames': part['frames'], 'encoding': self.encoding}
        cache = self.root / '.work' / 'normalized'
        target = cache / (digest(identity) + '.mp4')
        manifest = target.with_suffix('.json')
        saved = read_json(manifest, {})
        if saved.get('identity') == identity and target.is_file() and not target.is_symlink() and target.stat().st_size == saved.get('size'):
            return saved
        started = time.monotonic()
        self.say('Converting legacy cached movie ' + str(source.relative_to(self.root)) + ' for ' + self.encoder + ' encoding.')
        with self.staging(cache) as temp:
            output = temp / 'movie.mp4'
            self.run_ffmpeg(['-v', 'error', '-xerror', '-threads', '2', '-i', str(source),
                '-map', '0:v:0', '-an', '-fps_mode', 'passthrough', *self.encoder_options(part['frames']),
                '-pix_fmt', 'yuv420p', '-tag:v', 'hvc1', '-movflags', '+faststart', str(output)])
            self.verify(output, part['frames'], full=True)
            if source.stat().st_size != stat.st_size or source.stat().st_mtime_ns != stat.st_mtime_ns:
                raise RuntimeError('Cached movie changed during conversion; original movie preserved.')
            os.replace(output, target)
        result = {'identity': identity, 'path': str(target), 'size': target.stat().st_size,
                  'frames': part['frames'], 'encoding': self.encoding}
        atomic_json(manifest, result)
        self.say(f'Converted legacy cached movie in {time.monotonic() - started:.1f} seconds; original preserved.')
        return result

    def cleanup_normalized_cache(self):
        cache = self.root / '.work' / 'normalized'
        for manifest in cache.glob('*.json'):
            if manifest.is_symlink():
                continue
            record = read_json(manifest, {})
            original = record.get('identity', {})
            source = Path(original.get('source', ''))
            valid = source.is_file() and not source.is_symlink()
            if valid:
                stat = source.stat()
                valid = (stat.st_size == original.get('size') and stat.st_mtime_ns == original.get('mtime_ns')
                         and original.get('encoding') == self.encoding)
            if not valid:
                target = manifest.with_suffix('.mp4')
                if not target.is_symlink():
                    target.unlink(missing_ok=True)
                manifest.unlink()
                self.say('Removed obsolete hardware-conversion cache ' + target.name + '.')

    def encode(self, frames, destination):
        for item in frames:
            dimensions = self.jpeg_dimensions(self.root / item['path'])
            if dimensions != (self.cfg['width'], self.cfg['height']):
                raise RuntimeError(f'Capture resolution changed to {dimensions}; expected configured resolution; sources preserved.')
        started = time.monotonic()
        self.say(f'Building {destination.relative_to(self.root)} from {len(frames)} images.')
        with self.staging(destination.parent) as temp:
            for index, item in enumerate(frames):
                (temp / f'{index:06d}.jpg').symlink_to(self.root / item['path'])
            output = temp / 'movie.mp4'
            self.run_ffmpeg(['-v', 'error', '-xerror', '-threads', '2', '-framerate', str(self.cfg['fps']),
                '-i', str(temp / '%06d.jpg'), '-frames:v', str(len(frames)), '-an',
                '-fps_mode', 'passthrough', *self.encoder_options(len(frames)),
                '-pix_fmt', 'yuv420p', '-tag:v', 'hvc1', '-movflags', '+faststart', str(output)])
            self.verify(output, len(frames), full=True)
            action = 'Updated' if destination.exists() else 'Created'
            os.replace(output, destination)
        self.say(f'{action} {destination.relative_to(self.root)} from {len(frames)} images; size {destination.stat().st_size / 1e6:.2f} MB; took {time.monotonic() - started:.1f} seconds.')

    def quarantine_bad(self, frames):
        bad = []
        for item in frames:
            source = self.root / item['path']
            try:
                result = self.run_ffmpeg(['-v', 'error', '-xerror', '-threads', '1', '-i', str(source),
                                          '-frames:v', '1', '-f', 'null', '-'])
            except RuntimeError:
                destination = source.parent.parent / 'Quarantine' / source.parent.name / source.name
                self.move(source, destination)
                self.fail('Skipped unreadable image and preserved it at ' + str(destination))
                bad.append(item)
        return bad

    def build_hour(self, name, key, frames):
        directory = self.work(name) / 'hours' / key
        manifest_path = directory / 'manifest.json'
        fingerprint = digest({'profile': self.profile, 'frames': frames})
        prior = read_json(manifest_path, {})
        reusable = (len(prior.get('outputs', {})) == 3 and all(
            Path(x['path']).is_file() and Path(x['path']).stat().st_size == x['size']
            for x in prior.get('outputs', {}).values()))
        # Legacy software sections can be converted from video when assembling;
        # there is no need to decode/re-encode every original JPEG during migration.
        legacy = (self.encoder == 'hevc_videotoolbox' and prior.get('sources') == frames
                  and all('encoding' not in x for x in prior.get('outputs', {}).values()))
        if reusable and (prior.get('fingerprint') == fingerprint or legacy):
            return prior
        outputs = {}
        try:
            for variant, interval in VARIANTS.items():
                selected = choose_frames(frames, interval)
                target = directory / (variant + '.mp4')
                section_manifest = directory / (variant + '.json')
                section_signature = digest({'profile': self.profile, 'frames': selected})
                cached = read_json(section_manifest, {})
                if not (target.is_file() and cached.get('fingerprint') == section_signature
                        and cached.get('size') == target.stat().st_size):
                    self.encode(selected, target)
                    atomic_json(section_manifest, {'fingerprint': section_signature, 'size': target.stat().st_size,
                                                   'frames': len(selected), 'path': str(target)})
                outputs[variant] = {'path': str(target), 'frames': len(selected), 'size': target.stat().st_size, 'encoding': self.encoding}
        except RuntimeError as exc:
            # A busy/unavailable hardware session says nothing about JPEG health.
            # Fail promptly instead of launching one diagnostic decode per image.
            if self.encoder == 'hevc_videotoolbox' and any(message in str(exc).lower()
                    for message in ('cannot create compression session', 'hardware encoder may be busy')):
                raise
            bad = self.quarantine_bad(frames)
            if bad:
                valid = [item for item in frames if item not in bad]
                if valid:
                    return self.build_hour(name, key, valid)
            raise
        result = {'fingerprint': fingerprint, 'sources': frames, 'outputs': outputs}
        atomic_json(manifest_path, result)
        return result

    def assemble(self, parts, destination, fingerprint):
        source_fingerprint = fingerprint
        if self.encoder == 'hevc_videotoolbox':
            fingerprint = digest([fingerprint, self.encoding])
        manifest_path = destination.with_name('.' + destination.name + '.manifest.json')
        previous = read_json(manifest_path, {})
        expected = sum(p['frames'] for p in parts)
        if not expected:
            return None
        if destination.is_file() and previous.get('fingerprint') == fingerprint and previous.get('size') == destination.stat().st_size:
            return previous
        started = time.monotonic()
        parts = [self.normalize_part(part) for part in parts]
        with self.staging(destination.parent) as temp:
            listing = temp / 'inputs.txt'
            listing.write_text(''.join("file '" + str(Path(p['path']).resolve()).replace("'", "'\\''") + "'\n" for p in parts))
            output = temp / 'movie.mp4'
            self.run_ffmpeg(['-v', 'error', '-xerror', '-f', 'concat', '-safe', '0', '-i', str(listing),
                             '-map', '0:v:0', '-an', '-c:v', 'copy', '-tag:v', 'hvc1', '-movflags', '+faststart', str(output)])
            self.verify(output, expected)
            action = 'Updated' if destination.exists() else 'Created'
            os.replace(output, destination)
        result = {'fingerprint': fingerprint, 'source_fingerprint': source_fingerprint,
                  'encoding': self.encoding, 'frames': expected, 'size': destination.stat().st_size,
                  'path': str(destination), 'updated': self.now(),
                  'assembly_seconds': time.monotonic() - started}
        atomic_json(manifest_path, result)
        self.say(f'{action} {destination.relative_to(self.root)} from {expected} frames; size {result["size"] / 1e6:.2f} MB; took {time.monotonic() - started:.1f} seconds.')
        return result

    def raw_days(self, name):
        base = self.camera_dir(name) / 'Source Images'
        result = {}
        if not base.exists():
            return result
        for folder in sorted(base.iterdir()):
            if not folder.is_dir() or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', folder.name):
                continue
            frames = []
            for p in folder.glob('*.jpg'):
                if not p.name.startswith('.') and not p.is_symlink():
                    try:
                        frames.append(identity(p, self.root, self.zone))
                    except (ValueError, OSError) as exc:
                        self.fail(f'Could not read capture time for {p}: {exc}; preserved for investigation.')
            if frames:
                result[folder.name] = sorted(frames, key=lambda x: (x['time'], x['path']))
        return result

    def build_day(self, name, day, frames, today):
        manifest_path = self.day_manifest(name, day)
        prior = read_json(manifest_path, {})
        if prior.get('cleanup') in ('pending', 'complete'):
            known = {item['path'] for item in prior.get('sources', [])}
            late = [item for item in frames if prior.get('cleanup') == 'complete' or item['path'] not in known]
            for item in late:
                source = self.root / item['path']
                target = self.camera_dir(name) / 'Source Images' / 'Late Recovery' / day / source.name
                self.move(source, target)
            if late:
                self.fail(f'Preserved {len(late)} late {name} images for retired day {day} in Late Recovery; existing movie preserved.')
            return
        outputs = prior.get('outputs', {})
        daily_path = self.camera_dir(name) / 'Daily' / (day + '.mp4')
        if (day < today and prior.get('source_signature') == digest(frames)
                and len(outputs) == 3 and outputs.get('all', {}).get('path') == str(daily_path)
                and all(Path(x['path']).is_file() and Path(x['path']).stat().st_size == x['size']
                        for x in outputs.values())):
            # A completed day's content has not changed. Preserve its daily movie;
            # weekly/monthly assembly will normalize its sampled videos if needed.
            return
        hours = {}
        for item in frames:
            key = datetime.fromtimestamp(item['time'], self.zone).strftime('%Y-%m-%d/%H%z')
            hours.setdefault(key, []).append(item)
        # Offset-qualified names keep repeated hours separate, but their text
        # order is not chronological in every timezone.
        ordered_hours = sorted(hours.items(), key=lambda group: min(item['time'] for item in group[1]))
        records = [self.build_hour(name, key, items) for key, items in ordered_hours]
        # A corrupted JPEG may have been quarantined while building the sections.
        actual_sources = sorted([item for record in records for item in record['sources']], key=lambda x: (x['time'], x['path']))
        source_signature = digest(actual_sources)
        signature = digest([record['fingerprint'] for record in records])
        outputs = {}
        for variant in VARIANTS:
            if variant == 'all' and day < today:
                target = self.camera_dir(name) / 'Daily' / (day + '.mp4')
            else:
                target = manifest_path.parent / (variant + '.mp4')
            parts = [record['outputs'][variant] for record in records]
            outputs[variant] = self.assemble(parts, target, signature + ':' + variant)
        atomic_json(manifest_path, {'date': day, 'fingerprint': signature, 'source_signature': source_signature,
            'sources': actual_sources, 'source_count': len(actual_sources),
            'first_capture': actual_sources[0]['time'], 'last_capture': actual_sources[-1]['time'],
            'outputs': outputs, 'cleanup': None, 'updated': self.now()})
        if day < today:
            # The dated Daily movie supersedes the previous working daily assembly.
            redundant = manifest_path.parent / 'all.mp4'
            if redundant.exists():
                redundant.unlink()
                redundant.with_name('.' + redundant.name + '.manifest.json').unlink(missing_ok=True)

    def rollups(self, name, today):
        manifests = []
        for path in sorted((self.work(name) / 'days').glob('*/manifest.json')):
            record = read_json(path)
            if record and not self.include_today and record['date'] >= today:
                continue
            if not record or len(record.get('outputs', {})) != 3 or not all(x and (x.get('cache_retired') or (Path(x['path']).is_file() and Path(x['path']).stat().st_size == x['size'])) for x in record['outputs'].values()):
                raise RuntimeError('A saved daily assembly is missing or changed: ' + str(path) + '; previews preserved until repaired.')
            manifests.append(record)
        daily = {record['date']: record for record in manifests}
        yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        for day, movie, enabled in [(yesterday, 'Yesterday.mp4', True), (today, 'Today.mp4', self.include_today)]:
            if enabled and day in daily:
                record = daily[day]
                path = self.camera_dir(name) / movie
                preview = self.assemble([record['outputs']['all']], path, digest([movie, day, record['fingerprint']]))
                if preview and preview.get('capture_date') != day:
                    atomic_json(path.with_name('.' + path.name + '.manifest.json'), {**preview, 'capture_date': day})
            elif enabled and movie == 'Yesterday.mp4':
                self.say(f'No captures for {yesterday} on {name}; Yesterday preview left unchanged.')
        weekly, monthly = {}, {}
        for record in manifests:
            day = date.fromisoformat(record['date'])
            monday = (day - timedelta(days=day.weekday())).isoformat()
            weekly.setdefault(monday, []).append(record)
            monthly.setdefault(record['date'][:7], []).append(record)
        current = date.fromisoformat(today)
        current_week = (current - timedelta(days=current.weekday())).isoformat()
        for kind, groups, variant, present, preview in [
            ('Weekly', weekly, 'minute', current_week, 'This Week.mp4'),
            ('Monthly', monthly, 'five-minute', today[:7], 'This Month.mp4')]:
            for period, records in sorted(groups.items()):
                signature = digest([kind, period, [record['fingerprint'] for record in records]])
                target = self.camera_dir(name) / preview if period == present else self.camera_dir(name) / kind / ((('Week of ' + period) if kind == 'Weekly' else period) + '.mp4')
                if any(record['outputs'][variant].get('cache_retired') for record in records):
                    saved = read_json(target.with_name('.' + target.name + '.manifest.json'), {})
                    if not target.is_file() or saved.get('source_fingerprint', saved.get('fingerprint')) != signature or saved.get('size') != target.stat().st_size:
                        raise RuntimeError('Archived movie is missing or changed after cache retirement: ' + str(target))
                    continue
                self.assemble([record['outputs'][variant] for record in records], target, signature)

    def cleanup(self, name, today):
        retention = self.cfg.get('source_retention_hours', self.cfg.get('source_retention_days', 7) * 24)
        cutoff = self.now() - retention * 3600
        for manifest_path in sorted((self.work(name) / 'days').glob('*/manifest.json')):
            record = read_json(manifest_path)
            if record.get('last_capture', self.now()) > cutoff:
                continue
            if not record['outputs']['all']['path'].endswith('/Daily/' + record['date'] + '.mp4'):
                continue
            try:
                if record.get('cleanup') == 'complete':
                    self.remove_retired_hour_cache(name, record['date'])
                    continue
                for output in record['outputs'].values():
                    p = Path(output['path'])
                    if not p.is_file() or p.stat().st_size != output['size']:
                        raise RuntimeError('a verified movie is missing or has changed')
                    self.verify(p, output['frames'], full=True)
                raw = self.raw_days(name).get(record['date'], [])
                if record.get('cleanup') != 'pending' and digest(raw) != record['source_signature']:
                    self.fail(f'Kept {name} source images for {record["date"]}: sources changed after verification.')
                    continue
                # Persist this before deletion so a crash cannot cause an incomplete rebuild.
                record['cleanup'] = 'pending'
                atomic_json(manifest_path, record)
                removed = 0
                for item in record['sources']:
                    p = self.root / item['path']
                    allowed = self.camera_dir(name) / 'Source Images' / record['date']
                    if p.is_symlink() or p.parent.resolve() != allowed.resolve():
                        raise RuntimeError('source cleanup encountered a path outside its owned day folder')
                    if p.exists():
                        stat = p.stat()
                        if (stat.st_size, stat.st_mtime_ns) != (item['size'], item['mtime_ns']):
                            raise RuntimeError('a source image changed; remaining images preserved')
                        p.unlink()
                        removed += 1
                    p.with_name('.' + p.name + '.thm').unlink(missing_ok=True)
                record['cleanup'] = 'complete'
                record['source_count'] = record.get('source_count', len(record['sources']))
                record['sources'] = []  # Keep the audit digest/count, not millions of retired source entries.
                atomic_json(manifest_path, record)
                self.remove_retired_hour_cache(name, record['date'])
                folder = self.camera_dir(name) / 'Source Images' / record['date']
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
                self.say(f'Removed {removed} {name} source images for {record["date"]} after {retention:g}-hour retention and successful movie verification.')
            except Exception as exc:
                self.fail(f'Could not finish source cleanup for {name} {record["date"]}: {exc}; will retry.')

    def remove_retired_hour_cache(self, name, day):
        # A durable source-retirement marker must not suppress retries when a
        # crash or a filesystem error interrupts this separate cache deletion.
        cache = self.work(name) / 'hours' / day
        if cache.is_symlink():
            raise RuntimeError('Refusing to remove a symbolic-link hourly cache: ' + str(cache))
        if cache.exists():
            shutil.rmtree(cache)
            self.say('Removed retired hourly cache ' + str(cache.relative_to(self.root)) + '.')

    def cleanup_sampled_caches(self, name, today):
        """Retire sampled pieces only after their completed period is verified."""
        paths = sorted((self.work(name) / 'days').glob('*/manifest.json'))
        records = [(path, read_json(path)) for path in paths]
        current = date.fromisoformat(today)
        current_week = (current - timedelta(days=current.weekday())).isoformat()
        retention = self.cfg.get('source_retention_hours', self.cfg.get('source_retention_days', 7) * 24)
        for kind, variant, present in [('Weekly', 'minute', current_week), ('Monthly', 'five-minute', today[:7])]:
            groups = {}
            for path, record in records:
                day = date.fromisoformat(record['date'])
                period = (day - timedelta(days=day.weekday())).isoformat() if kind == 'Weekly' else record['date'][:7]
                groups.setdefault(period, []).append((path, record))
            for period, group in groups.items():
                if period >= present:
                    continue
                # Keep every sampled input until the whole period is immutable.
                # Otherwise a late capture for a younger day could invalidate an
                # archive whose older input pieces have already been deleted.
                if not all(record.get('cleanup') == 'complete'
                           and record.get('last_capture', self.now()) <= self.now() - retention * 3600
                           for _, record in group):
                    continue
                eligible = [(path, record) for path, record in group
                            if not record['outputs'][variant].get('cache_retired')]
                if not eligible:
                    continue
                target = self.camera_dir(name) / kind / ((('Week of ' + period) if kind == 'Weekly' else period) + '.mp4')
                saved = read_json(target.with_name('.' + target.name + '.manifest.json'), {})
                signature = digest([kind, period, [record['fingerprint'] for _, record in group]])
                expected = sum(record['outputs'][variant]['frames'] for _, record in group)
                if not target.is_file() or saved.get('source_fingerprint', saved.get('fingerprint')) != signature or saved.get('size') != target.stat().st_size:
                    raise RuntimeError('Kept sampled caches: archived movie is missing or changed: ' + str(target))
                self.verify(target, expected, full=True)
                removed = 0
                for manifest_path, record in eligible:
                    output = record['outputs'][variant]
                    cache = Path(output['path'])
                    expected_path = manifest_path.parent / (variant + '.mp4')
                    if cache != expected_path or cache.is_symlink():
                        raise RuntimeError('Unexpected sampled cache path; preserved: ' + str(cache))
                    # Commit retirement before unlinking, so interrupted deletion is safe.
                    output['cache_retired'] = True
                    atomic_json(manifest_path, record)
                    if cache.is_file():
                        removed += cache.stat().st_size
                        cache.unlink()
                    cache.with_name('.' + cache.name + '.manifest.json').unlink(missing_ok=True)
                self.say(f'Removed {removed / 1e6:.2f} MB of {name} sampled caches after verifying {target.relative_to(self.root)}.')
        # Finish deletions if a previous run stopped after recording retirement.
        for manifest_path, record in records:
            for variant in ('minute', 'five-minute'):
                if record['outputs'][variant].get('cache_retired'):
                    cache = manifest_path.parent / (variant + '.mp4')
                    if not cache.is_symlink():
                        cache.unlink(missing_ok=True)
                        cache.with_name('.' + cache.name + '.manifest.json').unlink(missing_ok=True)

    def remove_interrupted_builds(self):
        parents = [self.root / '.work']
        candidates = list(parents[0].rglob('.build-*')) if parents[0].exists() else []
        for name in self.cfg['cameras']:
            for folder in ['', 'Daily', 'Weekly', 'Monthly']:
                candidates.extend((self.camera_dir(name) / folder).glob('.build-*'))
        for path in candidates:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
                self.say('Removed interrupted temporary build ' + str(path.relative_to(self.root)) + '; source images preserved.')

    def render(self):
        if self.encoder == 'hevc_videotoolbox':
            self.say(f'Render encoder: hardware H.265 at {self.video_bitrate / 1e6:g} Mbps; software worker overrides do not apply.')
        else:
            self.say(f'Render encoder workers: {self.render_threads}; configured default: {self.cfg["threads"]}.')
        # Collect once at the start, not per camera, so the preceding hour's
        # stable final captures are available before either camera is encoded.
        if self.dry_run:
            self.say('Would collect available stable images before rendering.')
            self.collect()
        else:
            with self.lock('collect', wait_seconds=120):
                self.run_job('collect')
        self.mounted()
        if not self.dry_run:
            self.remove_interrupted_builds()
        today = datetime.fromtimestamp(self.now(), self.zone).date().isoformat()
        for name in self.cfg['cameras']:
            self.render_deadline = time.monotonic() + self.cfg['render_budget_seconds'] / len(self.cfg['cameras'])
            failed = False
            camera_started = self.now()
            error_count = len(self.errors)
            timings_path = self.state / 'camera-renders.json'
            timings = read_json(timings_path, {})
            prior_timing = timings.get(name, {})
            if not self.dry_run:
                timings[name] = {**prior_timing, 'started': camera_started, 'running': True}
                atomic_json(timings_path, timings)
            try:
                days = self.raw_days(name)
            except Exception as exc:
                self.fail(f'Could not inspect {name} source images: {exc}; other cameras will continue.')
                days = {}
                failed = True
            for day, frames in days.items():
                if not self.include_today and day >= today:
                    self.say(f'Skipped {name} {day}: current-day movies are built only by manual renders.')
                    continue
                if self.dry_run:
                    self.say(f'Would render {name} {day} from {len(frames)} images at all three sampling rates.')
                    continue
                try:
                    self.build_day(name, day, frames, today)
                except Exception as exc:
                    failed = True
                    self.fail(f'Could not create {name} movies for {day}: {exc}; previous published movies preserved; will retry.')
            if not self.dry_run:
                try:
                    if not failed:
                        self.rollups(name, today)
                    self.cleanup(name, today)
                    if not failed:
                        self.cleanup_sampled_caches(name, today)
                except Exception as exc:
                    self.fail(f'Could not finish {name} previews: {exc}; previous movies preserved; will retry.')
                finished = self.now()
                succeeded = len(self.errors) == error_count
                timings[name] = {**prior_timing, 'started': camera_started, 'finished': finished,
                                 'running': False, 'duration_seconds': finished - camera_started,
                                 'successful': succeeded}
                if succeeded:
                    timings[name].update(last_success=finished, last_success_duration_seconds=finished - camera_started)
                atomic_json(timings_path, timings)
                self.say(f'{name} render finished in {finished - camera_started:.1f} seconds' + (' successfully.' if succeeded else ' with reported problems.'))

        if not self.dry_run:
            self.cleanup_normalized_cache()

    def status(self, agents=None):
        terminal = Terminal()
        print(terminal.paint('SECURITYSPY  /  TIME-LAPSE', 'title'))
        print(terminal.paint(local_time_text(self.now(), self.zone), 'muted'))
        print('Daily at 12:05 AM: Yesterday, Week and Month. Run sstl render to also update Today.')
        if self.encoder == 'hevc_videotoolbox':
            print(terminal.paint(f'Encoder: Hardware H.265 · {self.video_bitrate / 1e6:g} Mbps', 'muted'))
        terminal.heading('Jobs')
        for command in ('collect', 'render'):
            state = read_json(self.state / (command + '-status.json'), {})
            success = state.get('last_success')
            label, style = ('Ready', 'good') if success else ('Waiting for first run', 'warning')
            if state.get('errors'):
                label, style = 'Needs attention', 'error'
            if state.get('running'):
                held = False
                lock = self.state / (command + '.lock')
                if lock.exists():
                    with lock.open('r') as handle:
                        try:
                            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                            fcntl.flock(handle, fcntl.LOCK_UN)
                        except BlockingIOError:
                            held = True
                label, style = ('Running', 'busy') if held else ('Interrupted; will retry', 'warning')
            print('  ' + command.capitalize().ljust(9) + terminal.paint(label, style))
            if agents is not None:
                print('             Schedule: ' + agents[command])
            print('             Last success: ' + (local_time_text(success, self.zone) if success else 'not yet recorded'))
            elapsed = state.get('last_success_duration_seconds')
            if elapsed is None and success and not state.get('running') and not state.get('errors'):
                elapsed = max(0, state.get('finished', success) - state.get('started', success))
            print('             Last successful run took: ' + duration(elapsed))
            if label == 'Running':
                print('             Running for: ' + duration(self.now() - state['started']))
            for error in state.get('errors', []):
                print(terminal.paint('             Attention: ' + error, 'error'))
        # Older movies predate duration metadata; their existing log has the measured time.
        logged = {}
        log_path = self.root / 'timelapse.log'
        if log_path.is_file():
            with log_path.open(errors='replace') as stream:
                for line in stream:
                    match = re.search(r'(?:Created|Updated) (.+?\.mp4) from .*; took ([0-9.]+) seconds\.', line)
                    if match and not match[1].startswith('.work/'):
                        logged[match[1]] = (line[:19], float(match[2]))
        for name in self.cfg['cameras']:
            terminal.heading(name)
            timing = read_json(self.state / 'camera-renders.json', {}).get(name, {})
            if timing.get('running'):
                print('  Camera render started: ' + local_time_text(timing['started'], self.zone) + ' (see Render job state above)')
            if timing.get('last_success'):
                print('  Last successful camera render: ' + duration(timing['last_success_duration_seconds'])
                      + ' · finished ' + local_time_text(timing['last_success'], self.zone))
            else:
                print('  Camera render time: available after the next successful render')
            if timing.get('successful') is False and not timing.get('running'):
                print(terminal.paint('  Last camera attempt failed after ' + duration(timing['duration_seconds']), 'warning'))
            rows = []
            for movie in ('Yesterday.mp4', 'Today.mp4', 'This Week.mp4', 'This Month.mp4'):
                path = self.camera_dir(name) / movie
                if not path.is_file():
                    rows.append((movie, '—', 'Manual only' if movie == 'Today.mp4' else 'Not available yet', '—', '—'))
                    continue
                stat = path.stat()
                age = duration(self.now() - stat.st_mtime) + ' ago'
                metadata = read_json(path.with_name('.' + path.name + '.manifest.json'), {})
                elapsed = metadata.get('assembly_seconds') if metadata.get('size') == stat.st_size else None
                entry = logged.get(f'{name}/{movie}')
                if elapsed is None and entry:
                    try:
                        logged_time = datetime.strptime(entry[0], '%Y-%m-%d %H:%M:%S')
                        movie_time = datetime.fromtimestamp(metadata.get('updated', stat.st_mtime), self.zone).replace(tzinfo=None)
                        if abs((logged_time - movie_time).total_seconds()) < 5:
                            elapsed = entry[1]
                    except ValueError:
                        pass
                capture_date = metadata.get('capture_date')
                captured = datetime.strptime(capture_date, '%Y-%m-%d') if capture_date else None
                label = f'{captured:%b} {captured.day}' if captured else '—'
                rows.append((movie, label, age, size_text(stat.st_size), duration(elapsed)))
            terminal.table(('Movie', 'Captures', 'Updated', 'Size', 'Assembly'), rows)
        print(terminal.paint('\nAssembly includes joining and checking the movie. Full run time includes image encoding.', 'muted'))
        if self.root.is_dir():
            print('Free space: ' + terminal.paint(size_text(shutil.disk_usage(self.root).free), 'good'))
        print('Movies: ' + str(self.root))
        print(terminal.paint('Finished movies are kept until you delete them.', 'muted'))

    def execute(self, command, if_due=False):
        if command == 'render':
            self.include_today = not if_due
        if command == 'status':
            self.status()
            return 0
        if self.dry_run:
            getattr(self, command)()
            return bool(self.errors)
        self.setup_logging()
        with self.lock(command) as acquired:
            if not acquired:
                return 0
            if command == 'render' and if_due:
                prior = read_json(self.state / 'render-status.json', {})
                success = prior.get('last_success')
                if success is not None and success >= latest_render_slot(self.now()):
                    self.say('Render skipped: movies were already updated after the latest scheduled run; waiting for the next scheduled time.')
                    return 0
                self.say('Render catching up: no successful update since the latest scheduled time.')
            return self.run_job(command)

    def run_job(self, command):
        error_start = len(self.errors)
        started = self.now()
        state_path = self.state / (command + '-status.json')
        prior = read_json(state_path, {})
        atomic_json(state_path, {**prior, 'started': started, 'running': True})
        try:
            self.mounted()
            self.root.mkdir(exist_ok=True)
            # Attach the on-drive log after the first successful mount/creation.
            if not any(getattr(h, 'baseFilename', '') == str(self.root / 'timelapse.log') for h in self.log.handlers):
                handler = RotatingFileHandler(self.root / 'timelapse.log', maxBytes=10_000_000, backupCount=5)
                handler.setFormatter(logging.Formatter('%(message)s'))
                self.log.addHandler(handler)
            getattr(self, command)()
        except Exception as exc:
            self.fail(f'{command.capitalize()} failed: {exc}; will retry on its next scheduled run.')
        errors = self.errors[error_start:]
        state = {'started': started, 'finished': self.now(), 'running': False, 'errors': errors,
                 'last_success': self.now() if not errors else prior.get('last_success'),
                 'last_success_duration_seconds': self.now() - started if not errors else prior.get('last_success_duration_seconds')}
        atomic_json(state_path, state)
        self.say(f'{command.capitalize()} finished in {self.now() - started:.1f} seconds with {len(errors)} reported problems.')
        return bool(errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['collect', 'render', 'status'])
    parser.add_argument('--config', type=Path, default=PROJECT / 'config.json')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    app = App(read_json(args.config), args.config, args.dry_run)
    return app.execute(args.command)


if __name__ == '__main__':
    sys.exit(main())
