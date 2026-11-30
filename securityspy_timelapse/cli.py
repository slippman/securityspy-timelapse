"""The single command-line interface for SecuritySpy time-lapse automation."""
import argparse
from pathlib import Path
from . import manage
from .timelapse import App, PROJECT, read_json


def build_parser():
    parser = argparse.ArgumentParser(prog="ss-timelapse", description="Collect camera images, create time-lapse movies, and manage scheduled jobs.")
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
    management = commands.add_parser("manage", help="Control scheduled jobs and installation.", description="Install, enable, disable, inspect, or relocate the scheduled jobs.")
    manage.add_arguments(management)
    management.set_defaults(management_parser=management)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.operation == "manage":
        return manage.run(args, args.management_parser)
    app = App(read_json(args.config), args.config, args.dry_run)
    return app.execute(args.operation)
