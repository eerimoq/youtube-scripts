#!/usr/bin/env python3
"""Make gource videos of how Moblin evolved, with a statistics panel.

Renders the history of ../moblin with gource, next to a panel with the date,
commits, contributors, files, lines of Swift and files by type. The 16:9 video
is written to videos/gource/gource.mp4 and the 9:16 one to
shorts/gource/gource-9x16.mp4, both in parallel. The audio is
assets/gource-music.webm.

--thumbnail FRAME writes videos/gource/gource-thumbnail.jpg and
shorts/gource/gource-thumbnail-9x16.jpg instead: the given frame of the
rendered video (starting at 0, as shown by mpv) with --title in big letters in the
middle of the video (landscape) or the tree (portrait).
"""

import argparse
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

import make_short

REPO = Path(__file__).resolve().parent.parent
DEFAULT_MOBLIN = REPO.parent / "moblin"
DEFAULT_AUDIO = REPO / "assets/gource-music.webm"
OUTPUTS = {
    "landscape": REPO / "videos/gource/gource.mp4",
    "portrait": REPO / "shorts/gource/gource-9x16.mp4",
}
THUMBNAILS = {
    "landscape": REPO / "videos/gource/gource-thumbnail.jpg",
    "portrait": REPO / "shorts/gource/gource-thumbnail-9x16.jpg",
}
BACKGROUND = (16, 16, 20)
OTHER_COLOR = "6B7280"
COLORS = {
    "swift": "F0623A",
    "png": "3FA9F5",
    "h": "A78BFA",
    "svg": "4ADE80",
    "json": "FACC15",
    "py": "2DD4BF",
    "html": "F472B6",
    "md": "E2E8F0",
    "mp3": "A3E635",
    "css": "818CF8",
}
LOGO = Path("docs/logos/default/logo-default.png")  # In the Moblin repository.
LOGO_H = 84  # Height of the logo left of "Moblin" in the panel.
LOGO_GAP = 14  # Between the logo and "Moblin".
FONT = "/System/Library/Fonts/SFNS.ttf"
MONO_FONT = "/System/Library/Fonts/SFNSMono.ttf"


@dataclass
class Layout:
    tree_size: tuple[int, int]
    panel_size: tuple[int, int]
    stack: str
    title_x: int  # Default center of the thumbnail's title.
    title_y: int
    title_size: int  # Default font size of the thumbnail's title.


LAYOUTS = {
    "landscape": Layout((1440, 1080), (480, 1080), "[1][0]hstack", 960, 540, 150),
    "portrait": Layout((1080, 1280), (1080, 640), "[0][1]vstack", 540, 640, 150),
}


def music_end(audio_path):
    """Return when the music in audio_path ends, ignoring trailing silence."""
    output = subprocess.run(
        ["ffmpeg", "-i", str(audio_path), "-af", "silencedetect=n=-50dB:d=0.3", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    ).stderr
    duration = float(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(audio_path)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    silence_start = None
    for line in output.splitlines():
        if "silence_start:" in line:
            silence_start = float(line.split("silence_start:")[1])
        elif "silence_end:" in line:
            silence_end = float(line.split("silence_end:")[1].split("|")[0])
            if silence_end < duration - 0.1:
                silence_start = None
    if silence_start is None:
        return duration
    return silence_start


def extension(path):
    name = path.rsplit("/", 1)[-1]
    if "." not in name.lstrip("."):
        return "other"
    return name.rsplit(".", 1)[-1].lower()


def color_of(ext):
    return COLORS.get(ext, OTHER_COLOR)


def rgb(hex_color):
    return tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))


def git(repository, *args):
    return subprocess.run(
        ["git", "-C", str(repository), *args], capture_output=True, text=True, check=True
    ).stdout.splitlines()


def create_log(repository, path):
    raw_path = path.with_suffix(".raw")
    subprocess.run(["gource", "--output-custom-log", str(raw_path), str(repository)], check=True)
    files = []
    with open(raw_path, encoding="utf-8") as fin, open(path, "w", encoding="utf-8") as fout:
        for line in fin:
            ts, user, action, file = line.rstrip("\n").split("|")[:4]
            fout.write(f"{ts}|{user}|{action}|{file}|{color_of(extension(file))}\n")
            files.append((int(ts), action, file))
    return files


def load_commits(repository):
    commits = []
    for line in git(repository, "log", "--format=%at|%an"):
        ts, author = line.split("|", 1)
        commits.append((int(ts), author))
    commits.sort()
    return commits


def load_swift_changes(repository):
    changes = []
    ts = 0
    for line in git(repository, "log", "--numstat", "--format=@%at"):
        if line.startswith("@"):
            ts = int(line[1:])
        elif line:
            added, deleted, path = line.split("\t", 2)
            if added != "-" and path.rstrip("}").endswith(".swift"):
                changes.append((ts, int(added) - int(deleted)))
    changes.sort()
    return changes


class Timeline:
    def __init__(self, commits, swift_changes, files):
        self.commits = commits
        self.swift_changes = swift_changes
        self.files = files
        self.commit_index = 0
        self.swift_index = 0
        self.file_index = 0
        self.authors = set()
        self.swift_lines = 0
        self.existing = set()
        self.by_extension: Counter[str] = Counter()

    def advance(self, until):
        while self.commit_index < len(self.commits) and self.commits[self.commit_index][0] <= until:
            self.authors.add(self.commits[self.commit_index][1])
            self.commit_index += 1
        while self.swift_index < len(self.swift_changes) and self.swift_changes[self.swift_index][0] <= until:
            self.swift_lines += self.swift_changes[self.swift_index][1]
            self.swift_index += 1
        while self.file_index < len(self.files) and self.files[self.file_index][0] <= until:
            _, action, path = self.files[self.file_index]
            if action == "D":
                if path in self.existing:
                    self.existing.remove(path)
                    self.by_extension[extension(path)] -= 1
            elif path not in self.existing:
                self.existing.add(path)
                self.by_extension[extension(path)] += 1
            self.file_index += 1


def load_font(path, size, weight):
    font = ImageFont.truetype(path, size)
    font.set_variation_by_name(weight)
    return font


class Panel:
    def __init__(self, layout_name, logo_path):
        self.layout_name = layout_name
        self.size = LAYOUTS[layout_name].panel_size
        logo = Image.open(logo_path).convert("RGBA")
        self.logo = logo.resize((round(logo.width * LOGO_H / logo.height), LOGO_H), Image.LANCZOS)
        self.title_font = load_font(FONT, 64, "Bold")
        self.date_font = load_font(MONO_FONT, 34, "Medium")
        self.label_font = load_font(FONT, 22, "Regular")
        self.value_font = load_font(MONO_FONT, 38, "Semibold")
        self.header_font = load_font(FONT, 20, "Semibold")
        self.extension_font = load_font(FONT, 24, "Medium")
        self.count_font = load_font(MONO_FONT, 22, "Regular")

    def render(self, ts, timeline):
        image = Image.new("RGB", self.size, BACKGROUND)
        draw = ImageDraw.Draw(image)
        stats = [
            ("Commits", timeline.commit_index),
            ("Contributors", len(timeline.authors)),
            ("Files", len(timeline.existing)),
            ("Lines of Swift", timeline.swift_lines),
        ]
        types = sorted(
            ((count, ext) for ext, count in timeline.by_extension.items() if count > 0), reverse=True
        )[:10]
        date = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        if self.layout_name == "landscape":
            self.draw_heading(image, draw, 48, 48, date)
            draw.line((48, 200, 432, 200), fill=(48, 48, 56), width=2)
            self.draw_stats(draw, 48, 224, 88, stats)
            self.draw_types(draw, 48, 432, 580, 42, types)
        else:
            self.draw_heading(image, draw, 64, 40, date)
            self.draw_stats(draw, 64, 196, 104, stats)
            self.draw_types(draw, 560, 1016, 48, 54, types)
        return image

    def draw_heading(self, image, draw, x, y, date):
        """The logo and "Moblin", with the logo's bottom on the text's baseline,
        and the date below them."""
        text_x = x + self.logo.width + LOGO_GAP
        draw.text((text_x, y), "Moblin", font=self.title_font, fill=(255, 255, 255))
        baseline = draw.textbbox((text_x, y), "M", font=self.title_font)[3]
        image.paste(self.logo, (x, baseline - LOGO_H + 6), self.logo)
        draw.text((x, y + 86), date, font=self.date_font, fill=(200, 200, 210))

    def draw_stats(self, draw, x, y, step, stats):
        for i, (label, value) in enumerate(stats):
            draw.text((x, y + i * step), label, font=self.label_font, fill=(150, 154, 166))
            draw.text((x, y + i * step + 28), f"{value:,}", font=self.value_font, fill=(255, 255, 255))

    def draw_types(self, draw, left, right, y, step, types):
        draw.text((left, y), "FILES BY TYPE", font=self.header_font, fill=(150, 154, 166))
        if not types:
            return
        top = types[0][0]
        bar_left = left + 96
        bar_max = right - bar_left - 80
        for i, (count, ext) in enumerate(types):
            row = y + 44 + i * step
            draw.text((left, row), ext, font=self.extension_font, fill=(230, 230, 236))
            width = max(4, round(bar_max * count / top))
            draw.rounded_rectangle(
                (bar_left, row + 6, bar_left + width, row + 26), radius=4, fill=rgb(color_of(ext))
            )
            draw.text((right, row + 2), f"{count:,}", font=self.count_font, fill=(200, 200, 210), anchor="ra")


def render_tree(log_path, layout, seconds_per_day, fps, output):
    width, height = layout.tree_size
    gource = subprocess.Popen(
        [
            "gource",
            f"-{width}x{height}",
            "--seconds-per-day",
            str(seconds_per_day),
            "--auto-skip-seconds",
            "10",
            "--stop-at-end",
            "--hide",
            "filenames,mouse,progress,date",
            "--background-colour",
            "".join(f"{c:02X}" for c in BACKGROUND),
            "--max-file-lag",
            "0.1",
            "--bloom-multiplier",
            "0.8",
            "--padding",
            "1.1",
            "-r",
            str(fps),
            "-o",
            "-",
            str(log_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "fatal",
            "-r",
            str(fps),
            "-f",
            "image2pipe",
            "-vcodec",
            "ppm",
            "-i",
            "-",
            "-vcodec",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "12",
            "-pix_fmt",
            "yuv420p",
            str(output),
        ],
        stdin=gource.stdout,
        check=True,
    )
    gource.wait()


def compose(
    tree_path, audio_path, layout_name, timeline, start, end, seconds_per_day, fps, duration, logo_path, output
):
    layout = LAYOUTS[layout_name]
    width, height = layout.panel_size
    ffmpeg = subprocess.Popen(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(tree_path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-i",
            str(audio_path),
            "-filter_complex",
            f"{layout.stack},format=yuv420p[video]",
            "-map",
            "[video]",
            "-map",
            "2:a",
            "-t",
            str(duration),
            "-vcodec",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-acodec",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output),
        ],
        stdin=subprocess.PIPE,
    )
    assert ffmpeg.stdin is not None
    panel = Panel(layout_name, logo_path)
    for frame in range(round(duration * fps)):
        ts = min(start + frame / fps / seconds_per_day * 86400, end)
        timeline.advance(ts)
        ffmpeg.stdin.write(panel.render(ts, timeline).tobytes())
    ffmpeg.stdin.close()
    if ffmpeg.wait() != 0:
        raise Exception("ffmpeg failed")


def render(layout_name, directory, log_path, files, commits, swift_changes, seconds_per_day, args):
    tree_path = directory / f"tree-{layout_name}.mp4"
    output = OUTPUTS[layout_name]
    output.parent.mkdir(parents=True, exist_ok=True)
    print(f"Rendering {output}")
    render_tree(log_path, LAYOUTS[layout_name], seconds_per_day, args.fps, tree_path)
    compose(
        tree_path,
        args.audio,
        layout_name,
        Timeline(commits, swift_changes, files),
        files[0][0],
        files[-1][0],
        seconds_per_day,
        args.fps,
        args.duration,
        args.moblin / LOGO,
        output,
    )


def video_size(layout):
    tree_w, tree_h = layout.tree_size
    panel_w, panel_h = layout.panel_size
    if "hstack" in layout.stack:
        return tree_w + panel_w, tree_h
    return tree_w, tree_h + panel_h


def make_thumbnail(layout_name, args, directory):
    """The given frame of the rendered video, with the title in the middle of the
    video (landscape) or the tree (portrait)."""
    layout = LAYOUTS[layout_name]
    video = OUTPUTS[layout_name]
    output = THUMBNAILS[layout_name]
    width, height = video_size(layout)
    x = layout.title_x
    y = args.title_y if args.title_y is not None else layout.title_y
    size = args.title_size or layout.title_size
    ass = directory / f"title-{layout_name}.ass"
    ass.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{make_short.FONT} Heavy,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,9,5,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:10.00,Title,,0,0,0,,{{\\pos({x},{y})}}{make_short.title_text(args.title)}
""")
    frame = directory / f"frame-{layout_name}.png"
    make_short.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf",
                    f"select=eq(n\\,{args.thumbnail})", "-frames:v", "1", str(frame)])
    make_short.run(["ffmpeg", "-v", "error", "-y", "-i", str(frame), "-vf", f"ass='{ass}'",
                    "-frames:v", "1", "-q:v", "2", str(output)])
    print(f"Wrote {output}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--moblin", type=Path, default=DEFAULT_MOBLIN, help="Moblin repository. Default: %(default)s."
    )
    parser.add_argument("--audio", type=Path, default=DEFAULT_AUDIO, help="Default: %(default)s.")
    parser.add_argument(
        "--layout", choices=["landscape", "portrait", "both"], default="both", help="Default: %(default)s."
    )
    parser.add_argument(
        "--duration",
        type=float,
        help="Video length in seconds. Default: when the music ends.",
    )
    parser.add_argument(
        "--history-duration",
        type=float,
        default=37,
        help="Seconds spent playing the history, the rest shows the final tree. Default: %(default)s.",
    )
    parser.add_argument("--fps", type=int, default=60, help="Default: %(default)s.")
    parser.add_argument(
        "--thumbnail",
        type=int,
        metavar="FRAME",
        help="Instead of rendering, write thumbnails with the given frame of the rendered "
        "videos (starting at 0, as shown by mpv). Needs --title.",
    )
    parser.add_argument(
        "--title",
        help="Thumbnail only: the big title. \\N breaks a line and *words* are green.",
    )
    parser.add_argument(
        "--title-size", type=int, metavar="SIZE", help="Thumbnail only: font size of the title."
    )
    parser.add_argument(
        "--title-y",
        type=int,
        metavar="Y",
        help="Thumbnail only: vertical center of the title. Default: middle of the video "
        "(landscape) or the tree (portrait).",
    )
    args = parser.parse_args()
    if args.thumbnail is not None and not args.title:
        parser.error("--thumbnail needs --title")
    if args.layout == "both":
        layout_names = ["landscape", "portrait"]
    else:
        layout_names = [args.layout]
    if args.thumbnail is not None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            for layout_name in layout_names:
                make_thumbnail(layout_name, args, Path(temporary_directory))
        return
    if args.duration is None:
        args.duration = music_end(args.audio)
        print(f"Duration: {args.duration:.2f} seconds")

    with tempfile.TemporaryDirectory() as temporary_directory:
        directory = Path(temporary_directory)
        log_path = directory / "gource.log"
        files = create_log(args.moblin, log_path)
        commits = load_commits(args.moblin)
        swift_changes = load_swift_changes(args.moblin)
        seconds_per_day = args.history_duration / ((files[-1][0] - files[0][0]) / 86400)
        with ProcessPoolExecutor() as executor:
            futures = [
                executor.submit(
                    render,
                    layout_name,
                    directory,
                    log_path,
                    files,
                    commits,
                    swift_changes,
                    seconds_per_day,
                    args,
                )
                for layout_name in layout_names
            ]
            for future in futures:
                future.result()


if __name__ == "__main__":
    main()
