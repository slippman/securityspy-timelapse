import contextlib
import os
import subprocess
import sys
import io
from pathlib import Path
import plistlib
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from sstl import cli, manage
from sstl.status_output import Terminal, duration, size_text
from sstl.timelapse import atomic_json, local_time_text, PROJECT


class CliTests(unittest.TestCase):
    def test_status_times_use_local_clock_and_timezone(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        zone = ZoneInfo('America/New_York')
        winter = datetime(2026, 11, 29, 14, 32, 26, tzinfo=timezone.utc).timestamp()
        summer = datetime(2026, 7, 1, 6, 5, tzinfo=timezone.utc).timestamp()
        self.assertEqual(local_time_text(winter, zone), 'Nov 29, 2026 at 9:32 AM EST')
        self.assertEqual(local_time_text(summer, zone), 'Jul 1, 2026 at 2:05 AM EDT')

    def test_terminal_color_requires_terminal_and_respects_no_color(self):
        with patch('sys.stdout.isatty', return_value=True), patch.dict('os.environ', {'TERM': 'xterm-256color'}, clear=True):
            self.assertIn('\033[', Terminal().paint('Ready', 'good'))
            with patch.dict('os.environ', {'NO_COLOR': ''}):
                self.assertEqual(Terminal().paint('Ready', 'good'), 'Ready')
        with patch('sys.stdout.isatty', return_value=False):
            self.assertEqual(Terminal().paint('Ready', 'good'), 'Ready')

    def test_status_measurements_use_decimal_sizes_and_readable_durations(self):
        self.assertEqual(size_text(1_102_290_000), '1.10 GB')
        self.assertEqual(size_text(193_200_000), '193.20 MB')
        self.assertEqual(duration(993.8), '16m 34s')
        self.assertEqual(duration(None), '—')

    def test_project_resources_are_found_with_src_layout(self):
        args = cli.build_parser().parse_args(['status'])
        self.assertEqual(args.config, PROJECT / 'config.json')
        self.assertTrue((PROJECT / 'config.example.json').is_file())
        self.assertTrue((PROJECT / 'OPERATOR_README.md').is_file())

    def test_installed_module_runs_from_another_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ)
            env.pop('PYTHONPATH', None)
            result = subprocess.run([sys.executable, '-m', 'sstl', '--help'], cwd=directory,
                                    env=env, capture_output=True, text=True, check=True)
        self.assertIn('usage: sstl ', result.stdout)
        self.assertNotIn('ss-timelapse', result.stdout)

    def test_help_lists_operations(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as result:
            cli.main(['--help'])
        self.assertEqual(result.exception.code, 0)
        for operation in ['collect', 'render', 'status', 'manage']:
            self.assertIn(operation, output.getvalue())

    def test_collect_forwards_config_dry_run_and_exit_code(self):
        config = Path('/example/config.json')
        with patch.object(cli, 'read_json', return_value={'test': True}), patch.object(cli, 'App') as app:
            app.return_value.execute.return_value = 7
            self.assertEqual(cli.main(['collect', '--config', str(config), '--dry-run']), 7)
            app.assert_called_once_with({'test': True}, config, True)
            app.return_value.execute.assert_called_once_with('collect')

    def test_render_and_status_route_to_application(self):
        for operation in ['render', 'status']:
            with self.subTest(operation=operation), patch.object(cli, 'read_json', return_value={}), patch.object(cli, 'App') as app:
                cli.main([operation])
                app.return_value.execute.assert_called_once_with(operation)

    def test_automated_render_routes_due_check(self):
        with patch.object(cli, 'read_json', return_value={}), patch.object(cli, 'App') as app:
            cli.main(['render', '--if-due'])
            app.return_value.execute.assert_called_once_with('render', if_due=True)

    def test_render_speed_options_are_per_run_overrides(self):
        for flags, workers in [(['--fast'], 4), (['--threads', '3'], 3)]:
            with self.subTest(flags=flags), patch.object(cli, 'read_json', return_value={'threads': 2}), patch.object(cli, 'App') as app:
                cli.main(['render', *flags])
                self.assertEqual(app.call_args.kwargs, {'render_threads': workers})
                self.assertEqual(app.call_args.args[0], {'threads': 2})
                app.return_value.execute.assert_called_once_with('render')

    def test_render_worker_count_must_be_positive_integer(self):
        for value in ('0', '-1', '1.5', 'invalid'):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                cli.build_parser().parse_args(['render', '--threads', value])
            self.assertEqual(result.exception.code, 2)

    def test_render_speed_flags_are_exclusive_and_render_only(self):
        for arguments in (['render', '--fast', '--threads', '3'], ['collect', '--fast'], ['status', '--threads', '3']):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                cli.build_parser().parse_args(arguments)
            self.assertEqual(result.exception.code, 2)

    def test_management_action_and_options_are_forwarded(self):
        with patch.object(manage, 'run', return_value=4) as run:
            self.assertEqual(cli.main(['manage', 'status', '--config', '/example/config.json']), 4)
            arguments, parser = run.call_args.args
            self.assertEqual(arguments.action, 'status')
            self.assertEqual(arguments.config, Path('/example/config.json'))
            self.assertEqual(parser.prog, 'sstl manage')

    def test_status_uses_local_agent_label_override(self):
        config = {'launchagent_label_prefix': 'example.timelapse'}
        result = SimpleNamespace(returncode=0, stdout='state = waiting\nlast exit code = 0\n')
        args = SimpleNamespace(config=Path('/example/config.json'), action='status')
        with patch.object(manage, 'read_json', return_value=config), patch.object(manage, 'App') as app, patch.object(manage, 'command', return_value=result) as command:
            manage.run(args, None)
            for call, job in zip(command.call_args_list, ('collect', 'render')):
                self.assertTrue(call.args[0][1].endswith('/example.timelapse.' + job))
            app.return_value.status.assert_called_once_with(agents={job: 'loaded; last exit code 0' for job in ('collect', 'render')})

    def test_invalid_management_action_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
            cli.main(['manage', 'unknown-action'])
        self.assertEqual(result.exception.code, 2)

    def test_installer_schedules_unified_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, home = root / 'project', root / 'home'
            project.mkdir(); home.mkdir()
            runtime = project / '.venv/bin/sstl'
            runtime.parent.mkdir(parents=True)
            runtime.write_text('test executable')
            (project / 'OPERATOR_README.md').write_text('Operating guide')
            config = {
                'volume_path': str(root), 'volume_uuid': None, 'source_root': str(root),
                'output_root': str(root / 'output'), 'state_directory': str(root / 'state'),
                'timezone': 'America/New_York', 'cameras': {'Example': 'Example camera'},
                'fps': 30, 'crf': 24, 'preset': 'medium', 'threads': 2, 'width': 320, 'height': 240,
            }
            configuration = project / 'config.json'
            atomic_json(configuration, config)
            with patch.object(manage, 'PROJECT', project), patch.object(Path, 'home', return_value=home), contextlib.redirect_stdout(io.StringIO()):
                cli.main(['manage', 'install', '--config', str(configuration)])
            for operation in ['collect', 'render']:
                plist = home / 'Library/LaunchAgents' / f'local.sstl.{operation}.plist'
                data = plistlib.loads(plist.read_bytes())
                self.assertEqual(data['ProgramArguments'], [str(runtime), operation, '--config', str(configuration.resolve())] + (['--if-due'] if operation == 'render' else []))
                self.assertTrue(data['RunAtLoad'])
                expected = [{'Hour': hour, 'Minute': 5} for hour in (0, 8, 16)] if operation == 'render' else [{'Minute': n} for n in range(0, 60, 2)]
                self.assertEqual(data['StartCalendarInterval'], expected)


if __name__ == '__main__':
    unittest.main()
