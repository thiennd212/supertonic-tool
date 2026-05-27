"""Clean YouTube auto-captions:
- Drop "rolling" cues (very short duration, content is just preview of next)
- For multi-line cues, keep only the NEW (last) line
- Merge consecutive cues that share text
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")
import srt as srt_lib
from pathlib import Path
from datetime import timedelta

src = Path(sys.argv[1]); dst = Path(sys.argv[2])
items = list(srt_lib.parse(src.read_text(encoding="utf-8")))
out = []
prev_last = None
for it in items:
    lines = [l.strip() for l in it.content.splitlines() if l.strip()]
    if not lines:
        continue
    duration = (it.end - it.start).total_seconds()
    # Skip rolling-only cues (<50ms)
    if duration < 0.05:
        continue
    new_line = lines[-1]
    if new_line == prev_last:
        continue
    prev_last = new_line
    out.append(srt_lib.Subtitle(
        index=len(out) + 1,
        start=it.start,
        end=it.end,
        content=new_line,
    ))

dst.write_text(srt_lib.compose(out), encoding="utf-8")
print(f"Cleaned: {len(items)} cues -> {len(out)} cues")
