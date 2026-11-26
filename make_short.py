#!/usr/bin/env python3
"""Make a YouTube Short from a Moblin screen recording.

A landscape recording is cropped on both sides (by default by the width of the
black unsafe-area bar on the right), scaled to fill the 1080 pixels wide Short
and placed on a subtle Moblin themed background with a title at the top and
word-highlighted captions below the video. A portrait recording (iPhone held
upright) is instead shown on the screen of an iPhone, almost as tall as the
Short, with the captions drawn on top of it (no logo, title or tagline), or
with --fill covering the whole Short. Only 9:16 is supported for portrait.

Parts of the recording can be blurred with --blur, e.g. to hide secrets like
webhook URLs.

The Short is 1080x1920 (9:16) by default. --aspect 3:4 and --aspect 1:1 make
1080x1440 and 1080x1080 Shorts instead, with less empty space around the wide
recording. Several aspect ratios can be given at once.

--thumbnail FRAME writes shorts/<name>/<name>-thumbnail-9x16.jpg instead of
the Short, from the given frame of the Short (e.g. found by stepping through it
in mpv): the 9:16 layout without captions and with the title in big letters
below the video (on top of the phone for portrait recordings). Thumbnails are
always 9:16, whatever --aspect is, as YouTube shows them like that. Words in
the title wrapped in *asterisks* are green. --arrow points at something in it.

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
import math
from dataclasses import dataclass, replace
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
FPS = 60  # Of the Short.
FONT = "Avenir Next"
GREEN = "0x1db954"
GREEN_ASS = "&H0054B91D&"  # GREEN in ASS BGR order
ARROW_ASS = "&H0000D4FF&"  # Yellow thumbnail arrows, in ASS BGR order.
TAGLINE = "Free IRL streaming app for iPhone"

# Portrait iPhone 15 Pro Max frame with a transparent screen (from Moblin's
# docs/iphone15-pro-max-screenshot.svg, rotated, Dynamic Island removed so that
# the one in the recording shows).
PHONE_FRAME = REPO / "assets/iphone-frame.png"
PHONE_FRAME_SIZE = (1404, 2896)
PHONE_SCREEN = (57, 50, 1290, 2796)  # x, y, width, height in the frame.
PHONE_SCREEN_RADIUS = 175  # Screen corner radius in the frame, slightly too big.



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
    phone_h: int | None = None  # Show the video on an iPhone this tall. None fills the width.
    caption_y: int | None = None  # Top of the captions. None puts them below the video.
    caption_bottom: int | None = None  # Bottom of the captions, used instead of caption_y.
    header: bool = True  # False leaves out the logo, title and tagline.
    fill: bool = False  # The video covers the whole Short.
    thumbnail_title_size: int = 0  # Font size of the big title on 9:16 thumbnails.
    thumbnail_gap: int = 0  # Space above and below the video on 9:16 thumbnails.


LAYOUTS = {
    "9:16": Layout(height=1920, suffix="-9x16", logo_h=230, logo_x=None, logo_y=80,
                   text_x=None, brand_size=100, brand_y=355, title_size=56, title_y=480,
                   vid_y=630, caption_gap=70, caption_size=92, tagline_size=40,
                   tagline_y=1590, bg_logo_scale=1.0, thumbnail_title_size=130,
                   thumbnail_gap=120),
    "3:4": Layout(height=1440, suffix="-3x4", logo_h=155, logo_x=None, logo_y=45,
                  text_x=None, brand_size=78, brand_y=235, title_size=50, title_y=330,
                  vid_y=445, caption_gap=90, caption_size=84, tagline_size=36,
                  tagline_y=1340, bg_logo_scale=0.85),
    "1:1": Layout(height=1080, suffix="-1x1", logo_h=150, logo_x=60, logo_y=25,
                  text_x=235, brand_size=80, brand_y=30, title_size=48, title_y=125,
                  vid_y=200, caption_gap=35, caption_size=72, tagline_size=32,
                  tagline_y=1010, bg_logo_scale=0.7),
}

# Layouts for portrait recordings, which are too tall to fill the width.
PORTRAIT_LAYOUTS = {
    # The recording on an iPhone with only captions on top of it. vid_y is the
    # top of the phone. The phone is kept clear of YouTube's buttons on the
    # right, and the room for YouTube's title and channel overlay is left at the
    # bottom. The captions end a bit above Moblin's quick buttons.
    "9:16": Layout(height=1920, suffix="-9x16", logo_h=0, logo_x=None, logo_y=0,
                   text_x=None, brand_size=0, brand_y=0, title_size=0, title_y=0,
                   vid_y=90, caption_gap=0, caption_size=88, tagline_size=0,
                   tagline_y=0, bg_logo_scale=1.0, phone_h=1640, caption_bottom=1395,
                   header=False, thumbnail_title_size=120),
}

# Portrait layouts for --fill: the recording covers the whole Short, with only
# captions on top of it, ending clear of YouTube's title and channel overlay.
PORTRAIT_FILL_LAYOUTS = {
    "9:16": replace(PORTRAIT_LAYOUTS["9:16"], vid_y=0, phone_h=None, fill=True,
                    thumbnail_title_size=200),
}
THUMBNAIL_FILL_TITLE_BOTTOM = 1640  # The big title ends lower than the captions.
THUMBNAIL_FILL_LOGO = (40, 35, 110)  # Left, top and height of the Moblin logo.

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
# Multiplied with the logo opacities above.
BACKGROUND_LOGO_OPACITY = 0.5
# Logo color saturation, 1 is unchanged.
BACKGROUND_LOGO_SATURATION = 0.6
# Diagonal gradient from the top left to the bottom right corner (RGB).
BACKGROUND_COLORS = ((0x0f, 0x18, 0x12), (0x17, 0x11, 0x20))

# Levels the audio, so quiet parts are as loud as the rest, and normalizes it
# to YouTube's -14 LUFS. loudnorm outputs 192 kHz, hence -ar.
AUDIO_ARGS = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=5", "-ar", "48000",
              "-c:a", "aac", "-b:a", "192k"]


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


@dataclass
class Blur:
    """A region to blur, in recording pixels and seconds."""
    x: int
    y: int
    w: int
    h: int
    start: float
    end: float


def parse_blur(value):
    try:
        x, y, w, h, start, end = value.split(":")
        return Blur(int(x), int(y), int(w), int(h), float(start), float(end))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected X:Y:W:H:START:END, got {value!r}")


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
    # Whisper's own word timestamps can be seconds off. Token-level DTW
    # timestamps (which need flash attention off) follow the speech closely.
    dtw_preset = model.name.removeprefix("ggml-").removesuffix(".bin")
    run(["whisper-cli", "-m", str(model), "-f", str(wav), "-dtw", dtw_preset, "-nfa",
         "-ojf", "-of", str(work / "whisper"), "-np"], stdout=subprocess.DEVNULL)
    data = json.load(open(work / "whisper.json"))
    words = []
    for seg in data["transcription"]:
        for token in seg["tokens"]:
            text = token["text"]
            if text.startswith("[_") or token["t_dtw"] < 0:
                continue
            t = token["t_dtw"] / 100
            if text.startswith(" ") or not words:
                words.append({"start": t, "end": t, "text": text.strip()})
            else:
                words[-1]["text"] += text
    words = [w for w in words if w["text"] and not w["text"].startswith("[")]
    words = align_to_speech(words, detect_silences(wav), probe_duration(wav))
    words_path.write_text(json.dumps(words, indent=2) + "\n")


def detect_silences(wav):
    """(start, end) of the pauses in the speech."""
    out = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(wav), "-af", "silencedetect=n=-35dB:d=0.25",
         "-f", "null", "-"], check=True, capture_output=True, text=True).stderr
    starts, ends = [], []
    for line in out.splitlines():
        if "silence_start:" in line:
            starts.append(float(line.split("silence_start:")[1].split()[0]))
        elif "silence_end:" in line:
            ends.append(float(line.split("silence_end:")[1].split()[0]))
    return list(zip(starts, ends + [math.inf] * (len(starts) - len(ends))))


def align_to_speech(words, silences, duration, margin=0.15):
    """Move words that DTW placed in a pause next to the speech they belong to.

    DTW timestamps sometimes lag, putting a word that ends a sentence into the
    pause after it, so such words are pulled back to just before the pause.
    Only words timed just before the speech resumes are moved forward to it.
    Each word ends when the next word starts, or when a pause starts.
    """
    words = [dict(w) for w in words]
    for i, w in enumerate(words):
        for a, b in silences:
            if a + margin < w["start"] < b - margin:
                if b - w["start"] < 0.3:
                    w["start"] = b
                else:
                    prev = words[i - 1]["start"] + 0.1 if i > 0 else 0
                    w["start"] = max(prev, a - 0.25)
                break
    for i, w in enumerate(words):
        nxt = words[i + 1]["start"] if i + 1 < len(words) else duration
        pause = next((a for a, _ in silences if w["start"] < a < nxt), nxt)
        w["end"] = round(max(min(nxt, pause), w["start"]), 2)
        w["start"] = round(w["start"], 2)
    return words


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


def caption_groups(src, start, end, model, words_path, captions_path, retranscribe, work):
    """Caption groups of src cut from start to end, transcribing it first if
    there are no word timestamps yet, and writing captions_path if missing."""
    if retranscribe or not words_path.exists():
        transcribe(src, start, end, model, words_path, work)
        if captions_path.exists():
            captions_path.unlink()
    words = json.loads(words_path.read_text())
    duration = (end or probe_duration(src)) - start
    words = fit_words(words, duration)
    if not captions_path.exists():
        captions_path.write_text("\n".join(auto_phrases(words)) + "\n")
        print(f"Wrote {captions_path}, edit it to fix captions.", file=sys.stderr)
    return load_captions(words, captions_path)


def ass_time(t):
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def group_end(groups, gi):
    """When caption group gi stops being shown."""
    group = groups[gi]
    next_start = groups[gi + 1][0][0] if gi + 1 < len(groups) else None
    # Whisper sometimes stretches the last word over a following silence.
    end = min(group[-1][1], group[-1][0] + 1.5) + 0.4
    if next_start is not None and next_start - group[-1][1] < 0.8:
        end = next_start
    if next_start is not None:
        end = min(end, next_start)
    return end


def write_ass(groups, layout, caption_y, path):
    # Top aligned at caption_y, or bottom aligned at layout.caption_bottom so that
    # wrapped captions grow upwards.
    if layout.caption_bottom is None:
        alignment, margin = 8, caption_y
    else:
        alignment, margin = 2, layout.height - layout.caption_bottom
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {layout.height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT} Heavy,{layout.caption_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,6,3,{alignment},60,60,{margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for gi, group in enumerate(groups):
        # One event per word, with the spoken word highlighted.
        for wi, (start, _, _) in enumerate(group):
            if wi == 0:
                start = group[0][0]
            end = group[wi + 1][0] if wi + 1 < len(group) else group_end(groups, gi)
            text = " ".join(
                f"{{\\c{GREEN_ASS}}}{t}{{\\c&HFFFFFF&}}" if wj == wi else t
                for wj, (_, _, t) in enumerate(group))
            pop = "{\\fscx108\\fscy108\\t(0,90,\\fscx100\\fscy100)}" if wi == 0 else ""
            events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,{pop}{text}")
    path.write_text(header + "\n".join(events) + "\n")


def build_background(logos, layout, path):
    """Dark gradient with faint Moblin logos, behind the video."""
    H = layout.height
    # ffmpeg's gradients source is randomized, so draw the gradient with geq.
    t = "clip((X*W+Y*H)/(W*W+H*H),0,1)"
    (r0, g0, b0), (r1, g1, b1) = BACKGROUND_COLORS
    inputs = ["-f", "lavfi", "-i",
              f"color=c=black:s={W}x{H}:d=1:r=1,format=rgba,"
              f"geq=r='{r0}+{r1 - r0}*{t}':g='{g0}+{g1 - g0}*{t}':b='{b0}+{b1 - b0}*{t}':a=255"]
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
            f"[{i}:v]scale={size}:-1,format=rgba,hue=s={BACKGROUND_LOGO_SATURATION},"
            f"rotate={rad}:c=none:ow=rotw({rad}):oh=roth({rad}),"
            f"colorchannelmixer=aa={alpha * BACKGROUND_LOGO_OPACITY:.3f}[l{i}]")
        chains.append(f"[{last}][l{i}]overlay={x}:{y}[b{i}]")
        last = f"b{i}"
    if layout.phone_h:
        # Soft shadow below the phone.
        (x, y, w, h), _ = phone_rect(layout)
        m = 100
        inputs += ["-i", str(PHONE_FRAME)]
        chains.append(f"[{len(BACKGROUND_LOGOS) + 1}:v]scale={w}:{h},format=rgba,"
                      f"colorchannelmixer=rr=0:gg=0:bb=0:aa=0.7,"
                      f"pad={w + 2 * m}:{h + 2 * m}:{m}:{m}:color=black@0,gblur=sigma=28[sh]")
        chains.append(f"[{last}][sh]overlay={x - m}:{y - m + 18}[bs]")
        last = "bs"
    run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(chains),
         "-map", f"[{last}]", "-frames:v", "1", str(path)])


def build_foreground(logos, title, layout, work, path):
    """Transparent image with the phone frame, header and tagline, drawn on top of
    the video. The brand, title and tagline are left out when their size is 0."""
    H = layout.height
    if layout.phone_h:
        # The frame padded to the Short is the canvas, as overlaying onto a
        # transparent canvas loses alpha.
        (x, y, w, h), _ = phone_rect(layout)
        inputs = ["-i", str(PHONE_FRAME)]
        chains = [f"[0:v]scale={w}:{h}:flags=lanczos,format=rgba,"
                  f"pad={W}:{H}:{x}:{y}:color=black@0[canvas]"]
    else:
        inputs = ["-f", "lavfi", "-i", f"color=black@0:s={W}x{H},format=rgba"]
        chains = ["[0:v]null[canvas]"]
    if not layout.header:
        run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(chains),
             "-map", "[canvas]", "-frames:v", "1", str(path)])
        return
    inputs += ["-i", str(logos / "default/logo-default.png")]
    last = "canvas"
    logo_x = "(W-w)/2" if layout.logo_x is None else layout.logo_x
    text_x = "(w-text_w)/2" if layout.text_x is None else layout.text_x
    chains.append(f"[{inputs.count('-i') - 1}:v]scale=-1:{layout.logo_h}[main]")
    chains.append(f"[{last}][main]overlay={logo_x}:{layout.logo_y}:format=rgb[hdr]")
    # Text from files to avoid drawtext escaping issues.
    texts = {}
    for name, value in [("brand", "Moblin"), ("title", title), ("tagline", TAGLINE)]:
        texts[name] = work / f"{name}.txt"
        texts[name].write_text(value)
    draws = []
    if layout.brand_size:
        draws.append(f"drawtext=font='{FONT}\\:style=Bold':fontcolor=white:"
                     f"fontsize={layout.brand_size}:textfile='{texts['brand']}':"
                     f"x={text_x}:y={layout.brand_y}:shadowcolor=black@0.6:shadowx=3:shadowy=3")
    if layout.title_size:
        draws.append(f"drawtext=font='{FONT}\\:style=Demi Bold':fontcolor={GREEN}:"
                     f"fontsize={layout.title_size}:textfile='{texts['title']}':"
                     f"x={text_x}:y={layout.title_y}:shadowcolor=black@0.6:shadowx=2:shadowy=2")
    if layout.tagline_size:
        draws.append(f"drawtext=font='{FONT}':fontcolor=white@0.75:"
                     f"fontsize={layout.tagline_size}:textfile='{texts['tagline']}':"
                     f"x=(w-text_w)/2:y={layout.tagline_y}:"
                     f"shadowcolor=black@0.6:shadowx=2:shadowy=2")
    chains.append(f"[hdr]{','.join(draws) or 'null'}[out]")
    run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(chains),
         "-map", "[out]", "-frames:v", "1", str(path)])


def phone_rect(layout):
    """Position and size of the iPhone frame, and of its screen, in the Short."""
    scale = layout.phone_h / PHONE_FRAME_SIZE[1]
    w = round(PHONE_FRAME_SIZE[0] * scale / 2) * 2
    x, y = (W - w) // 2, layout.vid_y
    sx, sy, sw, sh = PHONE_SCREEN
    return (x, y, w, layout.phone_h), (x + sx * scale, y + sy * scale, sw * scale, sh * scale)


def build_corner_mask(width, height, radius, path):
    """White rounded rectangle on black, used as the video's alpha channel."""
    r = radius
    dx = f"max(abs(X-{width / 2 - 0.5})-{width / 2 - r},0)"
    dy = f"max(abs(Y-{height / 2 - 0.5})-{height / 2 - r},0)"
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s={width}x{height}",
         "-vf", f"format=gray,geq=lum='255*clip({r}-hypot({dx},{dy})+0.5,0,1)'",
         "-frames:v", "1", str(path)])


def video_rect(crop_w, crop_h, layout):
    """Position and size (x, y, width, height) of the video in the Short."""
    if layout.fill:
        # Cover the Short, any overflow is cut off.
        scale = max(W / crop_w, layout.height / crop_h)
        w = math.ceil(crop_w * scale / 2) * 2
        h = math.ceil(crop_h * scale / 2) * 2
        return (W - w) // 2, (layout.height - h) // 2, w, h
    if layout.phone_h is None:
        return 0, layout.vid_y, W, round(W * crop_h / crop_w / 2) * 2
    # Cover the phone screen, any overflow is hidden by the frame.
    _, (sx, sy, sw, sh) = phone_rect(layout)
    scale = max(sw / crop_w, sh / crop_h)
    w = math.ceil(crop_w * scale / 2) * 2
    h = math.ceil(crop_h * scale / 2) * 2
    return round(sx + (sw - w) / 2), round(sy + (sh - h) / 2), w, h


def blur_chain(blurs, start, inp, prefix):
    """Filters blurring the given regions of stream inp. Returns (filters, output)."""
    chains, last = [], inp
    for i, b in enumerate(blurs):
        radius = max(1, min(b.w, b.h) // 8)
        chains.append(f"[{last}]split[{prefix}a{i}][{prefix}b{i}]")
        chains.append(f"[{prefix}b{i}]crop={b.w}:{b.h}:{b.x}:{b.y},"
                      f"boxblur=luma_radius={radius}:luma_power=4:"
                      f"chroma_radius={max(1, radius // 2)}:chroma_power=4[{prefix}c{i}]")
        chains.append(f"[{prefix}a{i}][{prefix}c{i}]overlay={b.x}:{b.y}:"
                      f"enable='between(t,{b.start - start},{b.end - start})'[{prefix}d{i}]")
        last = f"{prefix}d{i}"
    return chains, last


def compose(start, crop, blurs, layout, mask):
    """Filters putting the recording (input 1, starting at start seconds) on the
    background (input 0), with the foreground (input 2) on top and the corner
    mask (input 3) applied, if any. The output is [fv]."""
    crop_x, crop_y, crop_w, crop_h = crop
    vid_x, vid_y, vid_w, vid_h = video_rect(crop_w, crop_h, layout)
    chains, last = blur_chain(blurs, start, "1:v", "bl")
    chains.append(f"[{last}]crop={crop_w}:{crop_h}:{crop_x}:{crop_y},"
                  f"scale={vid_w}:{vid_h}:flags=lanczos,setsar=1[v]")
    if mask:
        # Round the corners to the phone screen's.
        chains.append("[v]format=yuva420p[va];[3:v]format=gray[m];[va][m]alphamerge[vm]")
        video = "vm"
    else:
        video = "v"
    if layout.fill:
        # No background, so that the Short never starts with it.
        chains.append(f"[{video}]crop={W}:{layout.height}:{-vid_x}:{-vid_y}[bv]")
    else:
        chains.append(f"[0:v][{video}]overlay={vid_x}:{vid_y}:shortest=1[bv]")
    chains.append("[bv][2:v]overlay=0:0:shortest=1[fv]")
    return chains


def render(src, start, end, crop, blurs, layout, bg, fg, mask, ass, output):
    chains = compose(start, crop, blurs, layout, mask)
    chains.append(f"[fv]ass='{ass}',format=yuv420p[out]")
    trim = ["-ss", str(start)] + (["-to", str(end)] if end else [])
    run(["ffmpeg", "-v", "error", "-y",
         "-loop", "1", "-framerate", "60", "-i", str(bg),
         *trim, "-i", str(src),
         "-loop", "1", "-framerate", "60", "-i", str(fg),
         *(["-loop", "1", "-i", str(mask)] if mask else []),
         "-filter_complex", ";".join(chains), "-map", "[out]", "-map", "1:a",
         "-r", str(FPS), "-c:v", "libx264", "-preset", "slow", "-crf", "18",
         "-profile:v", "high", "-pix_fmt", "yuv420p",
         *AUDIO_ARGS, "-movflags", "+faststart", "-shortest",
         str(output)])


@dataclass
class Arrow:
    """A thumbnail arrow from the tail to the tip, in recording pixels."""
    x1: int
    y1: int
    x2: int
    y2: int
    size: float = 1.0  # Scales the arrow's thickness and head.


def parse_arrow(value):
    try:
        *points, size = value.split(":") if value.count(":") == 4 else value.split(":") + ["1"]
        return Arrow(*map(int, points), float(size))
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"expected X1:Y1:X2:Y2[:SIZE], got {value!r}")


def arrow_path(x1, y1, x2, y2, size=1.0, shaft=28, head_w=88, head_l=76):
    """ASS drawing commands of an arrow from the tail to the tip, in output pixels."""
    shaft, head_w, head_l = (v * size for v in (shaft, head_w, head_l))
    length = math.hypot(x2 - x1, y2 - y1)
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    # Pointing right from (0, 0), then rotated and moved to the tail.
    points = [(0, -shaft / 2), (length - head_l, -shaft / 2), (length - head_l, -head_w / 2),
              (length, 0), (length - head_l, head_w / 2), (length - head_l, shaft / 2),
              (0, shaft / 2)]
    points = [(round(x1 + px * ux - py * uy), round(y1 + px * uy + py * ux))
              for px, py in points]
    return "m " + " l ".join(f"{px} {py}" for px, py in points)


def arrow_drawing(arrow, crop, layout):
    """ASS drawing commands of the arrow in Short pixels."""
    crop_x, crop_y, crop_w, _ = crop
    vid_x, vid_y, vid_w, _ = video_rect(crop[2], crop[3], layout)
    scale = vid_w / crop_w
    return arrow_path(vid_x + (arrow.x1 - crop_x) * scale, vid_y + (arrow.y1 - crop_y) * scale,
                      vid_x + (arrow.x2 - crop_x) * scale, vid_y + (arrow.y2 - crop_y) * scale,
                      arrow.size)


def title_text(title):
    """The title as ASS text, with *words* green."""
    parts = title.split("*")
    if len(parts) % 2 == 0:
        sys.exit(f"Unbalanced * in title {title!r}")
    return "".join(f"{{\\c{GREEN_ASS}}}{p}{{\\c&HFFFFFF&}}" if i % 2 else p
                   for i, p in enumerate(parts))


def write_title_ass(title, arrows, layout, crop, path, title_y=0):
    """The thumbnail title in caption style, with its top at title_y, or ending
    where the captions end on a phone. \\N breaks a line and *words* are green.
    The arrows are drawn below the title."""
    if layout.caption_bottom is None:
        alignment, margin = 8, 0
        pos = f"{{\\pos({W // 2},{title_y})}}"
    else:
        alignment, margin = 2, layout.height - layout.caption_bottom
        pos = ""
    text = title_text(title)
    path.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {layout.height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{FONT} Heavy,{layout.thumbnail_title_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,9,5,{alignment},50,50,{margin},1
Style: Arrow,{FONT},20,{ARROW_ASS},{ARROW_ASS},&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,7,5,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "".join(
        f"Dialogue: 0,0:00:00.00,0:00:10.00,Arrow,,0,0,0,,{{\\pos(0,0)\\p1}}"
        f"{arrow_drawing(arrow, crop, layout)}{{\\p0}}\n" for arrow in arrows) + f"""\
Dialogue: 1,0:00:00.00,0:00:10.00,Title,,0,0,0,,{pos}{text}
""")


def render_thumbnail(src, time, crop, blurs, layout, bg, fg, mask, ass, output):
    """The frame at time seconds in the Short's layout, with the title."""
    # A still image, as the video's first frame may come after the background's.
    frame = ass.with_name("frame.png")
    run(["ffmpeg", "-v", "error", "-y", "-ss", str(time), "-i", str(src),
         "-frames:v", "1", str(frame)])
    chains = compose(time, crop, blurs, layout, mask)
    chains.append(f"[fv]ass='{ass}'[out]")
    run(["ffmpeg", "-v", "error", "-y",
         "-loop", "1", "-i", str(bg),
         "-i", str(frame),
         "-loop", "1", "-i", str(fg),
         *(["-loop", "1", "-i", str(mask)] if mask else []),
         "-filter_complex", ";".join(chains), "-map", "[out]",
         "-frames:v", "1", "-q:v", "2", str(output)])


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, help="Landscape or portrait screen recording.")
    parser.add_argument("--title", help="Title shown below the Moblin logo. Not shown, "
                        "and not needed, for portrait recordings.")
    parser.add_argument("--fill", action="store_true",
                        help="Let a portrait recording fill the whole Short, with "
                        "only captions on top, instead of showing it on an iPhone.")
    parser.add_argument("--aspect", nargs="+", choices=LAYOUTS, default=["9:16"],
                        help="Aspect ratios to make (default: 9:16).")
    parser.add_argument("-o", "--output", type=Path,
                        help="Output video, only with a single --aspect (default: "
                        "shorts/<input name>/<input name>-<aspect>.mp4, e.g. -9x16). "
                        "Captions are shared by all aspect ratios.")
    parser.add_argument("--start", type=float, default=0.0,
                        help="Start time in seconds, to cut an unwanted intro.")
    parser.add_argument("--end", type=float, help="End time in seconds.")
    parser.add_argument("--side-crop", type=int,
                        help="Pixels to crop on each side (default: right black bar width "
                        "for landscape recordings, 0 for portrait).")
    parser.add_argument("--top-crop", type=int, default=0,
                        help="Pixels to crop at the top, e.g. the iPhone status bar.")
    parser.add_argument("--bottom-crop", type=int, default=0,
                        help="Pixels to crop at the bottom.")
    parser.add_argument("--blur", type=parse_blur, action="append", default=[],
                        metavar="X:Y:W:H:START:END",
                        help="Blur a region (recording pixels, before cropping) from START "
                        "to END seconds (recording time). Can be given several times.")
    parser.add_argument("--logos", type=Path, default=DEFAULT_LOGOS,
                        help=f"Moblin logos directory (default: {DEFAULT_LOGOS}).")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL,
                        help=f"whisper.cpp model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--retranscribe", action="store_true",
                        help="Run whisper again, e.g. after changing --start or --end.")
    parser.add_argument("--thumbnail", type=int, metavar="FRAME",
                        help="Instead of the Short, write a thumbnail with the given frame "
                        f"number of the Short ({FPS} fps, counted from 0 like mpv does).")
    parser.add_argument("--arrow", type=parse_arrow, action="append", default=[],
                        metavar="X1:Y1:X2:Y2[:SIZE]",
                        help="Thumbnail only: draw an arrow from X1:Y1 to X2:Y2 (recording "
                        "pixels, before cropping), e.g. at the buttons the Short is about. "
                        "SIZE scales its thickness (default: 1). Can be given several times.")
    parser.add_argument("--title-size", type=int, metavar="SIZE",
                        help="Thumbnail only: font size of the big title of a portrait "
                        "recording (default: 200 with --fill, otherwise 120).")
    parser.add_argument("--title-bottom", type=int, metavar="Y",
                        help="Thumbnail only: where the big title of a --fill recording "
                        f"ends, in Short pixels (default: {THUMBNAIL_FILL_TITLE_BOTTOM}).")
    parser.add_argument("--top-image", type=Path, metavar="IMAGE",
                        help="Thumbnail only, with --fill: a photo covering the top half. "
                        "The frame is only in the bottom half.")
    parser.add_argument("--top-image-y", type=int, metavar="Y",
                        help="Row of the photo, scaled to the thumbnail's width, at the "
                        "top of the thumbnail (default: vertically centered).")
    parser.add_argument("--frame-y", type=int, metavar="Y",
                        help="With --top-image: row of the recording at the top of the "
                        "bottom half (default: vertically centered).")
    args = parser.parse_args()
    if args.top_image and not (args.fill and args.thumbnail is not None):
        parser.error("--top-image is only for --fill thumbnails")
    if args.top_image and args.blur:
        parser.error("--blur is not supported with --top-image")
    if args.output and len(args.aspect) > 1:
        parser.error("--output can only be used with a single --aspect")

    name = args.input.stem
    base = args.output or REPO / "shorts" / name / f"{name}.mp4"
    base.parent.mkdir(parents=True, exist_ok=True)
    words_path = base.with_suffix(".words.json")
    captions_path = base.with_suffix(".captions.txt")

    src_w, src_h = probe_size(args.input)
    portrait = src_h > src_w
    if args.fill and not portrait:
        parser.error("--fill is only for portrait recordings")
    if portrait:
        layouts = PORTRAIT_FILL_LAYOUTS if args.fill else PORTRAIT_LAYOUTS
    else:
        layouts = LAYOUTS
    for aspect in args.aspect:
        if aspect not in layouts:
            parser.error(f"--aspect {aspect} is not supported for portrait recordings")
        if layouts[aspect].title_size and not args.title:
            parser.error("--title is required")
    if args.thumbnail is not None and not args.title:
        parser.error("--title is required")
    side_crop = args.side_crop
    if side_crop is None:
        side_crop = 0 if portrait else detect_right_bar(args.input, src_w)
        print(f"Side crop: {side_crop}px", file=sys.stderr)
    crop = (side_crop, args.top_crop, src_w - 2 * side_crop,
            src_h - args.top_crop - args.bottom_crop)

    if args.thumbnail is not None:
        with tempfile.TemporaryDirectory() as tmp:
            make_thumbnails(args, layouts, crop, base, Path(tmp))
        return

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        groups = caption_groups(args.input, args.start, args.end, args.model, words_path,
                                captions_path, args.retranscribe, work)

        for aspect in args.aspect:
            layout = layouts[aspect]
            output = args.output or base.with_stem(base.stem + layout.suffix)
            _, vid_y, vid_w, vid_h = video_rect(crop[2], crop[3], layout)
            ass = work / "captions.ass"
            caption_y = layout.caption_y
            if caption_y is None:
                caption_y = vid_y + vid_h + layout.caption_gap
            write_ass(groups, layout, caption_y, ass)
            bg = work / "background.png"
            build_background(args.logos, layout, bg)
            fg = work / "foreground.png"
            build_foreground(args.logos, args.title or "", layout, work, fg)
            mask = None
            if layout.phone_h:
                mask = work / "mask.png"
                radius = PHONE_SCREEN_RADIUS * layout.phone_h / PHONE_FRAME_SIZE[1]
                build_corner_mask(vid_w, vid_h, radius, mask)
            render(args.input, args.start, args.end, crop, args.blur, layout,
                   bg, fg, mask, ass, output)
            print(f"Wrote {output}", file=sys.stderr)


def content_rows(inputs, vf, is_content):
    """First and last row of an image rendered by ffmpeg (as gray, W pixels
    wide) with a pixel for which is_content(value) is true."""
    raw = subprocess.run(["ffmpeg", "-v", "error", *inputs, "-vf", f"{vf},format=gray",
                          "-frames:v", "1", "-f", "rawvideo", "-"],
                         check=True, capture_output=True).stdout
    rows = [y for y in range(len(raw) // W)
            if any(map(is_content, raw[y * W:(y + 1) * W]))]
    return rows[0], rows[-1]


THUMBNAIL_TOP = 90  # Space above the logo on thumbnails, before spreading spare space.
THUMBNAIL_MAX_TITLE_SCALE = 1.5
THUMBNAIL_MAX_HEADER_SCALE = 1.3


def fit_thumbnail(args, layout, crop, fg, work):
    """Lay out a landscape thumbnail from top to bottom: header, video, title
    and tagline, THUMBNAIL_TOP and thumbnail_gap apart. Spare height first makes
    the title bigger (without more lines), then the header, and what is left is
    spread evenly over the top and the gaps (as is missing height). Writes the
    foreground to fg and returns the layout and the title's y position."""
    _, _, _, vid_h = video_rect(crop[2], crop[3], layout)
    ink = lambda v: v > 32

    def measure_title(size):
        ass = work / "measure.ass"
        write_title_ass(args.title, [], replace(layout, thumbnail_title_size=size), crop, ass)
        return content_rows(["-f", "lavfi", "-i", f"color=gray:s={W}x{layout.height}"],
                            f"ass='{ass}'", lambda v: abs(v - 128) > 32)

    def header_layout(scale, dy=0):
        return replace(layout, title_size=0, logo_y=layout.logo_y + dy,
                       logo_h=round(layout.logo_h * scale),
                       brand_size=round(layout.brand_size * scale),
                       brand_y=layout.logo_y + dy + round((layout.brand_y - layout.logo_y) * scale))

    def measure_header(scale):
        build_foreground(args.logos, "", header_layout(scale), work, fg)
        return content_rows(["-i", str(fg)], f"alphaextract,crop=iw:{layout.tagline_y}:0:0", ink)

    header_top, header_bottom = measure_header(1)
    tagline_top = layout.tagline_y + content_rows(
        ["-i", str(fg)], f"alphaextract,crop=iw:ih-{layout.tagline_y}:0:{layout.tagline_y}", ink)[0]
    gap = layout.thumbnail_gap

    def spare(header_h, title_h):
        return (tagline_top - THUMBNAIL_TOP - header_h - vid_h - title_h - 3 * gap)

    # The biggest title that still fits, without wrapping onto more lines.
    base = layout.thumbnail_title_size
    top, bottom = measure_title(base)
    title_size, title_top, title_h = base, top, bottom - top
    for size in range(round(base * THUMBNAIL_MAX_TITLE_SCALE), base, -10):
        top, bottom = measure_title(size)
        if ((bottom - top) / size <= 1.2 * title_h / base
                and spare(header_bottom - header_top, bottom - top) >= 0):
            title_size, title_top, title_h = size, top, bottom - top
            break
    # Then the biggest header that fits.
    header_h = header_bottom - header_top
    scale = min(THUMBNAIL_MAX_HEADER_SCALE, 1 + max(spare(header_h, title_h), 0) / header_h)
    if scale > 1:
        header_top, header_bottom = measure_header(scale)
        header_h = header_bottom - header_top
    # Spread the rest over the top and the three gaps.
    extra = spare(header_h, title_h) / 4
    top_y = THUMBNAIL_TOP + extra
    gap += extra
    build_foreground(args.logos, "", header_layout(scale, round(top_y - header_top)), work, fg)
    vid_y = round(top_y + header_h + gap)
    title_y = round(vid_y + vid_h + gap) - title_top
    return replace(layout, vid_y=vid_y, thumbnail_title_size=title_size), title_y


def build_top_image_frame(args, time, crop, layout, path):
    """A still as big as the thumbnail: the photo covering the top half and the
    recording at time seconds the bottom half. Returns the crop mapping
    recording pixels to it, for the arrows."""
    crop_x, _, crop_w, _ = crop
    src_h = probe_size(args.input)[1]
    half = layout.height // 2
    scale = W / crop_w
    photo = path.with_name("photo.png")
    if sys.platform == "darwin":
        # ffmpeg can't read the iPhone's HEIC photos.
        run(["sips", "-s", "format", "png", str(args.top_image), "--out", str(photo)],
            stdout=subprocess.DEVNULL)
    else:
        photo = args.top_image
    photo_y = "(ih-oh)/2" if args.top_image_y is None else args.top_image_y
    frame_y = (src_h - half / scale) / 2 if args.frame_y is None else args.frame_y
    run(["ffmpeg", "-v", "error", "-y", "-i", str(photo), "-ss", str(time), "-i", str(args.input),
         "-filter_complex",
         f"[0:v]scale={W}:-2:flags=lanczos,crop={W}:{half}:0:{photo_y},setsar=1[top];"
         f"[1:v]crop={crop_w}:{half / scale}:{crop_x}:{frame_y},"
         f"scale={W}:{half}:flags=lanczos,setsar=1[bottom];"
         "[top][bottom]vstack[out]",
         "-map", "[out]", "-frames:v", "1", str(path)])
    return (crop_x, frame_y - half / scale, crop_w, layout.height / scale)


def make_thumbnails(args, layouts, crop, base, work):
    """A 9:16 thumbnail, whatever aspect ratios the Short is made in."""
    time = args.start + args.thumbnail / FPS  # In the recording.
    layout = layouts["9:16"]
    output = base.with_stem(base.stem + "-thumbnail" + layout.suffix).with_suffix(".jpg")
    bg = work / "background.png"
    build_background(args.logos, layout, bg)
    fg = work / "foreground.png"
    if layout.fill:
        # Only the Moblin logo, in the top left corner on top of the recording.
        logo_x, logo_y, logo_h = THUMBNAIL_FILL_LOGO
        build_foreground(args.logos, "", replace(
            layout, header=True, logo_x=logo_x, logo_y=logo_y, logo_h=logo_h), work, fg)
    elif layout.phone_h:
        build_foreground(args.logos, "", layout, work, fg)
    mask = None
    if layout.phone_h:
        _, _, vid_w, vid_h = video_rect(crop[2], crop[3], layout)
        mask = work / "mask.png"
        radius = PHONE_SCREEN_RADIUS * layout.phone_h / PHONE_FRAME_SIZE[1]
        build_corner_mask(vid_w, vid_h, radius, mask)
    title_y = 0
    if layout.fill:
        layout = replace(layout, caption_bottom=args.title_bottom or THUMBNAIL_FILL_TITLE_BOTTOM)
    if args.title_size and (layout.phone_h or layout.fill):
        layout = replace(layout, thumbnail_title_size=args.title_size)
    if layout.phone_h is None and not layout.fill:
        # The title is drawn big below the video instead of in the header.
        layout, title_y = fit_thumbnail(args, layout, crop, fg, work)
    ass = work / "title.ass"
    src = args.input
    if args.top_image:
        src, time = work / "top-image-frame.png", 0
        crop = build_top_image_frame(args, args.start + args.thumbnail / FPS, crop, layout, src)
    write_title_ass(args.title, args.arrow, layout, crop, ass, title_y)
    if args.top_image:
        crop = (0, 0, W, layout.height)  # The still is used as is.
    render_thumbnail(src, time, crop, args.blur, layout, bg, fg, mask, ass, output)
    print(f"Wrote {output}", file=sys.stderr)


if __name__ == "__main__":
    main()
