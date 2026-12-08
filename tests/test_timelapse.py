import copy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from sstl.timelapse import App, atomic_json, read_json, capture_time, choose_frames, digest, identity


class FakeApp(App):
    encodes = 0
    break_encoding = False
    def encode(self, frames, destination):
        if self.break_encoding:
            raise RuntimeError('simulated encoder failure')
        self.encodes += 1
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps({'frames': len(frames)}))
    def quarantine_bad(self, frames):
        return []
    def verify(self, path, expected, full=False):
        if json.loads(path.read_text())['frames'] != expected:
            raise RuntimeError('simulated corrupt movie')
    def assemble(self, parts, destination, fingerprint):
        expected = sum(p['frames'] for p in parts)
        if not expected:
            return None
        destination.parent.mkdir(parents=True, exist_ok=True)
        value = {'fingerprint': fingerprint, 'frames': expected, 'path': str(destination), 'updated': self.now()}
        destination.write_text(json.dumps({'frames': expected}))
        value['size'] = destination.stat().st_size
        atomic_json(destination.with_name('.' + destination.name + '.manifest.json'), value)
        return value


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.source = base / 'Security Spy'
        self.source.mkdir()
        self.cfg = {
            'volume_path': str(base), 'volume_uuid': None,
            'source_root': str(self.source), 'output_root': str(self.source / 'Timelapse'),
            'state_directory': str(base / 'state'), 'timezone': 'America/New_York',
            'cameras': {'Camera One': 'Camera One - HD', 'Camera Two': 'Camera Two - HD'},
            'ffmpeg': shutil.which('ffmpeg') or 'ffmpeg', 'fps': 30, 'crf': 24, 'preset': 'medium',
            'threads': 1, 'width': 320, 'height': 240, 'minimum_age_seconds': 30,
            'stability_seconds': 0, 'source_retention_days': 7, 'render_budget_seconds': 120,
        }
        for folder in self.cfg['cameras'].values():
            (self.source / folder).mkdir()
        self.app = FakeApp(self.cfg)
        self.clock = datetime(2026, 12, 10, 12, tzinfo=self.app.zone).timestamp()
        self.app.now = lambda: self.clock

    def test_automated_render_skips_recent_success_without_rewriting_status(self):
        status = self.app.state / 'render-status.json'
        original = {'last_success': self.clock - 10, 'errors': []}
        atomic_json(status, original)
        with patch('sstl.timelapse.latest_render_slot', return_value=self.clock - 60), patch.object(self.app, 'run_job') as run:
            self.assertEqual(self.app.execute('render', if_due=True), 0)
        run.assert_not_called()
        self.assertEqual(read_json(status), original)

    def test_automated_render_catches_up_missing_or_failed_updates(self):
        for prior in ({}, {'last_success': self.clock - 3600},
                      {'last_success': None, 'errors': ['volume unavailable']}):
            with self.subTest(prior=prior):
                atomic_json(self.app.state / 'render-status.json', prior)
                with patch('sstl.timelapse.latest_render_slot', return_value=self.clock - 60), patch.object(self.app, 'run_job', return_value=0) as run:
                    self.assertEqual(self.app.execute('render', if_due=True), 0)
                run.assert_called_once_with('render')

    def test_manual_render_does_not_check_schedule(self):
        with patch('sstl.timelapse.latest_render_slot') as slot, patch.object(self.app, 'run_job', return_value=0) as run:
            self.assertEqual(self.app.execute('render'), 0)
        slot.assert_not_called()
        run.assert_called_once_with('render')

    def test_daily_due_check_is_stable_across_dst_changes(self):
        from sstl.timelapse import latest_render_slot
        zone = ZoneInfo('America/Denver')
        now = datetime(2026, 11, 1, 1, 10, tzinfo=zone, fold=1)
        expected = datetime(2026, 11, 1, 0, 5, tzinfo=zone)
        self.assertEqual(latest_render_slot(now.timestamp(), zone), expected.timestamp())
        now = datetime(2026, 3, 8, 3, 2, tzinfo=zone)
        expected = datetime(2026, 3, 8, 0, 5, tzinfo=zone)
        self.assertEqual(latest_render_slot(now.timestamp(), zone), expected.timestamp())

    def test_latest_render_slot_before_at_and_after_triggers_and_dst(self):
        from sstl.timelapse import latest_render_slot
        zone = ZoneInfo('America/Denver')
        cases = [
            ('2026-12-03T00:04:59', '2026-12-02T00:05:00'),
            ('2026-12-03T00:05:00', '2026-12-03T00:05:00'),
            ('2026-12-03T08:04:59', '2026-12-03T00:05:00'),
            ('2026-12-03T10:22:00', '2026-12-03T00:05:00'),
            ('2026-12-03T16:05:00', '2026-12-03T00:05:00'),
            ('2026-03-08T08:04:59', '2026-03-08T00:05:00'),
            ('2026-11-01T08:05:00', '2026-11-01T00:05:00'),
        ]
        for now, expected in cases:
            with self.subTest(now=now):
                timestamp = lambda value: datetime.fromisoformat(value).replace(tzinfo=zone).timestamp()
                self.assertEqual(latest_render_slot(timestamp(now), zone), timestamp(expected))

    def test_scheduled_run_builds_yesterday_without_today(self):
        self.image(day='2026-12-09')
        self.image(day='2026-12-10')
        self.assertEqual(self.app.execute('render', if_due=True), 0)
        camera = self.app.camera_dir('Camera One')
        self.assertTrue((camera / 'Yesterday.mp4').exists())
        self.assertFalse((camera / 'Today.mp4').exists())
        self.assertFalse(self.app.day_manifest('Camera One', '2026-12-10').exists())
        yesterday = read_json(camera / '.Yesterday.mp4.manifest.json')
        self.assertEqual(yesterday['capture_date'], '2026-12-09')
        self.assertEqual(yesterday['frames'], 1)
        # Week/month omit today's images on a scheduled build.
        self.assertEqual(read_json(camera / '.This Week.mp4.manifest.json')['frames'], 1)

    def test_manual_run_builds_today_and_yesterday(self):
        self.image(day='2026-12-09')
        self.image(day='2026-12-10')
        self.assertEqual(self.app.execute('render'), 0)
        camera = self.app.camera_dir('Camera One')
        self.assertTrue((camera / 'Today.mp4').exists())
        self.assertEqual(read_json(camera / '.Today.mp4.manifest.json')['capture_date'], '2026-12-10')
        self.assertEqual(read_json(camera / '.Yesterday.mp4.manifest.json')['capture_date'], '2026-12-09')
        # Nightly publishing leaves an existing manual Today snapshot alone.
        before = (camera / 'Today.mp4').read_bytes()
        metadata = (camera / '.Today.mp4.manifest.json').read_bytes()
        self.app.include_today = False
        self.app.rollups('Camera One', '2026-12-10')
        self.assertEqual((camera / 'Today.mp4').read_bytes(), before)
        self.assertEqual((camera / '.Today.mp4.manifest.json').read_bytes(), metadata)

    def test_missing_yesterday_preserves_last_good_preview_with_capture_date(self):
        self.image(day='2026-12-09')
        self.app.execute('render', if_due=True)
        camera = self.app.camera_dir('Camera One')
        old = (camera / 'Yesterday.mp4').read_bytes()
        self.app.rollups('Camera One', '2026-12-12')
        self.assertEqual((camera / 'Yesterday.mp4').read_bytes(), old)
        self.assertEqual(read_json(camera / '.Yesterday.mp4.manifest.json')['capture_date'], '2026-12-09')

    def test_scheduled_render_ignores_incomplete_current_day_cache(self):
        self.image(day='2026-12-09'); self.app.collect(); self.app.render()
        atomic_json(self.app.day_manifest('Camera One', '2026-12-10'), {'date': '2026-12-10', 'outputs': {}})
        self.app.include_today = False
        self.app.rollups('Camera One', '2026-12-10')
        self.assertTrue((self.app.camera_dir('Camera One') / 'Yesterday.mp4').exists())

    def image(self, name='Camera One', day='2026-12-10', hour=10, minute=0, second=0, content=b'jpeg', thumbnail=False):
        dt = datetime.fromisoformat(day).replace(hour=hour, minute=minute, second=second, tzinfo=self.app.zone)
        folder = self.source / self.cfg['cameras'][name] / day
        folder.mkdir(exist_ok=True)
        filename = dt.strftime('%m-%d-%Y %I-%M-%S %p ') + self.cfg['cameras'][name] + '.jpg'
        p = folder / filename
        p.write_bytes(content)
        os.utime(p, (dt.timestamp(), dt.timestamp()))
        if thumbnail:
            thumb = p.with_name('.' + p.name + '.thm')
            thumb.write_bytes(b'thumbnail')
            os.utime(thumb, (dt.timestamp(), dt.timestamp()))
        return p

    def test_collect_preserves_names_mtime_and_movies(self):
        p = self.image(thumbnail=True)
        stamp = p.stat().st_mtime_ns
        movie = p.parent / 'motion.m4v'
        movie.write_bytes(b'original')
        index = p.parent / '.FF_Index'
        index.write_bytes(b'index')
        self.app.collect()
        dest = self.app.camera_dir('Camera One') / 'Source Images/2026-12-10' / p.name
        self.assertEqual(dest.stat().st_mtime_ns, stamp)
        self.assertTrue(dest.with_name('.' + p.name + '.thm').exists())
        self.assertFalse(p.exists())
        self.assertEqual(movie.read_bytes(), b'original')
        self.assertEqual(index.read_bytes(), b'index')

    def test_recent_images_stay_at_source(self):
        p = self.image()
        os.utime(p, (self.clock, self.clock))
        self.app.collect()
        self.assertTrue(p.exists())

    def test_changed_size_during_stability_check_stays(self):
        p = self.image()
        def mutate(_):
            p.write_bytes(b'changed')
        with patch('sstl.timelapse.time.sleep', mutate):
            self.app.collect()
        self.assertTrue(p.exists())

    def test_dry_run_changes_nothing(self):
        p = self.image()
        self.app.dry_run = True
        self.app.collect()
        self.assertTrue(p.exists())
        self.assertFalse(self.app.root.exists())
        self.assertFalse(self.app.state.exists())

    def test_duplicate_move_is_idempotent(self):
        p = self.image()
        self.app.collect()
        self.image()
        self.app.collect()
        self.assertFalse(p.exists())
        self.assertEqual(len(list(self.app.root.rglob('*.jpg'))), 1)

    def test_different_collision_preserves_both(self):
        self.image()
        self.app.collect()
        self.image(content=b'different')
        self.app.collect()
        self.assertEqual(len(list(self.app.root.rglob('*.jpg'))), 2)
        self.assertTrue(self.app.errors)

    def test_late_thumbnail_collected(self):
        p = self.image()
        self.app.collect()
        thumb = p.with_name('.' + p.name + '.thm')
        thumb.write_bytes(b'late')
        os.utime(thumb, (self.clock - 60, self.clock - 60))
        self.app.collect()
        self.assertFalse(thumb.exists())
        self.assertTrue(list(self.app.root.rglob('*.thm')))

    def test_unmounted_drive_does_not_create_output(self):
        self.cfg['volume_path'] = str(Path(self.temp.name) / 'missing')
        app = FakeApp(self.cfg)
        with self.assertRaises(RuntimeError):
            app.collect()
        self.assertFalse(app.root.exists())

    def test_render_collects_previous_hours_final_images_without_later_reencode(self):
        from datetime import datetime
        self.clock = datetime(2026, 12, 10, 12, 0, tzinfo=self.app.zone).timestamp()
        image = self.image(hour=11, minute=59, second=55)
        self.app.collect()
        self.assertTrue(image.exists())  # Too new for the on-the-hour collection.
        self.clock += 5 * 60
        self.assertEqual(self.app.execute('render'), 0)
        hour = self.app.work('Camera One') / 'hours/2026-12-10/11-0500/manifest.json'
        self.assertEqual(len(read_json(hour)['sources']), 1)
        self.assertFalse(image.exists())
        encoded = self.app.encodes
        self.clock += 60 * 60
        self.assertEqual(self.app.execute('render'), 0)
        self.assertEqual(self.app.encodes, encoded)
        self.assertFalse(read_json(self.app.state / 'collect-status.json')['running'])

    def test_waiting_collector_lock_acquires_after_active_collector_finishes(self):
        other = FakeApp(self.cfg)
        held = self.app.lock('collect')
        held.__enter__()
        released = False
        def finish_collector(_):
            nonlocal released
            held.__exit__(None, None, None)
            released = True
        try:
            with patch('sstl.timelapse.time.sleep', side_effect=finish_collector) as sleep:
                with other.lock('collect', wait_seconds=1) as acquired:
                    self.assertTrue(acquired)
                sleep.assert_called_once()
        finally:
            if not released:
                held.__exit__(None, None, None)

    def test_render_lock_timeout_reports_error_and_does_not_encode(self):
        self.image()
        other = FakeApp(self.cfg)
        original_lock = self.app.lock
        def quick_lock(command, **kwargs):
            return original_lock(command, wait_seconds=0.001 if command == 'collect' else 0)
        with other.lock('collect'):
            with patch.object(self.app, 'lock', side_effect=quick_lock):
                self.assertEqual(self.app.execute('render'), 1)
        self.assertEqual(self.app.encodes, 0)
        state = read_json(self.app.state / 'render-status.json')
        self.assertFalse(state['running'])
        self.assertIn('Timed out waiting for collect', state['errors'][0])
        self.assertFalse((self.app.state / 'collect-status.json').exists())

    def test_pre_render_collection_failure_is_reported_by_both_jobs(self):
        with patch.object(self.app, 'collect', side_effect=OSError('simulated collection failure')):
            self.assertEqual(self.app.execute('render'), 1)
        for job in ('collect', 'render'):
            state = read_json(self.app.state / (job + '-status.json'))
            self.assertFalse(state['running'])
            self.assertIn('simulated collection failure', state['errors'][0])
            self.assertIsNone(state['last_success'])

    def test_render_dry_run_does_not_collect_or_create_state(self):
        image = self.image()
        dry = FakeApp(self.cfg, dry_run=True)
        dry.now = lambda: self.clock
        self.assertEqual(dry.execute('render'), 0)
        self.assertTrue(image.exists())
        self.assertFalse(dry.root.exists())
        self.assertFalse(dry.state.exists())

    def test_missing_frames_are_not_filled(self):
        for second in [0, 5, 20, 55]:
            self.image(second=second)
        self.app.collect()
        self.app.render()
        manifest = read_json(self.app.day_manifest('Camera One', '2026-12-10'))
        self.assertEqual(manifest['outputs']['all']['frames'], 4)
        self.assertEqual(manifest['outputs']['minute']['frames'], 1)
        self.assertTrue((self.app.camera_dir('Camera One') / 'Today.mp4').exists())

    def test_unchanged_hours_not_reencoded_and_late_frames_update(self):
        self.image()
        self.app.collect(); self.app.render()
        self.assertEqual(self.app.encodes, 3)
        self.app.render()
        self.assertEqual(self.app.encodes, 3)
        self.image(second=5)
        self.app.collect(); self.app.render()
        self.assertEqual(self.app.encodes, 4)

    def test_encoder_failure_preserves_published_preview_and_other_camera(self):
        self.image(); self.app.collect(); self.app.render()
        movie = self.app.camera_dir('Camera One') / 'Today.mp4'
        original = movie.read_bytes()
        self.image(second=5); self.app.collect()
        self.app.break_encoding = True
        self.app.render()
        self.assertEqual(movie.read_bytes(), original)
        self.assertTrue(self.app.errors)

    def test_48_hour_retention_uses_newest_capture_in_day(self):
        self.cfg['source_retention_hours'] = 48
        self.image(day='2026-12-08', hour=13)
        self.app.collect(); self.app.render()
        path = self.app.day_manifest('Camera One', '2026-12-08')
        self.assertIsNone(read_json(path)['cleanup'])
        self.clock += 3601
        self.app.render()
        self.assertEqual(read_json(path)['cleanup'], 'complete')
        self.assertFalse((self.app.work('Camera One') / 'hours/2026-12-08').exists())
        # This week and month still need these small pieces.
        for variant in ('minute', 'five-minute'):
            self.assertTrue(Path(read_json(path)['outputs'][variant]['path']).exists())

    def test_closed_period_caches_are_deleted_and_next_render_reuses_archive(self):
        self.cfg['source_retention_hours'] = 48
        self.image(day='2026-11-28')
        self.app.collect(); self.app.render()
        manifest_path = self.app.day_manifest('Camera One', '2026-11-28')
        record = read_json(manifest_path)
        for variant in ('minute', 'five-minute'):
            self.assertTrue(record['outputs'][variant]['cache_retired'])
            self.assertFalse(Path(record['outputs'][variant]['path']).exists())
        self.assertFalse(self.app.errors)
        self.app.render()
        self.assertFalse(self.app.errors)
        camera = self.app.camera_dir('Camera One')
        self.assertTrue((camera / 'Daily/2026-11-28.mp4').exists())
        self.assertTrue((camera / 'Monthly/2026-11.mp4').exists())
        self.assertTrue((camera / 'Weekly/Week of 2026-11-23.mp4').exists())

    def test_changed_archive_preserves_sampled_caches(self):
        self.image(day='2026-11-28'); self.app.collect(); self.app.render()
        # Restore cache retirement eligibility without changing raw retention.
        manifest_path = self.app.day_manifest('Camera One', '2026-11-28')
        record = read_json(manifest_path)
        # Fake rendering already retired it; restore a representative cache.
        output = record['outputs']['minute']
        output.pop('cache_retired', None)
        Path(output['path']).write_text(json.dumps({'frames': output['frames']}))
        atomic_json(manifest_path, record)
        archive = self.app.camera_dir('Camera One') / 'Weekly/Week of 2026-11-23.mp4'
        archive.write_text('changed')
        with self.assertRaises(RuntimeError):
            self.app.cleanup_sampled_caches('Camera One', '2026-12-10')
        self.assertTrue(Path(output['path']).exists())

    def test_missing_archive_after_retirement_stops_rollup(self):
        self.image(day='2026-11-28'); self.app.collect(); self.app.render()
        archive = self.app.camera_dir('Camera One') / 'Monthly/2026-11.mp4'
        archive.unlink()
        with self.assertRaises(RuntimeError):
            self.app.rollups('Camera One', '2026-12-10')
        self.assertTrue((self.app.camera_dir('Camera One') / 'Daily/2026-11-28.mp4').exists())

    def test_interrupted_retired_cache_deletion_is_finished(self):
        self.image(day='2026-11-28'); self.app.collect(); self.app.render()
        manifest = read_json(self.app.day_manifest('Camera One', '2026-11-28'))
        cache = Path(manifest['outputs']['minute']['path'])
        # Simulate a stop after the retirement marker was saved but before unlink.
        cache.write_text('leftover working file')
        self.app.cleanup_sampled_caches('Camera One', '2026-12-10')
        self.assertFalse(cache.exists())
        self.assertFalse(self.app.errors)

    def test_camera_timings_record_success_and_keep_it_after_failure(self):
        self.image(); self.app.collect(); self.app.render()
        path = self.app.state / 'camera-renders.json'
        first = read_json(path)['Camera One']
        self.assertTrue(first['successful'])
        self.assertIn('last_success_duration_seconds', first)
        self.image(second=5); self.app.collect()
        self.app.break_encoding = True
        self.clock += 60
        self.app.render()
        latest = read_json(path)['Camera One']
        self.assertFalse(latest['successful'])
        self.assertEqual(latest['last_success'], first['last_success'])
        self.assertFalse(latest['running'])

    def test_hour_cache_cleanup_retries_after_deletion_failure(self):
        self.image(day='2026-12-01'); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-01']
        self.app.build_day('Camera One', '2026-12-01', frames, '2026-12-10')
        hours = self.app.work('Camera One') / 'hours/2026-12-01'
        with patch('sstl.timelapse.shutil.rmtree', side_effect=PermissionError('simulated cache deletion failure')):
            self.app.cleanup('Camera One', '2026-12-10')
        self.assertEqual(read_json(self.app.day_manifest('Camera One', '2026-12-01'))['cleanup'], 'complete')
        self.assertTrue(hours.exists())
        self.assertTrue(any('simulated cache deletion failure' in error for error in self.app.errors))
        self.app.cleanup('Camera One', '2026-12-10')
        self.assertFalse(hours.exists())
        self.assertTrue((self.app.camera_dir('Camera One') / 'Daily/2026-12-01.mp4').exists())

    def test_hour_cache_cleanup_retries_after_interruption(self):
        self.image(day='2026-12-01'); self.app.collect(); self.app.render()
        path = self.app.day_manifest('Camera One', '2026-12-01')
        self.assertEqual(read_json(path)['cleanup'], 'complete')
        hours = self.app.work('Camera One') / 'hours/2026-12-01'
        hours.mkdir(parents=True)
        (hours / 'leftover.mp4').write_bytes(b'working cache')
        self.app.cleanup('Camera One', '2026-12-10')
        self.assertFalse(hours.exists())

    def test_positive_offset_repeated_hour_is_assembled_chronologically(self):
        self.cfg['timezone'] = 'Europe/Berlin'
        self.app = FakeApp(self.cfg)
        self.app.now = lambda: self.clock
        self.image(day='2026-10-25', hour=2, minute=10)
        late = self.image(day='2026-10-25', hour=2, minute=20)
        second_fold = datetime(2026, 10, 25, 2, 20, tzinfo=self.app.zone, fold=1).timestamp()
        os.utime(late, (second_fold, second_fold))
        self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-10-25']
        with patch.object(self.app, 'build_hour', wraps=self.app.build_hour) as build_hour:
            self.app.build_day('Camera One', '2026-10-25', frames, '2026-10-26')
        self.assertEqual([call.args[1] for call in build_hour.call_args_list],
                         ['2026-10-25/02+0200', '2026-10-25/02+0100'])

    def test_period_caches_wait_for_all_days_to_retire_before_deletion(self):
        self.cfg['source_retention_hours'] = 48
        self.clock = datetime(2026, 12, 1, 12, tzinfo=self.app.zone).timestamp()
        self.image(day='2026-11-28'); self.image(day='2026-11-30')
        self.app.render()
        older_path = self.app.day_manifest('Camera One', '2026-11-28')
        older = read_json(older_path)
        monthly_piece = Path(older['outputs']['five-minute']['path'])
        self.assertEqual(older['cleanup'], 'complete')
        self.assertTrue(monthly_piece.exists())
        self.assertFalse(older['outputs']['five-minute'].get('cache_retired', False))
        # This capture is late but within its day's recovery window.
        self.image(day='2026-11-30', minute=5)
        self.image(day='2026-12-01')
        self.clock += 120
        self.app.render()
        self.assertFalse(self.app.errors)
        self.assertTrue((self.app.camera_dir('Camera One') / 'This Month.mp4').exists())
        self.assertTrue(monthly_piece.exists())
        self.clock += 48 * 3600
        self.app.render()
        self.assertFalse(self.app.errors)
        self.assertFalse(monthly_piece.exists())
        self.assertTrue(read_json(older_path)['outputs']['five-minute']['cache_retired'])

    def test_seven_day_cleanup_requires_verified_outputs(self):
        self.image(day='2026-12-01', thumbnail=True)
        self.app.collect(); self.app.render()
        manifest = read_json(self.app.day_manifest('Camera One', '2026-12-01'))
        self.assertEqual(manifest['cleanup'], 'complete')
        self.assertFalse(list((self.app.camera_dir('Camera One') / 'Source Images').glob('2026-12-01/*.jpg')))
        self.assertTrue((self.app.camera_dir('Camera One') / 'Daily/2026-12-01.mp4').exists())
        self.assertTrue((self.app.camera_dir('Camera One') / 'Weekly/Week of 2026-11-30.mp4').exists())

    def test_cleanup_missing_movie_preserves_raw(self):
        self.image(day='2026-12-01'); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-01']
        self.app.build_day('Camera One', '2026-12-01', frames, '2026-12-10')
        manifest = read_json(self.app.day_manifest('Camera One', '2026-12-01'))
        Path(manifest['outputs']['minute']['path']).unlink()
        self.app.cleanup('Camera One', '2026-12-10')
        self.assertTrue((self.app.root / frames[0]['path']).exists())

    def test_pending_cleanup_resumes_without_rebuilding_partial_day(self):
        self.image(day='2026-12-01'); self.image(day='2026-12-01', second=5)
        self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-01']
        self.app.build_day('Camera One', '2026-12-01', frames, '2026-12-10')
        path = self.app.day_manifest('Camera One', '2026-12-01')
        manifest = read_json(path); manifest['cleanup'] = 'pending'; atomic_json(path, manifest)
        (self.app.root / frames[0]['path']).unlink()
        self.app.cleanup('Camera One', '2026-12-10')
        self.assertEqual(read_json(path)['cleanup'], 'complete')
        self.assertEqual(read_json(path)['outputs']['all']['frames'], 2)

    def test_source_changes_prevent_cleanup(self):
        self.image(day='2026-12-01'); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-01']
        self.app.build_day('Camera One', '2026-12-01', frames, '2026-12-10')
        (self.app.root / frames[0]['path']).write_bytes(b'changed')
        self.app.cleanup('Camera One', '2026-12-10')
        self.assertTrue((self.app.root / frames[0]['path']).exists())

    def test_retired_day_late_images_go_to_recovery(self):
        self.image(day='2026-12-01'); self.app.collect(); self.app.render()
        self.image(day='2026-12-01', second=10); self.app.collect()
        self.assertTrue(list((self.app.camera_dir('Camera One') / 'Source Images/Late Recovery').rglob('*.jpg')))
        self.assertEqual(read_json(self.app.day_manifest('Camera One', '2026-12-01'))['outputs']['all']['frames'], 1)

    def test_sampling_uses_wall_clock_buckets_not_frame_numbers(self):
        frames = [{'time': n} for n in [5, 10, 60, 61, 300, 601]]
        self.assertEqual([x['time'] for x in choose_frames(frames, 60)], [5, 60, 300, 601])
        self.assertEqual([x['time'] for x in choose_frames(frames, 300)], [5, 300, 601])

    def test_dst_fold_uses_original_mtime(self):
        p = Path(self.temp.name) / '11-01-2026 01-30-00 AM Camera One - HD.jpg'
        p.write_bytes(b'x')
        for fold in [0, 1]:
            expected = datetime(2026, 11, 1, 1, 30, tzinfo=self.app.zone, fold=fold).timestamp()
            os.utime(p, (expected, expected))
            self.assertEqual(capture_time(p, self.app.zone), expected)

    def test_month_and_week_boundaries_have_dated_rollups(self):
        self.image(day='2026-11-30'); self.image(day='2026-12-01')
        self.app.collect(); self.app.render()
        camera = self.app.camera_dir('Camera One')
        self.assertTrue((camera / 'Monthly/2026-11.mp4').exists())
        self.assertTrue((camera / 'Weekly/Week of 2026-11-30.mp4').exists())
        self.assertTrue((camera / 'This Month.mp4').exists())

    def test_pending_cleanup_render_does_not_move_remaining_sources(self):
        self.image(day='2026-12-01'); self.image(day='2026-12-01', second=5)
        self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-01']
        self.app.build_day('Camera One', '2026-12-01', frames, '2026-12-10')
        path = self.app.day_manifest('Camera One', '2026-12-01')
        manifest = read_json(path); manifest['cleanup'] = 'pending'; atomic_json(path, manifest)
        (self.app.root / frames[0]['path']).unlink()
        self.app.render()
        self.assertEqual(read_json(path)['cleanup'], 'complete')
        self.assertFalse((self.app.camera_dir('Camera One') / 'Source Images/Late Recovery').exists())

    def test_broken_saved_day_cannot_remove_footage_from_rollups(self):
        self.image(day='2026-12-08'); self.image(day='2026-12-09')
        self.app.collect(); self.app.render()
        preview = self.app.camera_dir('Camera One') / 'This Week.mp4'
        original = preview.read_bytes()
        manifest = read_json(self.app.day_manifest('Camera One', '2026-12-08'))
        Path(manifest['outputs']['minute']['path']).unlink()
        with self.assertRaises(RuntimeError):
            self.app.rollups('Camera One', '2026-12-10')
        self.assertEqual(preview.read_bytes(), original)

    def test_interrupted_build_cleanup_never_follows_source_symlinks(self):
        source = self.image()
        build = self.app.work('Camera One') / '.build-test'
        build.mkdir(parents=True)
        (build / 'frame.jpg').symlink_to(source)
        self.app.remove_interrupted_builds()
        self.assertFalse(build.exists())
        self.assertTrue(source.exists())

    def test_missing_one_camera_still_collects_other_camera(self):
        self.image(name='Camera Two')
        (self.source / 'Camera One - HD').rmdir()
        self.app.collect()
        self.assertTrue(list((self.app.camera_dir('Camera Two') / 'Source Images').rglob('*.jpg')))
        self.assertTrue(self.app.errors)

    def test_lock_rejects_overlapping_manual_run(self):
        other = FakeApp(self.cfg)
        with self.app.lock('collect') as first:
            self.assertTrue(first)
            with other.lock('collect') as second:
                self.assertFalse(second)

    def test_corrupt_same_size_output_prevents_cleanup(self):
        self.image(day='2026-12-01'); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-01']
        self.app.build_day('Camera One', '2026-12-01', frames, '2026-12-10')
        manifest = read_json(self.app.day_manifest('Camera One', '2026-12-01'))
        movie = Path(manifest['outputs']['all']['path'])
        movie.write_bytes(movie.read_bytes().replace(b'1', b'2'))
        self.app.cleanup('Camera One', '2026-12-10')
        self.assertTrue((self.app.root / frames[0]['path']).exists())

    def test_relocation_rewrites_cached_paths_without_touching_movies(self):
        import sstl.manage as manage
        from types import SimpleNamespace
        self.app.root.mkdir()
        old = '/old/volume/Timelapse'
        manifest = self.app.root / '.work/example.json'
        atomic_json(manifest, {'path': old + '/Camera One/Today.mp4', 'sources': [{'path': 'Camera One/Source Images/photo.jpg'}]})
        movie = self.app.root / 'untouched.mp4'
        movie.write_bytes(b'original-movie')
        config = Path(self.temp.name) / 'config.json'
        atomic_json(config, self.cfg)
        with patch.object(sys, 'argv', ['manage.py', 'relocate', '--config', str(config), '--from-root', old]), patch.object(manage, 'command', return_value=SimpleNamespace(returncode=1)):
            manage.main()
        self.assertEqual(read_json(manifest)['path'], str(self.app.root) + '/Camera One/Today.mp4')
        self.assertEqual(read_json(manifest)['sources'][0]['path'], 'Camera One/Source Images/photo.jpg')
        self.assertEqual(movie.read_bytes(), b'original-movie')

    def test_worker_override_keeps_config_and_completed_sections(self):
        original_config = copy.deepcopy(self.cfg)
        self.image(); self.app.render()
        tuned = FakeApp(self.cfg, render_threads=4)
        tuned.now = lambda: self.clock
        tuned.render()
        self.assertEqual(tuned.encodes, 0)
        # New footage is encoded with the override; the old hour is still reused.
        self.image(hour=11)
        with patch.object(tuned, 'encode', wraps=tuned.encode) as encode:
            tuned.render()
        self.assertEqual(encode.call_count, 3)
        self.assertEqual(tuned.render_threads, 4)
        self.assertEqual(self.cfg, original_config)
        self.assertEqual(tuned.profile, self.app.profile)

    def test_retry_reuses_sections_completed_before_timeout(self):
        self.image(); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-10']
        original = self.app.encode
        def fail_summary(items, target):
            if target.name == 'minute.mp4':
                raise TimeoutError('simulated processing limit')
            original(items, target)
        with patch.object(self.app, 'encode', side_effect=fail_summary):
            with self.assertRaises(TimeoutError):
                self.app.build_hour('Camera One', '2026-12-10/10-0700', frames)
        self.assertEqual(self.app.encodes, 1)
        self.app.build_hour('Camera One', '2026-12-10/10-0700', frames)
        self.assertEqual(self.app.encodes, 3)

    def test_hardware_migration_reuses_unchanged_legacy_hour(self):
        self.image(); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-10']
        record = self.app.build_hour('Camera One', '2026-12-10/10-0500', frames)
        for output in record['outputs'].values():
            output.pop('encoding', None)
        atomic_json(self.app.work('Camera One') / 'hours/2026-12-10/10-0500/manifest.json', record)
        app = FakeApp({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        self.assertEqual(app.build_hour('Camera One', '2026-12-10/10-0500', frames), record)
        self.assertEqual(app.encodes, 0)
        changed = [{**frames[0], 'size': frames[0]['size'] + 1}]
        app.build_hour('Camera One', '2026-12-10/10-0500', changed)
        self.assertGreater(app.encodes, 0)

    def test_completed_daily_movie_is_preserved_when_encoder_changes(self):
        self.image(day='2026-12-09'); self.app.collect()
        frames = self.app.raw_days('Camera One')['2026-12-09']
        self.app.build_day('Camera One', '2026-12-09', frames, '2026-12-10')
        daily = self.app.camera_dir('Camera One') / 'Daily/2026-12-09.mp4'
        old = daily.read_bytes()
        app = FakeApp({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        app.build_day('Camera One', '2026-12-09', frames, '2026-12-10')
        self.assertEqual(daily.read_bytes(), old)
        self.assertEqual(app.encodes, 0)
        # Late images still update a non-retired day's contents.
        self.image(day='2026-12-09', second=5); self.app.collect()
        app.build_day('Camera One', '2026-12-09', self.app.raw_days('Camera One')['2026-12-09'], '2026-12-10')
        self.assertGreater(app.encodes, 0)

    def test_hardware_options_and_cache_identity(self):
        cfg = {**self.cfg, 'encoder': 'hevc_videotoolbox', 'video_bitrate': 24_000_000}
        app = App(cfg)
        self.assertEqual(app.encoder_options(3), ['-c:v', 'hevc_videotoolbox', '-allow_sw', '0', '-b:v', '24000000', '-bf', '0'])
        self.assertNotEqual(app.profile, self.app.profile)
        self.assertEqual(App(cfg, render_threads=6).profile, app.profile)
        self.assertNotEqual(App({**cfg, 'video_bitrate': 12_000_000}).profile, app.profile)
        for value in (0, -1, True, '24M'):
            with self.assertRaises(ValueError):
                App({**cfg, 'video_bitrate': value})
        with self.assertRaises(ValueError):
            App({**cfg, 'encoder': 'unknown'})

    def test_legacy_conversion_is_verified_reused_and_pruned(self):
        app = FakeApp({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        app.root.mkdir()
        source = app.root / 'legacy.mp4'
        source.write_text(json.dumps({'frames': 120}))
        part = {'path': str(source), 'frames': 120, 'size': source.stat().st_size}
        original = source.read_bytes()
        def encode(arguments):
            Path(arguments[-1]).write_text(json.dumps({'frames': 120}))
        with patch.object(app, 'run_ffmpeg', side_effect=encode) as run:
            result = app.normalize_part(part)
            self.assertEqual(app.normalize_part(part), result)
            run.assert_called_once()
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(app.normalize_part(result), result)
        app.cleanup_normalized_cache()
        self.assertTrue(Path(result['path']).is_file())
        source.unlink()
        app.cleanup_normalized_cache()
        self.assertFalse(Path(result['path']).exists())

    def test_busy_hardware_does_not_scan_or_quarantine_good_images(self):
        app = FakeApp({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        with patch.object(app, 'encode', side_effect=RuntimeError('cannot create compression session')), patch.object(app, 'quarantine_bad') as quarantine:
            with self.assertRaises(RuntimeError):
                app.build_hour('Camera One', '2026-12-10/10-0500', [])
            quarantine.assert_not_called()

    def test_failed_conversion_preserves_original_and_publication(self):
        app = App({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        app.root.mkdir()
        source = app.root / 'legacy.mp4'; source.write_bytes(b'original')
        target = app.root / 'Today.mp4'; target.write_bytes(b'last good movie')
        part = {'path': str(source), 'frames': 120, 'size': source.stat().st_size}
        with patch.object(app, 'run_ffmpeg', side_effect=RuntimeError('hardware unavailable')):
            with self.assertRaises(RuntimeError):
                app.assemble([part], target, 'new content')
        self.assertEqual(source.read_bytes(), b'original')
        self.assertEqual(target.read_bytes(), b'last good movie')
        self.assertFalse(list((app.root / '.work/normalized').glob('*.mp4')))

    def test_bad_conversion_is_not_published(self):
        app = FakeApp({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        app.root.mkdir()
        source = app.root / 'legacy.mp4'; source.write_text(json.dumps({'frames': 120}))
        part = {'path': str(source), 'frames': 120, 'size': source.stat().st_size}
        def broken(arguments):
            Path(arguments[-1]).write_text(json.dumps({'frames': 119}))
        with patch.object(app, 'run_ffmpeg', side_effect=broken):
            with self.assertRaises(RuntimeError):
                app.normalize_part(part)
        self.assertEqual(json.loads(source.read_text())['frames'], 120)
        self.assertFalse(list((app.root / '.work/normalized').glob('*.mp4')))

    def test_hardware_switch_preserves_fully_retired_archives(self):
        app = App({**self.cfg, 'encoder': 'hevc_videotoolbox'})
        day = '2026-11-01'; name = 'Camera One'
        record = {'date': day, 'fingerprint': 'legacy day', 'outputs': {v: {'cache_retired': True} for v in ('all', 'minute', 'five-minute')}}
        atomic_json(app.day_manifest(name, day), record)
        for kind, period, filename in [('Weekly', '2026-10-26', 'Week of 2026-10-26.mp4'), ('Monthly', '2026-11', '2026-11.mp4')]:
            target = app.camera_dir(name) / kind / filename
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'archived')
            signature = digest([kind, period, [record['fingerprint']]])
            manifest = {'fingerprint': signature, 'size': target.stat().st_size}
            if kind == 'Monthly':
                manifest.update(source_fingerprint=signature, fingerprint='previous hardware encoding')
            atomic_json(target.with_name('.' + target.name + '.manifest.json'), manifest)
        with patch.object(app, 'assemble') as assemble:
            app.rollups(name, '2026-12-10')
            assemble.assert_not_called()

    def test_software_cache_does_not_require_conversion(self):
        part = {'path': 'not accessed'}
        self.assertIs(self.app.normalize_part(part), part)

    @unittest.skipUnless(sys.platform == 'darwin', 'VideoToolbox requires macOS')
    def test_real_hardware_conversion_and_joining(self):
        if shutil.which(self.cfg['ffmpeg']) is None:
            self.skipTest('FFmpeg unavailable')
        self.cfg.update(width=1280, height=720)
        self.cfg['cameras'] = {'Camera One': 'Camera One - HD'}
        app = App(self.cfg); app.now = lambda: self.clock
        jpeg = Path(self.temp.name) / 'fixture.jpg'
        subprocess.run([self.cfg['ffmpeg'], '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=c=blue:s=1280x720', '-frames:v', '1', str(jpeg)], check=True)
        self.image(content=jpeg.read_bytes())
        app.collect()
        frames = app.raw_days('Camera One')['2026-12-10'] * 65
        software = app.root / 'software.mp4'; app.encode(frames, software)
        hardware = App({**self.cfg, 'encoder': 'hevc_videotoolbox', 'video_bitrate': 24_000_000})
        hardware.now = lambda: self.clock
        native = app.root / 'hardware.mp4'; hardware.encode(frames[:3], native)
        parts = [{'path': str(software), 'frames': 65, 'size': software.stat().st_size},
                 {'path': str(native), 'frames': 3, 'size': native.stat().st_size, 'encoding': hardware.encoding}]
        output = app.root / 'mixed.mp4'
        result = hardware.assemble(parts, output, 'mixed test')
        hardware.verify(output, 68, full=True)
        self.assertEqual(result['frames'], 68)
        self.assertEqual(result['encoding'], hardware.encoding)
        with patch.object(hardware, 'run_ffmpeg') as ffmpeg:
            self.assertEqual(hardware.assemble(parts, output, 'mixed test'), result)
            ffmpeg.assert_not_called()
        self.assertTrue(software.is_file())

    def test_real_ffmpeg_encode_concat_and_bad_image(self):
        if shutil.which(self.cfg['ffmpeg']) is None:
            self.skipTest('FFmpeg unavailable')
        jpeg = Path(self.temp.name) / 'fixture.jpg'
        subprocess.run([self.cfg['ffmpeg'], '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=c=blue:s=320x240', '-frames:v', '1', str(jpeg)], check=True)
        self.cfg['cameras'] = {'Camera One': 'Camera One - HD'}
        app = App(self.cfg, render_threads=4); app.now = lambda: self.clock
        p = self.image(content=jpeg.read_bytes())
        self.image(second=5, content=b'broken-jpeg')
        self.image(second=10, content=jpeg.read_bytes())
        self.image(hour=11, content=jpeg.read_bytes())
        with patch.object(app, 'run_ffmpeg', wraps=app.run_ffmpeg) as ffmpeg:
            app.collect(); app.render()
        encoding_calls = [call.args[0] for call in ffmpeg.call_args_list if '-x265-params' in call.args[0]]
        self.assertTrue(encoding_calls)
        for arguments in encoding_calls:
            self.assertIn('pools=4:', arguments[arguments.index('-x265-params') + 1])
        manifest = read_json(app.day_manifest('Camera One', '2026-12-10'))
        self.assertEqual(manifest['outputs']['all']['frames'], 3)
        self.assertTrue(list((app.camera_dir('Camera One') / 'Source Images/Quarantine').rglob('*.jpg')))
        app.verify(app.camera_dir('Camera One') / 'Today.mp4', 3, full=True)
        previous = (app.camera_dir('Camera One') / 'Today.mp4').read_bytes()
        with patch.object(app, 'run_ffmpeg', side_effect=RuntimeError('simulated disk/encoder failure')):
            with self.assertRaises(RuntimeError):
                app.assemble([manifest['outputs']['all']], app.camera_dir('Camera One') / 'Today.mp4', 'different')
        self.assertEqual((app.camera_dir('Camera One') / 'Today.mp4').read_bytes(), previous)


if __name__ == '__main__':
    unittest.main()
