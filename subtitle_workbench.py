"""Audit and retime SubRip subtitles, or export a plain-text WebVTT track."""
import argparse
from dataclasses import dataclass
from fractions import Fraction
import html
import json
from pathlib import Path
import re
import sys
import unicodedata


class SubtitleError(ValueError):
    """An input or transformation is invalid."""


CLOCK = r'[0-9]{2,6}:[0-5][0-9]:[0-5][0-9],[0-9]{3}'
CUE_RANGE = re.compile(fr'({CLOCK})[ \t]+-->[ \t]+({CLOCK})')
TIMESTAMP = re.compile(CLOCK)
INDEX = re.compile(r'[0-9]{1,9}')
RATE = re.compile(r'[0-9]{1,8}(?:\.[0-9]{1,8}|/[0-9]{1,8})?')
MAX_MS = 3_600_000 * 1_000_000 - 1
MAX_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class Cue:
    number: int
    line: int
    start: int
    end: int
    lines: tuple[str, ...]


def milliseconds(text):
    if not TIMESTAMP.fullmatch(text):
        raise SubtitleError('timestamp must be HH:MM:SS,mmm (two to six hour digits)')
    hh, mm, tail = text.split(':')
    ss, ms = tail.split(',')
    return 3600000 * int(hh) + 60000 * int(mm) + 1000 * int(ss) + int(ms)


def clock(ms, sep=','):
    seconds, frac = divmod(ms, 1000)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}{sep}{frac:03}'


def parse(text):
    """Parse a strict SRT subset, preserving text and source line numbers."""
    text = text.removeprefix('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    if '\x00' in text:
        raise SubtitleError('file contains a NUL character')
    cues, block = [], []

    def flush():
        line, number = block[0]
        if len(block) < 3 or not INDEX.fullmatch(number.strip()):
            raise SubtitleError(f'line {line}: expected cue number, timestamp range, and text')
        match = CUE_RANGE.fullmatch(block[1][1].strip())
        if not match:
            raise SubtitleError(f'line {block[1][0]}: invalid timestamp range or unsupported settings')
        start, end = (milliseconds(value) for value in match.groups())
        lines = tuple(value for _, value in block[2:])
        # A cue header inside text often means a missing separator. Avoid silent data loss.
        for (i, current), (_, following) in zip(block[2:], block[3:]):
            if INDEX.fullmatch(current.strip()) and CUE_RANGE.fullmatch(following.strip()):
                raise SubtitleError(f'line {i}: missing blank line before a cue')
        cues.append(Cue(int(number), line, start, end, lines))

    for index, line in enumerate(text.split('\n'), 1):
        if line.strip(' \t'):
            block.append((index, line))
        elif block:
            flush()
            block.clear()
    if block:
        flush()
    if not cues:
        raise SubtitleError('no subtitle cues found')
    return cues


def visible_length(text):
    """Approximate visible characters, ignoring combining marks and format controls."""
    return sum(unicodedata.category(ch)[0] != 'M' and unicodedata.category(ch) != 'Cf' for ch in text)


def audit(cues, min_ms=500, max_ms=7000, columns=42, cps=20, max_lines=2, limit=50):
    findings, count = [], 0

    def flag(code, cue, value=None, other=None):
        nonlocal count
        count += 1
        if len(findings) >= limit:
            return
        result = dict(code=code, cue=cue.number, line=cue.line)
        if value is not None:
            result['value'] = value
        if other is not None:
            result['other_cue'] = other.number
            result['other_line'] = other.line
        findings.append(result)

    previous = None
    for ordinal, cue in enumerate(cues, 1):
        if cue.number != ordinal:
            flag('nonsequential_number', cue, ordinal)
        if previous is not None and cue.start < previous:
            flag('out_of_order', cue)
        previous = cue.start
        duration = cue.end - cue.start
        if duration <= 0:
            flag('nonpositive_duration', cue, duration)
        elif not min_ms <= duration <= max_ms:
            flag('duration_outside_limits', cue, duration)
        lengths = [visible_length(line) for line in cue.lines]
        if len(lengths) > max_lines:
            flag('too_many_lines', cue, len(lengths))
        if max(lengths) > columns:
            flag('line_too_long', cue, max(lengths))
        if duration > 0 and sum(lengths) * 1000 > cps * duration:
            flag('reading_speed', cue, round(sum(lengths) * 1000 / duration, 2))

    # Sorting and tracking the latest end catches overlaps even with nested/out-of-order cues.
    # One finding per cue, not one per pair; touching endpoints are not overlaps.
    furthest = None
    for cue in sorted(cues, key=lambda cue: (cue.start, cue.line)):
        if cue.end <= cue.start:
            continue
        if furthest is not None and cue.start < furthest.end:
            flag('overlap', cue, min(cue.end, furthest.end) - cue.start, furthest)
        if furthest is None or cue.end > furthest.end:
            furthest = cue
    return {'cues': len(cues), 'issues': count, 'omitted_issues': count - len(findings), 'findings': findings}


def transform(cues, rate=Fraction(1), offset=Fraction(0)):
    """Apply an exact affine time mapping, rounding each final endpoint once."""
    if rate <= 0:
        raise SubtitleError('time scale must be positive')
    output = []
    for cue in cues:
        start, end = (round(value * rate + offset) for value in (cue.start, cue.end))
        if not 0 <= start < end <= MAX_MS:
            raise SubtitleError(f'line {cue.line}: mapped range is negative, empty, reversed or too large')
        output.append(Cue(cue.number, cue.line, start, end, cue.lines))
    return output


def mapping(args):
    if args.anchor:
        if args.rate is not None or args.offset_ms is not None or len(args.anchor) != 2:
            raise SubtitleError('supply exactly two anchors, without --rate or --offset-ms')
        (s1, t1), (s2, t2) = [[milliseconds(v) for v in pair] for pair in args.anchor]
        if s1 >= s2 or t1 >= t2:
            raise SubtitleError('anchors must increase in both tracks')
        rate = Fraction(t2 - t1, s2 - s1)
        return rate, t1 - rate * s1
    rate = Fraction(1)
    if args.rate is not None:
        if not RATE.fullmatch(args.rate):
            raise SubtitleError('rate must be a positive decimal or fraction')
        try:
            rate = Fraction(args.rate)
        except ZeroDivisionError as exc:
            raise SubtitleError('rate denominator cannot be zero') from exc
    return rate, args.offset_ms or 0


def render(cues, vtt=False):
    """Renumber SRT, or emit ordered WebVTT with cue text always literal."""
    sep = '.' if vtt else ','
    if vtt:
        cues = sorted(cues, key=lambda cue: (cue.start, cue.line))
    blocks = ['WEBVTT'] if vtt else []
    for number, cue in enumerate(cues, 1):
        time = f'{clock(cue.start, sep)} --> {clock(cue.end, sep)}'
        # Entity escaping also transforms any literal --> inside cue text.
        payload = [html.escape(line, quote=False) for line in cue.lines] if vtt else cue.lines
        blocks.append('\n'.join([time, *payload] if vtt else [str(number), time, *payload]))
    return '\n\n'.join(blocks) + '\n'


def load(path):
    with Path(path).open('rb') as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise SubtitleError('input exceeds 16 MiB')
    return parse(data.decode('utf-8'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    check = sub.add_parser('audit', help='Report timing and readability issues as JSON')
    check.add_argument('input')
    for name, default in [('min-ms', 500), ('max-ms', 7000), ('columns', 42), ('cps', 20), ('max-lines', 2), ('limit', 50)]:
        check.add_argument(f'--{name}', type=int, default=default)
    retime = sub.add_parser('retime', help='Write a new SRT or WebVTT file, never overwriting')
    retime.add_argument('input')
    retime.add_argument('output')
    retime.add_argument('--format', choices=('srt', 'vtt'), default='srt')
    retime.add_argument('--offset-ms', type=int)
    retime.add_argument('--rate', help='Output time divided by source time, e.g. 1001/1000')
    retime.add_argument('--anchor', nargs=2, action='append', metavar=('SOURCE', 'TARGET'),
                        help='Source/target SRT timestamps; repeat exactly twice for two-point sync')
    args = parser.parse_args(argv)
    try:
        cues = load(args.input)
        if args.command == 'audit':
            if not 0 < args.min_ms <= args.max_ms or min(args.columns, args.cps, args.max_lines) <= 0 or not 0 <= args.limit <= 1000:
                raise SubtitleError('invalid audit thresholds')
            result = audit(cues, args.min_ms, args.max_ms, args.columns, args.cps, args.max_lines, args.limit)
            print(json.dumps(result, indent=2))
            return int(bool(result['issues']))
        mapped = transform(cues, *mapping(args))
        text = render(mapped, args.format == 'vtt')
        with Path(args.output).open('x', encoding='utf-8', newline='\n') as out:
            out.write(text)
        print(f'Wrote {len(mapped)} cues.')
        return 0
    except UnicodeError:
        print('subtitle-workbench: input is not valid UTF-8', file=sys.stderr)
    except (SubtitleError, OSError) as exc:
        print(f'subtitle-workbench: {exc}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
