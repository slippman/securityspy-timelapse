"""The single command-line interface for SecuritySpy time-lapse automation."""
import argparse
from pathlib import Path
from . import manage
from .timelapse import App, PROJECT, read_json


def positive_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('must be a positive integer')
    if number < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return number


def build_parser():
    parser = argparse.ArgumentParser(prog="sstl", description="Collect camera images, create time-lapse movies, and manage scheduled jobs.")
    commands = parser.add_subparsers(dest="operation", required=True)
    for name, description in [
        ("collect", "Move completed images into the time-lapse folders."),
        ("render", "Build movies from collected images."),
        ("status", "Show processing status and published movies."),
    ]:
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument("--config", type=Path, default=PROJECT / "config.json", help="Use a different configuration file.")
        command.set_defaults(dry_run=False)
        if name != "status":
            command.add_argument("--dry-run", action="store_true", help="Preview the work without changing files.")
        if name == "render":
            command.add_argument("--if-due", action="store_true", help="Render only if no successful render has finished since the latest scheduled time; used by LaunchAgents.")
            speed = command.add_mutually_exclusive_group()
            speed.add_argument("--threads", type=positive_int, default=None,
                               help="Use this many software encoder workers for this run only; keep the configured default otherwise.")
            speed.add_argument("--fast", dest="threads", action="store_const", const=4,
                               help="Use four software encoder workers for this run only, without changing compression settings.")
    management = commands.add_parser("manage", help="Control scheduled jobs and installation.", description="Install, enable, disable, inspect, or relocate the scheduled jobs.")
    manage.add_arguments(management)
    management.set_defaults(management_parser=management)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.operation == "manage":
        return manage.run(args, args.management_parser)
    options = {}
    if args.operation == "render" and args.threads is not None:
        options['render_threads'] = args.threads
    app = App(read_json(args.config), args.config, args.dry_run, **options)
    if args.operation == "render" and args.if_due:
        return app.execute(args.operation, if_due=True)
    return app.execute(args.operation)
