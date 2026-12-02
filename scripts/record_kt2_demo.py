#!/usr/bin/env python3
"""Record an actual command and its terminal output as a short MP4."""

import argparse
import os
import pathlib
import shlex
import subprocess
import tempfile
import textwrap
import time

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 1600, 900
TEXT_X, TEXT_Y, LINE_HEIGHT = 64, 162, 28
VISIBLE_LINES = 24
MARGIN_X = 64


def capture(command, cwd):
    started = time.monotonic()
    events = []
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=dict(os.environ, PYTHONUNBUFFERED="1"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            events.append((time.monotonic() - started, line.rstrip("\r\n")))
        if process.wait():
            raise SystemExit(process.returncode if process.returncode > 0 else 128 - process.returncode)
    return events, time.monotonic() - started


def encode(output, command, events, elapsed, title, font_path, images=()):
    title_font = ImageFont.truetype(str(font_path), 32)
    body_font = ImageFont.truetype(str(font_path), 20)
    small_font = ImageFont.truetype(str(font_path), 16)
    columns = int((WIDTH - 2 * MARGIN_X) / body_font.getlength("M"))
    wrapper = textwrap.TextWrapper(
        width=columns, expand_tabs=True, replace_whitespace=False, drop_whitespace=False,
        break_on_hyphens=False,
    )
    screen = [(line, "#9ed5ff") for line in wrapper.wrap("$ " + shlex.join(command))]

    with tempfile.TemporaryDirectory(prefix="kt2-video-", dir=output.parent) as temp:
        temp = pathlib.Path(temp)
        manifest = ["ffconcat version 1.0"]

        def append_frame(event_time, duration, done=False, picture=None):
            canvas = Image.new("RGB", (WIDTH, HEIGHT), "#10151e")
            draw = ImageDraw.Draw(canvas)
            draw.text((TEXT_X, 28), title, font=title_font, fill="#f3f6fa")
            if picture is not None:
                draw.text((TEXT_X, 72), f"Image: {picture}", font=small_font, fill="#9eafc5")
                with Image.open(picture) as image:
                    image = image.convert("RGB")
                    image.thumbnail((WIDTH - 72, HEIGHT - 140))
                    canvas.paste(image, ((WIDTH - image.width) // 2, 102))
                filename = f"frame-{(len(manifest) - 1) // 2:04d}.png"
                canvas.save(temp / filename)
                manifest.extend((f"file {filename}", f"duration {duration:.3f}"))
                return
            draw.rounded_rectangle((36, 102, WIDTH - 36, HEIGHT - 38), 18, fill="#192230")
            draw.line((TEXT_X, 142, WIDTH - TEXT_X, 142), fill="#33465c", width=1)
            draw.text((TEXT_X, 72), "Recorded command output   /   Idle pauses shortened",
                      font=small_font, fill="#9eafc5")
            status = f"{event_time:.1f} s  /  EXIT 0" if done else f"{event_time:.1f} s  /  RUNNING"
            draw.text((WIDTH - TEXT_X, 125), status, font=small_font, anchor="rm",
                      fill="#abdfb8" if done else "#abc1d9")
            for index, (line, color) in enumerate(screen[-VISIBLE_LINES:]):
                draw.text((TEXT_X, TEXT_Y + index * LINE_HEIGHT), line, font=body_font, fill=color)
            filename = f"frame-{(len(manifest) - 1) // 2:04d}.png"
            canvas.save(temp / filename)
            manifest.extend((f"file {filename}", f"duration {duration:.3f}"))

        previous = 0.0
        for index, (seconds, line) in enumerate(events):
            hold = min(1.4, max(0.12, seconds - previous))
            append_frame(previous, max(hold, 1.0) if index == 0 else hold)
            screen.extend((part, "#edf2f7") for part in wrapper.wrap(line) or [""])
            previous = seconds
        append_frame(elapsed, 5.0, done=True)
        for picture in images:
            append_frame(elapsed, 7.0, picture=picture)
        manifest.append(manifest[-2])
        (temp / "frames.ffconcat").write_text("\n".join(manifest) + "\n", encoding="utf-8")
        rendered = temp / "demo.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "concat",
             "-i", "frames.ffconcat", "-vf", "fps=30", "-c:v", "libx264", "-preset", "fast",
             "-crf", "19", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(rendered)],
            cwd=temp,
            check=True,
        )
        os.replace(rendered, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--cwd", type=pathlib.Path, default=pathlib.Path.cwd())
    parser.add_argument("--title", default="Mooncake / Checkpoint 2")
    parser.add_argument("--font", type=pathlib.Path, default=pathlib.Path("/System/Library/Fonts/Menlo.ttc"))
    parser.add_argument("--image", type=pathlib.Path, action="append", default=[],
                        help="PNG relative to --cwd, shown for 7 s after the output")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("specify the actual command after --")
    output = args.output.resolve()
    if output.suffix.lower() != ".mp4":
        parser.error("--output must end in .mp4")
    output.parent.mkdir(parents=True, exist_ok=True)
    events, elapsed = capture(command, args.cwd)
    encode(output, command, events, elapsed, args.title, args.font, args.image)
    print(f"Recorded {output}")


if __name__ == "__main__":
    main()
