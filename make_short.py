#!/usr/bin/env python3
"""Make a YouTube Short from a landscape Moblin screen recording.

The recording is cropped on both sides (by default by the width of the black
unsafe-area bar on the right), scaled to fill the 1080 pixels wide Short and
placed on a Moblin themed background with a title at the top and
word-highlighted captions below the video.

The Short is 1080x1920 (9:16) by default. --aspect 3:4 and --aspect 1:1 make
1080x1440 and 1080x1080 Shorts instead, with less empty space around the wide
recording. Several aspect ratios can be given at once.

Each Short gets its own directory, shorts/<name>/, holding all its videos and
caption files. Captions come from whisper.cpp. The first run writes two files
next to the output video:

  <name>.words.json    Word timestamps from whisper (cache, don't edit).
  <name>.captions.txt  Caption text, one caption per line. Edit it to fix
                       misheard words or to move line breaks, but keep the
                       same number of words in total. Then run again.

Requires ffmpeg (with libass and fontconfig) and whisper-cli on PATH. The
whisper model is downloaded on first use.

Example:

  scripts/make_short.py recordings/zoom-and-scene-controls-layouts.mp4 \\
      --title "Zoom and scene controls" --start 0.4 --side-crop 175 --aspect 3:4
"""
import argparse
import json
from dataclasses import dataclass
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_LOGOS = REPO.parent / "moblin/docs/logos"
DEFAULT_MODEL = Path.home() / ".cache/whisper.cpp/ggml-small.en.bin"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.en.bin"

W = 1080
FONT = "Avenir Next"
GREEN = "0x1db954"
GREEN_ASS = "&H0054B91D&"  # GREEN in ASS BGR order
TAGLINE = "Free IRL streaming app for iPhone"



@dataclass
class Layout:
    """Positions and sizes for one aspect ratio. Header text is centered when
    text_x is None, otherwise left aligned at text_x next to the logo."""
    height: int
    suffix: str  # Appended to the default output name.
    logo_h: int
    logo_x: int | None
    logo_y: int
    text_x: int | None
    brand_size: int
    brand_y: int
    title_size: int
    title_y: int
    vid_y: int
    caption_gap: int
    caption_size: int
    tagline_size: int
    tagline_y: int
    bg_logo_scale: float


LAYOUTS = {
    "9:16": Layout(height=1920, suffix="", logo_h=250, logo_x=None, logo_y=60,
                   text_x=None, brand_size=100, brand_y=330, title_size=56, title_y=455,
                   vid_y=600, caption_gap=70, caption_size=92, tagline_size=40,
                   tagline_y=1590, bg_logo_scale=1.0),
    "3:4": Layout(height=1440, suffix="-3x4", logo_h=170, logo_x=None, logo_y=30,
                  text_x=None, brand_size=78, brand_y=205, title_size=50, title_y=305,
                  vid_y=420, caption_gap=90, caption_size=84, tagline_size=36,
                  tagline_y=1340, bg_logo_scale=0.85),
    "1:1": Layout(height=1080, suffix="-1x1", logo_h=150, logo_x=60, logo_y=25,
                  text_x=235, brand_size=80, brand_y=30, title_size=48, title_y=125,
                  vid_y=200, caption_gap=35, caption_size=72, tagline_size=32,
                  tagline_y=1010, bg_logo_scale=0.7),
}

# (logo, width, x, y, angle in degrees, opacity) on a 1080x1920 Short. Scaled
# to the other aspect ratios.
BACKGROUND_LOGOS = [
    ("king/logo-king.png", 260, -60, 40, -18, 0.13),
    ("goblina/logo-goblina.png", 230, 860, 110, 20, 0.13),
    ("happy/logo-happy.png", 210, -40, 1300, 15, 0.12),
    ("heart/logo-heart.png", 240, 880, 1270, -15, 0.12),
    ("looking/logo-looking.png", 200, 40, 1700, -10, 0.10),
    ("party/logo-party.png", 230, 830, 1660, 12, 0.10),
]


def run(cmd, **kwargs):
    print("+", " ".join(map(str, cmd)), file=sys.stderr)
    return subprocess.run(cmd, check=True, **kwargs)


def probe_size(path):
    """Displayed size, i.e. with rotation metadata applied like ffmpeg does."""
    stream = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:stream_side_data=rotation",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True).stdout)["streams"][0]
    width, height = stream["width"], stream["height"]
    rotation = next((int(sd["rotation"]) for sd in stream.get("side_data_list", [])
                     if "rotation" in sd), 0)
    if rotation % 180:
        width, height = height, width
    return width, height


def detect_right_bar(path, width):
    """Width of the always-black bar on the right edge of the recording."""
    rows = 300
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path),
         "-vf", f"select='not(mod(n\\,30))',scale={width}:{rows}:flags=neighbor,format=gray",
         "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
        check=True, capture_output=True).stdout
    for x in range(width - 1, -1, -1):
        if max(raw[x::width]) > 25:
            return width - 1 - x
    return 0


def ensure_model(path):
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading whisper model to {path}...", file=sys.stderr)
    tmp = path.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, tmp)
    tmp.rename(path)


def transcribe(src, start, end, model, words_path, work):
    """Write word timestamps (relative to the cut start) to words_path."""
    ensure_model(model)
    wav = work / "audio.wav"
    trim = ["-ss", str(start)] + (["-to", str(end)] if end else [])
    run(["ffmpeg", "-v", "error", "-y", *trim, "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)])
    run(["whisper-cli", "-m", str(model), "-f", str(wav), "-ml", "1", "-sow", "-ojf",
         "-of", str(work / "whisper"), "-np"], stdout=subprocess.DEVNULL)
    data = json.load(open(work / "whisper.json"))
    words = []
    for seg in data["transcription"]:
        text = seg["text"].strip()
        if text and not text.startswith("["):
            words.append({"start": seg["offsets"]["from"] / 1000,
                          "end": seg["offsets"]["to"] / 1000,
                          "text": text})
    words_path.write_text(json.dumps(words, indent=2) + "\n")


def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
         str(path)], check=True, capture_output=True, text=True).stdout
    return float(out)


def fit_words(words, duration, last_min=0.5, word_min=0.3):
    """Pull words whisper timed past the end of the clip back inside it.

    Whisper's timestamps tend to run late at the end of a recording, which
    would leave the last words unseen. Each word keeps at least word_min seconds
    before the next one, and the last word is shown for at least last_min.
    """
    words = list(words)
    limit = duration - last_min
    for i in range(len(words) - 1, -1, -1):
        w = words[i]
        if w["start"] <= limit:
            break
        words[i] = {**w, "start": limit, "end": min(w["end"], duration)}
        limit -= word_min
    return words


def auto_phrases(words):
    """Group words into short captions: break after punctuation, pauses or 4 words."""
    lines, cur = [], []
    for i, w in enumerate(words):
        cur.append(w["text"])
        nxt = words[i + 1] if i + 1 < len(words) else None
        if (w["text"][-1] in ".,?!" or len(cur) >= 4 or nxt is None
                or nxt["start"] - w["end"] > 0.6):
            lines.append(" ".join(cur))
            cur = []
    return lines


def load_captions(words, captions_path):
    """Caption groups as lists of (start, end, text), using the edited text file."""
    lines = [line.split() for line in captions_path.read_text().splitlines() if line.strip()]
    count = sum(len(line) for line in lines)
    if count != len(words):
        sys.exit(f"{captions_path} has {count} words but the transcript has {len(words)}. "
                 "Edit words and line breaks, but keep the word count. Delete the file "
                 "to regenerate it.")
    groups, i = [], 0
    for line in lines:
        groups.append([(words[i + j]["start"], words[i + j]["end"], text)
                       for j, text in enumerate(line)])
        i += len(line)
    return groups


def ass_time(t):
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def write_ass(groups, layout, caption_y, path):
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {layout.height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT} Heavy,{layout.caption_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,6,3,8,60,60,{caption_y},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for gi, group in enumerate(groups):
        next_start = groups[gi + 1][0][0] if gi + 1 < len(groups) else None
        group_end = group[-1][1] + 0.4
        if next_start is not None and next_start - group[-1][1] < 0.8:
            group_end = next_start
        if next_start is not None:
            group_end = min(group_end, next_start)
        # One event per word, with the spoken word highlighted.
        for wi, (start, _, _) in enumerate(group):
            if wi == 0:
                start = group[0][0]
            end = group[wi + 1][0] if wi + 1 < len(group) else group_end
            text = " ".join(
                f"{{\\c{GREEN_ASS}}}{t}{{\\c&HFFFFFF&}}" if wj == wi else t
                for wj, (_, _, t) in enumerate(group))
            pop = "{\\fscx108\\fscy108\\t(0,90,\\fscx100\\fscy100)}" if wi == 0 else ""
            events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,{pop}{text}")
    path.write_text(header + "\n".join(events) + "\n")


def build_background(logos, title, layout, work, path):
    H = layout.height
    inputs = ["-f", "lavfi", "-i",
              f"gradients=s={W}x{H}:c0=0x0d2614:c1=0x241036:x0=0:y0=0:x1={W}:y1={H}:d=1:r=1"]
    chains = []
    last = "0:v"
    for i, (logo, size, x, y, angle, alpha) in enumerate(BACKGROUND_LOGOS, start=1):
        inputs += ["-i", str(logos / logo)]
        # Keep logos at the right edge at the right edge when scaling them down.
        scaled = round(size * layout.bg_logo_scale)
        x = x if x < W / 2 else x + size - scaled
        size, y = scaled, round(y * H / 1920)
        rad = f"{angle}*PI/180"
        chains.append(
            f"[{i}:v]scale={size}:-1,format=rgba,"
            f"rotate={rad}:c=none:ow=rotw({rad}):oh=roth({rad}),"
            f"colorchannelmixer=aa={alpha}[l{i}]")
        chains.append(f"[{last}][l{i}]overlay={x}:{y}[b{i}]")
        last = f"b{i}"
    n = len(BACKGROUND_LOGOS) + 1
    inputs += ["-i", str(logos / "default/logo-default.png")]
    logo_x = "(W-w)/2" if layout.logo_x is None else layout.logo_x
    text_x = "(w-text_w)/2" if layout.text_x is None else layout.text_x
    chains.append(f"[{n}:v]scale=-1:{layout.logo_h}[main]")
    chains.append(f"[{last}][main]overlay={logo_x}:{layout.logo_y}[hdr]")
    # Text from files to avoid drawtext escaping issues.
    texts = {}
    for name, value in [("brand", "Moblin"), ("title", title), ("tagline", TAGLINE)]:
        texts[name] = work / f"{name}.txt"
        texts[name].write_text(value)
    chains.append(
        f"[hdr]drawtext=font='{FONT}\\:style=Bold':fontcolor=white:"
        f"fontsize={layout.brand_size}:textfile='{texts['brand']}':"
        f"x={text_x}:y={layout.brand_y}:shadowcolor=black@0.6:shadowx=3:shadowy=3,"
        f"drawtext=font='{FONT}\\:style=Demi Bold':fontcolor={GREEN}:"
        f"fontsize={layout.title_size}:textfile='{texts['title']}':"
        f"x={text_x}:y={layout.title_y},"
        f"drawtext=font='{FONT}':fontcolor=white@0.75:fontsize={layout.tagline_size}:"
        f"textfile='{texts['tagline']}':x=(w-text_w)/2:y={layout.tagline_y}[out]")
    run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(chains),
         "-map", "[out]", "-frames:v", "1", str(path)])


def render(src, start, end, side_crop, src_w, src_h, layout, bg, ass, output):
    crop_w = src_w - 2 * side_crop
    vid_h = round(W * src_h / crop_w / 2) * 2
    fc = (f"[1:v]crop={crop_w}:{src_h}:{side_crop}:0,scale={W}:{vid_h}:flags=lanczos,setsar=1[v];"
          f"[0:v][v]overlay=0:{layout.vid_y}:shortest=1,ass='{ass}',format=yuv420p[out]")
    trim = ["-ss", str(start)] + (["-to", str(end)] if end else [])
    run(["ffmpeg", "-v", "error", "-y",
         "-loop", "1", "-framerate", "60", "-i", str(bg),
         *trim, "-i", str(src),
         "-filter_complex", fc, "-map", "[out]", "-map", "1:a",
         "-r", "60", "-c:v", "libx264", "-preset", "slow", "-crf", "18",
         "-profile:v", "high", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
         str(output)])


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, help="Landscape screen recording.")
    parser.add_argument("--title", required=True, help="Title shown below the Moblin logo.")
    parser.add_argument("--aspect", nargs="+", choices=LAYOUTS, default=["9:16"],
                        help="Aspect ratios to make (default: 9:16).")
    parser.add_argument("-o", "--output", type=Path,
                        help="Output video, only with a single --aspect (default: "
                        "shorts/<input name>/<input name>.mp4, with -3x4 or -1x1 "
                        "appended for 3:4 and 1:1). Captions are shared by all aspect ratios.")
    parser.add_argument("--start", type=float, default=0.0,
                        help="Start time in seconds, to cut an unwanted intro.")
    parser.add_argument("--end", type=float, help="End time in seconds.")
    parser.add_argument("--side-crop", type=int,
                        help="Pixels to crop on each side (default: right black bar width).")
    parser.add_argument("--logos", type=Path, default=DEFAULT_LOGOS,
                        help=f"Moblin logos directory (default: {DEFAULT_LOGOS}).")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL,
                        help=f"whisper.cpp model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--retranscribe", action="store_true",
                        help="Run whisper again, e.g. after changing --start or --end.")
    args = parser.parse_args()
    if args.output and len(args.aspect) > 1:
        parser.error("--output can only be used with a single --aspect")

    name = args.input.stem
    base = args.output or REPO / "shorts" / name / f"{name}.mp4"
    base.parent.mkdir(parents=True, exist_ok=True)
    words_path = base.with_suffix(".words.json")
    captions_path = base.with_suffix(".captions.txt")

    src_w, src_h = probe_size(args.input)
    side_crop = args.side_crop
    if side_crop is None:
        side_crop = detect_right_bar(args.input, src_w)
        print(f"Detected right black bar: {side_crop}px", file=sys.stderr)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if args.retranscribe or not words_path.exists():
            transcribe(args.input, args.start, args.end, args.model, words_path, work)
            if captions_path.exists():
                captions_path.unlink()
        words = json.loads(words_path.read_text())
        duration = (args.end or probe_duration(args.input)) - args.start
        words = fit_words(words, duration)
        if not captions_path.exists():
            captions_path.write_text("\n".join(auto_phrases(words)) + "\n")
            print(f"Wrote {captions_path}, edit it to fix captions.", file=sys.stderr)
        groups = load_captions(words, captions_path)

        vid_h = round(W * src_h / (src_w - 2 * side_crop) / 2) * 2
        for aspect in args.aspect:
            layout = LAYOUTS[aspect]
            output = args.output or base.with_stem(base.stem + layout.suffix)
            ass = work / "captions.ass"
            write_ass(groups, layout, layout.vid_y + vid_h + layout.caption_gap, ass)
            bg = work / "background.png"
            build_background(args.logos, args.title, layout, work, bg)
            render(args.input, args.start, args.end, side_crop, src_w, src_h, layout,
                   bg, ass, output)
            print(f"Wrote {output}", file=sys.stderr)


if __name__ == "__main__":
    main()
