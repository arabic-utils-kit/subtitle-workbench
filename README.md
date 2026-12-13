# Subtitle Workbench

**Find timing and readability problems before handing off a subtitle file.** Audit an SRT track, repair a constant timing offset or gradual drift, and export a new SRT or a plain-text WebVTT track. It runs offline and never overwrites a file.

يفحص توقيت الترجمة النصية وسرعة القراءة، ويصحّح الإزاحة أو الانحراف التدريجي باستخدام نقطتي مزامنة، من دون تعديل الملف الأصلي.

## Quick start

Use Python 3.10+ from the repository root. No installation or network access is needed.

```sh
python subtitle_workbench.py audit examples/scene.srt
python subtitle_workbench.py audit examples/needs_review.srt --limit 10
python subtitle_workbench.py retime examples/scene.srt shifted.srt --offset-ms 500
```

The first audit reports three cues with no issues. The second flags short and fast cues, numbering, order and overlaps. Audit produces JSON with 1-based cue/line references but no subtitle text. Exit `0` means clear, `1` means audit findings, `2` means invalid command/input or failed output.

## Fix a track that drifts

Pick two widely spaced subtitle timestamps, find where each should land in the target cut, and pass both source/target pairs. For example, this moves the first cue from `00:00:02,000` to `00:00:03,000` and the third from `00:00:10,000` to `00:00:11,500`:

```sh
python subtitle_workbench.py retime examples/scene.srt synced.vtt --format vtt \
  --anchor 00:00:02,000 00:00:03,000 \
  --anchor 00:00:10,000 00:00:11,500
```

Use `--rate 1001/1000 --offset-ms 250` instead if you know the ratio and shift. The tool applies `target_time = source_time * rate + offset`. Anchors and rate/offset options cannot be combined. Times use exact rational arithmetic until output, then round to the nearest millisecond (half to even). If any transformed cue has a negative or invalid range, nothing is written. The tool cannot solve timing jumps from scene edits, and it does not analyze audio. Always check a middle cue and the end in your player.

## What the audit checks

| Check | Default or rule |
| --- | --- |
| Duration | 500 to 7000 ms (`--min-ms`, `--max-ms`); zero and negative durations always fail. |
| Line length | At most 42 estimated characters (`--columns`). |
| Reading speed | At most 20 estimated characters per second (`--cps`). |
| Lines per cue | At most two (`--max-lines`). |
| Cue sequence | Numbers begin at one and increment; timestamps do not go backward. |
| Overlap | One finding per overlapping cue in chronological order, referencing an active earlier cue. Touching endpoints are allowed. |

`--limit` caps displayed findings while preserving the total. Character counts ignore combining marks and format controls, useful for vowel marks in Arabic. They include spaces and markup and are approximate; not all emoji and shaping sequences count as one character. These are adjustable heuristics, not a broadcast certification or a universal language standard.

## Formats and limits

Reads UTF-8 SubRip with optional BOM, LF/CRLF/CR, sequential or irregular numeric cue IDs, and comma milliseconds. Cue blocks need a blank separator. Nonstandard timestamp settings and files larger than 16 MiB are not supported. SRT output preserves cue text and order, normalizes line endings and renumbers cues. WebVTT output sorts by start time and escapes subtitle text so it is literal: styling markup becomes visible text rather than WebVTT styling. Neither output mode automatically fixes a flagged overlap or readability issue. Paths for input and output must differ; existing files are protected, including paths to the input.

References: [Library of Congress SubRip format](https://www.loc.gov/preservation/digital/formats/fdd/fdd000569.shtml), [Library of Congress WebVTT format](https://loc.gov/preservation/digital/formats/fdd/fdd000567.shtml), and [Netflix Timed Text general guide](https://partnerhelp.netflixstudios.com/hc/en-us/articles/215758617-Timed-Text-Style-Guide-General-Requirements). The last guide illustrates why readability thresholds matter; the defaults above are not a Netflix delivery profile.

Run `python -m unittest -v`. The example tracks are fictional. MIT licensed.
