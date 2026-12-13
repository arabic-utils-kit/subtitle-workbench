from fractions import Fraction
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from subtitle_workbench import Cue, MAX_MS, SubtitleError, audit, clock, milliseconds, parse, render, transform, visible_length


SCRIPT = Path(__file__).with_name('subtitle_workbench.py')
SRT = '1\n00:00:02,000 --> 00:00:04,800\nمرحبًا & <i>text</i> --> end\n\n2\n00:00:06,000 --> 00:00:08,000\nSecond\n'


class CoreTests(unittest.TestCase):
    def test_roundtrip_multilingual_bom_crlf_and_no_final_newline(self):
        modified = '\ufeff' + SRT.rstrip('\n').replace('\n', '\r\n')
        self.assertEqual(render(parse(modified)), SRT)
        self.assertEqual([cue.line for cue in parse(modified)], [1, 5])

    def test_invalid_timestamp_header_and_nul(self):
        for bad in ['', '\x00', '1\nxx\nText', '1\n00:00:00,000 --> 00:00:01,000 X1:1\nText']:
            with self.subTest(bad=bad), self.assertRaises(SubtitleError):
                parse(bad)
        with self.assertRaisesRegex(SubtitleError, 'line 4: missing blank'):
            parse(SRT.replace('\n\n2', '\n2'))

    def test_timestamp_validation_and_boundary_roundtrip(self):
        for value in [0, 59999, 60000, 3600001, MAX_MS]:
            self.assertEqual(milliseconds(clock(value)), value)
        for text in ['-01:00:00,000', '00:59:60,000', '00:00:59.000', '1000000:00:00,000', '０１:00:00,000']:
            with self.subTest(text=text), self.assertRaises(SubtitleError):
                milliseconds(text)

    def test_nested_and_out_of_order_overlaps_and_touching(self):
        cues = [Cue(1, 1, 0, 1000, ('A',)), Cue(2, 5, 900, 1100, ('B',)),
                Cue(3, 9, 200, 300, ('C',)), Cue(4, 13, 1100, 1200, ('D',))]
        results = [f for f in audit(cues, min_ms=1)['findings'] if f['code'] == 'overlap']
        self.assertEqual([(r['cue'], r['other_cue'], r['value']) for r in results], [(3, 1, 100), (2, 1, 100)])
        self.assertIn('out_of_order', [f['code'] for f in audit(cues)['findings']])

    def test_seeded_overlap_against_pairwise_reference(self):
        rng = random.Random(8)
        cues = [Cue(i, i * 4, start, start + rng.randrange(1, 11), ('A',))
                for i, start in enumerate(rng.sample(range(150), 80), 1)]
        ordered = sorted(cues, key=lambda c: c.start)
        expected = {c.number for i, c in enumerate(ordered) if any(c.start < p.end for p in ordered[:i])}
        actual = {r['cue'] for r in audit(cues, min_ms=1, limit=1000)['findings'] if r['code'] == 'overlap'}
        self.assertEqual(actual, expected)

    def test_duration_readability_and_limit(self):
        cues = [Cue(2, 1, 1, 1, ('one',)), Cue(3, 5, 2, 3, ('one', 'too long', 'three'))]
        report = audit(cues, columns=3, limit=2)
        self.assertEqual(report['issues'], 7)
        self.assertEqual(report['omitted_issues'], 5)
        self.assertEqual(visible_length('اَل\u200fب'), 3)

    def test_exact_rate_and_half_even(self):
        cues = [Cue(1, 1, 1, 3, ('A',)), Cue(2, 5, 100000, 102000, ('B',))]
        mapped = transform(cues, Fraction(1, 2))
        self.assertEqual([(c.start, c.end) for c in mapped], [(0, 2), (50000, 51000)])

    def test_transform_rejects_invalid_input_or_output_bounds(self):
        for rate, offset in [(0, 0), (1, -2), (Fraction(1, 9), 0), (1, MAX_MS)]:
            with self.subTest(rate=rate, offset=offset), self.assertRaises(SubtitleError):
                transform([Cue(1, 1, 1, 2, ('A',))], rate, offset)
        with self.assertRaises(SubtitleError):
            transform([Cue(1, 1, 500, 500, ('A',))])

    def test_webvtt_text_escaping_and_order(self):
        data = render(parse(SRT)[::-1], vtt=True)
        self.assertTrue(data.startswith('WEBVTT\n\n00:00:02.000 --> 00:00:04.800\n'))
        self.assertIn('&amp; &lt;i&gt;text&lt;/i&gt; --&gt; end', data)
        self.assertNotIn('\n1\n', data)


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.source = root / 'source.srt'
        self.out = root / 'out.srt'
        self.source.write_text(SRT, encoding='utf-8')

    def invoke(self, *args, code=0):
        result = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        return result.stdout or result.stderr

    def test_audit_issues_and_invalid_thresholds(self):
        report = json.loads(self.invoke('audit', self.source, '--cps', 2, code=1))
        self.assertEqual(report['issues'], 2)
        self.assertIn('threshold', self.invoke('audit', self.source, '--min-ms', 9000, code=2))

    def test_two_point_sync_maps_both_anchors_and_intermediate_cues(self):
        self.invoke('retime', self.source, self.out, '--anchor', '00:00:02,000', '00:00:03,000',
                    '--anchor', '00:00:06,000', '00:00:08,000')
        cues = parse(self.out.read_text(encoding='utf-8'))
        self.assertEqual([(x.start, x.end) for x in cues], [(3000, 6500), (8000, 10500)])

    def test_existing_output_and_source_never_overwritten(self):
        self.out.write_text('Existing data', encoding='utf-8')
        self.invoke('retime', self.source, self.out, code=2)
        self.invoke('retime', self.source, self.source, code=2)
        self.assertEqual(self.out.read_text(encoding='utf-8'), 'Existing data')
        self.assertEqual(self.source.read_text(encoding='utf-8'), SRT)

    def test_bad_mapping_does_not_create_file(self):
        for options in [('--rate', '1/0'), ('--offset-ms', '-5000'),
                        ('--anchor', '00:00:02,000', '00:00:01,000'),
                        ('--anchor', '00:00:02,000', '00:00:02,000',
                         '--anchor', '00:00:04,000', '00:00:01,000')]:
            self.invoke('retime', self.source, self.out, *options, code=2)
            self.assertFalse(self.out.exists())

    def test_bad_utf8_is_clean_error(self):
        self.source.write_bytes(b'\xfe\xff')
        self.assertIn('UTF-8', self.invoke('audit', self.source, code=2))


if __name__ == '__main__':
    unittest.main()
