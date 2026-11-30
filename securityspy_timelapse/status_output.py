"""Small terminal formatter; redirected output and NO_COLOR stay plain."""
import os
import sys


def duration(seconds):
    if seconds is None:
        return '—'
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f'{seconds}s'
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02d}m' if hours else f'{minutes}m {seconds:02d}s'


def size_text(size):
    return f'{size / 1e9:.2f} GB' if size >= 1e9 else f'{size / 1e6:.2f} MB'


class Terminal:
    def __init__(self):
        self.color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'

    def paint(self, text, style):
        codes = {'title': '1;36', 'heading': '1', 'good': '32', 'busy': '36', 'warning': '33', 'error': '31', 'muted': '2'}
        return f'\033[{codes[style]}m{text}\033[0m' if self.color else text

    def heading(self, text):
        print('\n' + self.paint(text, 'heading'))

    def table(self, headers, rows):
        widths = [max(len(str(row[i])) for row in [headers, *rows]) for i in range(len(headers))]
        def line(row):
            return '  ' + '  '.join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip()
        print(self.paint(line(headers), 'muted'))
        for row in rows:
            print(line(row))
