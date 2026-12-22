"""Make docs/assets/fieldlock-demo.gif from REAL command output.

Purpose: the README terminal GIF must never show invented numbers.
This script actually runs `fieldlock demo --offline` and the offline
sample `fieldlock run ...`, captures their stdout, and renders a
terminal-look GIF (typing effect, output lines appearing, final
summary highlighted) with Pillow.

Trimming, honestly: the demo prints a long JSON report. The GIF shows
selected lines from it verbatim, with a dim "..." line wherever lines
were skipped. The sample-run output is shown in full except its last
"Files: ..." line, which is too wide for the frame; a "..." marks
that too. No number is edited.

The sample run is executed in a temporary copy of
examples/sample-input/ so the default output folder name in the
captured report is exactly what a user in that folder would see,
without leaving output files in the repo.

Pillow is a docs-only tool here, not a FieldLock dependency:
    pip install pillow
    python scripts/make_demo_gif.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "docs" / "assets" / "fieldlock-demo.gif"

WIDTH, HEIGHT = 900, 600
TITLE_H = 38
PAD_X, PAD_TOP = 26, TITLE_H + 18
FONT_SIZE = 15
LINE_H = 22
VISIBLE = (HEIGHT - PAD_TOP - 16) // LINE_H

BG = (13, 17, 23)
TITLE_BG = (22, 27, 34)
BORDER = (48, 54, 61)
TEXT = (201, 209, 217)
CMD = (240, 246, 252)
PROMPT = (63, 185, 80)
DIM = (110, 118, 129)
GREEN = (126, 231, 135)
HL_BG = (18, 53, 36)
DOTS = [(248, 81, 73), (210, 153, 34), (63, 185, 80)]

FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
]
FONT_BOLD_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
]


def _font(paths: list[str]) -> ImageFont.FreeTypeFont:
    for path in paths:
        if Path(path).exists():
            return ImageFont.truetype(path, FONT_SIZE)
    return ImageFont.load_default()  # type: ignore[return-value]


FONT = _font(FONT_PATHS)
FONT_BOLD = _font(FONT_BOLD_PATHS)

# A rendered line: (text, kind) where kind is prompt/cmd/out/dim/hl.
Line = tuple[str, str]


def fieldlock_cmd() -> list[str]:
    override = os.environ.get("FIELDLOCK_BIN")
    if override:
        return [override]
    venv_bin = REPO / ".venv" / "bin" / "fieldlock"
    if venv_bin.exists():
        return [str(venv_bin)]
    found = shutil.which("fieldlock")
    if found:
        return [found]
    return [sys.executable, "-m", "fieldlock"]


def capture() -> tuple[list[Line], list[Line]]:
    """Run both commands for real; return (demo lines, run lines)."""
    base = fieldlock_cmd()
    demo = subprocess.run([*base, "demo", "--offline"], cwd=REPO,
                          capture_output=True, text=True, check=True)
    demo_lines = demo.stdout.splitlines()

    def pick(needle: str) -> str:
        for line in demo_lines:
            if needle in line:
                return line
        raise SystemExit(f"demo output missing expected line: {needle!r}")

    # Selected verbatim lines; "..." marks every skipped block.
    demo_shown: list[Line] = [
        (demo_lines[0], "out"),                       # {
        (pick('"abstentions"'), "out"),
        (pick('"demo"'), "out"),
        (pick('"diff_summary"'), "out"),
        (pick('"ambiguous_human"'), "out"),
        (pick('"removed_destructive"'), "out"),
        (pick('"semantic_reextract"'), "out"),
        (pick('"unchanged_locked"'), "out"),
        ("  },", "out"),
        ("  ...", "dim"),
        (pick('"gold_queries_passed"'), "hl"),
        ("  ...", "dim"),
        (pick('"locked_field_violations"'), "hl"),
        ("  ...", "dim"),
        (pick('  "migrated_records":'), "hl"),
        ("}", "out"),
    ]

    sample = REPO / "examples" / "sample-input"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name in ("schemas.py", "records.jsonl", "evidence.jsonl",
                     "fixtures.json"):
            shutil.copy2(sample / name, work / name)
        run = subprocess.run(
            [*base, "run", "--v1", "schemas:RecordV1",
             "--v2", "schemas:RecordV2", "--records", "records.jsonl",
             "--evidence", "evidence.jsonl", "--fixtures", "fixtures.json",
             "--approved-by", "your-name", "--yes"],
            cwd=work, capture_output=True, text=True, check=True)
    run_lines = run.stdout.splitlines()
    for needle in ("Records updated OK:", "Locked fields changed:"):
        if not any(needle in line for line in run_lines):
            raise SystemExit(f"run output missing expected line: {needle!r}")
    # Full output except the final wide "Files: ..." line (marked).
    shown = [ln for ln in run_lines if not ln.strip().startswith("Files:")]
    run_shown: list[Line] = []
    in_summary = False
    for ln in shown:
        if ln.startswith("Done. Simple report:"):
            in_summary = True
        run_shown.append((ln, "hl" if in_summary else "out"))
    run_shown.append(("  ...", "dim"))
    return demo_shown, run_shown


def render(lines: list[Line], cursor: bool = False) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, WIDTH, TITLE_H], fill=TITLE_BG)
    draw.line([0, TITLE_H, WIDTH, TITLE_H], fill=BORDER)
    for i, color in enumerate(DOTS):
        x = 20 + i * 24
        draw.ellipse([x, TITLE_H // 2 - 6, x + 12, TITLE_H // 2 + 6],
                     fill=color)
    title = "fieldlock — terminal"
    tw = draw.textlength(title, font=FONT)
    draw.text(((WIDTH - tw) / 2, TITLE_H // 2 - FONT_SIZE // 2 - 1),
              title, font=FONT, fill=DIM)

    view = lines[-VISIBLE:]
    y = PAD_TOP
    for text, kind in view:
        if kind == "hl":
            draw.rectangle([PAD_X - 8, y - 2, WIDTH - PAD_X + 8,
                            y + LINE_H - 2], fill=HL_BG)
        color = {"cmd": CMD, "dim": DIM, "hl": GREEN}.get(kind, TEXT)
        font = FONT_BOLD if kind in ("cmd", "hl") else FONT
        if text.startswith("$ "):
            draw.text((PAD_X, y), "$", font=FONT_BOLD, fill=PROMPT)
            draw.text((PAD_X + draw.textlength("$ ", font=FONT), y),
                      text[2:], font=font, fill=color)
        else:
            draw.text((PAD_X, y), text, font=font, fill=color)
        y += LINE_H
    if cursor and view:
        last = view[-1][0]
        x = PAD_X + draw.textlength(last + " ", font=FONT)
        y -= LINE_H
        draw.rectangle([x, y + 2, x + 9, y + FONT_SIZE + 4], fill=PROMPT)
    return img


def build_frames(demo: list[Line], run: list[Line]):
    """Return (frames, durations_ms). Total is roughly 30 seconds."""
    frames: list[Image.Image] = []
    durations: list[int] = []
    lines: list[Line] = []

    def add(duration_ms: int, cursor: bool = False) -> None:
        frames.append(render(lines, cursor=cursor))
        durations.append(duration_ms)

    def type_command(command_lines: list[str], ms_per_frame: int = 90,
                     chars_per_frame: int = 2) -> None:
        for i, cmd in enumerate(command_lines):
            prefix = "$ " if i == 0 else "  "
            shown = 0
            lines.append((prefix, "cmd"))
            while shown < len(cmd):
                shown = min(len(cmd), shown + chars_per_frame)
                lines[-1] = (prefix + cmd[:shown], "cmd")
                add(ms_per_frame, cursor=True)
            add(160, cursor=True)

    def show_output(output: list[Line], ms_per_line: int = 420) -> None:
        for line in output:
            lines.append(line)
            add(ms_per_line)

    # Scene 1: offline demo.
    lines.append(("$ ", "cmd"))
    add(700, cursor=True)
    lines.pop()
    type_command(["fieldlock demo --offline"], ms_per_frame=80,
                 chars_per_frame=2)
    add(600)
    show_output(demo, ms_per_line=450)
    add(1000)

    # Scene 2: sample run (scrolls naturally past the demo output).
    type_command([
        "cd examples/sample-input",
    ], ms_per_frame=80, chars_per_frame=2)
    type_command([
        "fieldlock run --v1 schemas:RecordV1 --v2 schemas:RecordV2 \\",
        "--records records.jsonl --evidence evidence.jsonl \\",
        "--fixtures fixtures.json --approved-by your-name --yes",
    ], ms_per_frame=85, chars_per_frame=3)
    add(600)
    show_output(run, ms_per_line=400)

    # Final hold on the highlighted summary, cursor back at a prompt.
    lines.append(("$ ", "cmd"))
    add(3000, cursor=True)
    return frames, durations


def main() -> int:
    demo, run = capture()
    frames, durations = build_frames(demo, run)
    # Limited palette keeps the file small; flat colours compress well.
    paletted = [f.quantize(colors=128, method=Image.Quantize.MEDIANCUT)
                for f in frames]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    paletted[0].save(
        OUT, save_all=True, append_images=paletted[1:],
        duration=durations, loop=0, optimize=True, disposal=1)
    size_kb = OUT.stat().st_size / 1024
    print(f"wrote {OUT}  frames={len(frames)}  "
          f"duration={sum(durations) / 1000:.1f}s  size={size_kb:.0f} KiB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
