#!/usr/bin/env python3
"""Install, enable, disable, or inspect the two user LaunchAgents."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from .timelapse import App, PROJECT, LABEL_PREFIX, read_json, atomic_json, RENDER_HOURS


def command(args, check=True):
    return subprocess.run(['/bin/launchctl'] + args, check=check, capture_output=True, text=True)


def add_arguments(parser):
    parser.add_argument('action', choices=['install', 'enable', 'disable', 'status', 'guide', 'relocate'])
    parser.add_argument('--config', type=Path, default=PROJECT / 'config.json')
    parser.add_argument('--from-root', type=Path, help='Old absolute output root, for relocating manifests after moving the whole folder')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return run(parser.parse_args(argv), parser)


def run(args, parser):
    config_path = args.config.resolve()
    config = read_json(config_path)
    app = App(config, config_path)
    label_prefix = config.get('launchagent_label_prefix', LABEL_PREFIX)
    domain = f'gui/{os.getuid()}'
    agents = Path.home() / 'Library/LaunchAgents'
    logs = PROJECT / 'logs'
    if args.action in ('install', 'guide'):
        app.mounted()
        app.root.mkdir(exist_ok=True)
        text = (PROJECT / 'OPERATOR_README.md').read_text().replace(LABEL_PREFIX, label_prefix)
        for placeholder, camera in zip(('Camera One', 'Camera Two'), config['cameras']):
            text = text.replace(placeholder, camera)
        (app.root / 'README.md').write_text(text)
        for camera in config['cameras']:
            for folder in ['Daily', 'Weekly', 'Monthly', 'Source Images']:
                (app.camera_dir(camera) / folder).mkdir(parents=True, exist_ok=True)
        if args.action == 'guide':
            print('Updated', app.root / 'README.md')
            return
    if args.action == 'install':
        runtime = PROJECT / '.venv' / 'bin' / 'sstl'
        if not runtime.is_file():
            raise RuntimeError('Run uv sync before installing LaunchAgents.')
        agents.mkdir(parents=True, exist_ok=True)
        logs.mkdir(exist_ok=True)
        for job in ('collect', 'render'):
            label = label_prefix + '.' + job
            target = agents / (label + '.plist')
            calendar = [{'Minute': minute} for minute in range(0, 60, 2)] if job == 'collect' else [{'Hour': hour, 'Minute': 5} for hour in RENDER_HOURS]
            value = {
                'Label': label,
                'ProgramArguments': [str(runtime), job, '--config', str(config_path)] + (['--if-due'] if job == 'render' else []),
                'WorkingDirectory': str(PROJECT),
                'RunAtLoad': True,
                'StartCalendarInterval': calendar,
                'EnvironmentVariables': {'TZ': config['timezone'], 'PYTHONUNBUFFERED': '1'},
                'ProcessType': 'Standard',
                'Nice': 10,
                'StandardOutPath': str(logs / (job + '-launchd.log')),
                'StandardErrorPath': str(logs / (job + '-launchd.log')),
                'ThrottleInterval': 60,
            }
            if target.exists():
                existing = plistlib.loads(target.read_bytes())
                if existing.get('Label') != label:
                    raise RuntimeError('Unexpected existing LaunchAgent: ' + str(target))
            target.write_bytes(plistlib.dumps(value))
            target.chmod(0o644)
            print('Installed', target)
        print('Agents are installed but not loaded. Run sstl manage enable after initial validation.')
    elif args.action in ('enable', 'disable'):
        for job in ('collect', 'render'):
            label = label_prefix + '.' + job
            target = agents / (label + '.plist')
            service = domain + '/' + label
            if args.action == 'disable':
                command(['disable', service])
                command(['bootout', service], check=False)
                print('Disabled and unloaded', label)
            else:
                if not target.is_file():
                    raise RuntimeError('Install agents first: ' + str(target))
                command(['enable', service])
                if command(['print', service], check=False).returncode:
                    command(['bootstrap', domain, str(target)])
                print('Enabled and loaded', label)
    elif args.action == 'relocate':
        if not args.from_root or not args.from_root.is_absolute() or args.from_root == Path('/'):
            parser.error('relocate requires --from-root with the old absolute Timelapse folder path')
        for job in ('collect', 'render'):
            if command(['print', domain + '/' + label_prefix + '.' + job], check=False).returncode == 0:
                raise RuntimeError('Disable both LaunchAgents before relocating manifests.')
        app.mounted()
        old, new = str(args.from_root).rstrip('/'), str(app.root).rstrip('/')
        def rewrite(value):
            if isinstance(value, str) and value.startswith(old + '/'):
                return new + value[len(old):]
            if isinstance(value, list):
                return [rewrite(item) for item in value]
            if isinstance(value, dict):
                return {key: rewrite(item) for key, item in value.items()}
            return value
        changed = 0
        with app.lock('collect') as collect_lock, app.lock('render') as render_lock:
            if not collect_lock or not render_lock:
                raise RuntimeError('A manual job is running; stop it before relocating.')
            for manifest in app.root.rglob('*.json'):
                original = read_json(manifest)
                updated = rewrite(original)
                if updated != original:
                    atomic_json(manifest, updated)
                    changed += 1
        print(f'Relocated cached paths in {changed} manifests. Run sstl manage guide and dry runs before enabling jobs.')
    elif args.action == 'status':
        agents = {}
        for job in ('collect', 'render'):
            result = command(['print', domain + '/' + label_prefix + '.' + job], check=False)
            if result.returncode:
                agents[job] = 'not loaded'
            else:
                exit_code = next((line.split('=', 1)[1].strip() for line in result.stdout.splitlines()
                                  if line.strip().startswith('last exit code =')), None)
                agents[job] = 'loaded' + (f'; last exit code {exit_code}' if exit_code is not None else '')
        app.status(agents=agents)


if __name__ == '__main__':
    main()
