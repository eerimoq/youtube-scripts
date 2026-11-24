#!/usr/bin/env python3
"""Make a normal 1920x1080 YouTube video from a portrait Moblin recording.

The recording fills the full height in the middle of the video. Its sides are
never cropped, but its top and bottom can be with --top-crop and --bottom-crop,
making it wider. The Moblin logo and name are in the top left corner. The space on the
left lists what you need and the space on the right the setup steps, with the
current step highlighted while it happens in the video. Both lists come from
videos/<name>/<name>.panels.json:

  {
    "needs": ["iPhone or iPad with Moblin", "USB cable"],
    "note": "Links are in the video description",
    "steps": [[20.5, "In Moblin, tap Setup and pick Mobcam"],
              [34.0, "Connect the phone to the computer with a USB cable"]],
    "done": 48.1
  }

The optional note is shown dimmed on a single line in the bottom left corner.
Step times are when each step starts, in recording seconds (like --start and
--end). From "done" all steps are shown as done. Before the first step none is
highlighted.

Captions are not drawn in the video. They are written to videos/<name>/<name>.srt
for uploading to YouTube as closed captions, from the same words.json and
captions.txt files as the Shorts use (see make_short.py).

--thumbnail FRAME writes videos/<name>/<name>-thumbnail.jpg instead of the
video: the given frame of the video (as shown by mpv) on the right, and --title
in big letters on the left, as big as fits. \\N breaks a line and *words* are
green. --arrow points at something in the recording.

Requires ffmpeg (with libass and fontconfig) and whisper-cli on PATH.

Example:

  scripts/make_video.py recordings/mobcam.mp4 --start 4.3 --end 54.5
"""
import argparse
import json
import sys
import subprocess
import tempfile
from pathlib import Path

import make_short
from make_short import ARROW_ASS, FONT, GREEN_ASS, REPO, ass_time, run

W, H = 1920, 1080
FPS = 30
LOGO_X, LOGO_Y, LOGO_H = 36, 30, 56  # Moblin logo in the top left corner.
BRAND_SIZE = 52  # "Moblin" next to the logo.
NOTE_SIZE = 34  # The note in the bottom left corner.
HEADING_SIZE = 60
ITEM_SIZE = 42
PANEL_MARGIN = 50  # Between the panels' text and the video or the edges.
MARKER_W = 48  # Room for the bullet or step number before an item's text.
HEADING_GAP = 44  # Below a heading.
ITEM_GAP = 30  # Between items.
WHITE_ASS = "&H00FFFFFF&"
DIM_ALPHA = "&H99&"  # Steps not started yet.
CHECK = "✓"
THUMBNAIL_MARGIN = 70  # Around the thumbnail's title.
THUMBNAIL_TITLE_TOP = 150  # Below the logo.
THUMBNAIL_VIDEO_W = 1100  # The widest the thumbnail's frame gets.


def ass_header():
    style = ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
             "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
             "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
             "MarginR, MarginV, Encoding")
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
{style}
Style: Note,{FONT} Demi Bold,{NOTE_SIZE},{WHITE_ASS},{WHITE_ASS},&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,0,2,1,0,0,0,1
Style: Brand,{FONT} Bold,{BRAND_SIZE},{WHITE_ASS},{WHITE_ASS},&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,0,3,4,0,0,0,1
Style: Heading,{FONT} Heavy,{HEADING_SIZE},{WHITE_ASS},{WHITE_ASS},&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,0,2,7,0,0,0,1
Style: Item,{FONT} Demi Bold,{ITEM_SIZE},{WHITE_ASS},{WHITE_ASS},&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,0,2,7,0,0,0,1
Style: Title,{FONT} Heavy,100,{WHITE_ASS},{WHITE_ASS},&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,9,5,4,0,0,0,1
Style: Arrow,{FONT},20,{ARROW_ASS},{ARROW_ASS},&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,7,5,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def event(start, end, style, left, right, top, text):
    """A top left aligned event, wrapped between left and right (x positions)."""
    return (f"Dialogue: 0,{ass_time(start)},{ass_time(end)},{style},,"
            f"{left},{W - right},{top},,{text}\n")


def ink_box(events, work):
    """First and last column and row (left, top, right, bottom) with any drawn
    pixel when rendering the events."""
    ass = work / "measure.ass"
    ass.write_text(ass_header() + "".join(events))
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s={W}x{H}:d=1",
         "-vf", f"ass='{ass}',format=gray", "-frames:v", "1", "-f", "rawvideo", "-"],
        check=True, capture_output=True).stdout
    rows = [y for y in range(H) if max(raw[y * W:(y + 1) * W]) > 40]
    columns = [x for x in range(W) if max(raw[x::W]) > 40]
    return columns[0], rows[0], columns[-1], rows[-1]


def ink_rows(events, work):
    """First and last row with any drawn pixel when rendering the events."""
    _, top, _, bottom = ink_box(events, work)
    return top, bottom


class Measure:
    """Heights of wrapped text, from the number of lines libass makes."""

    def __init__(self, work):
        self.work = work
        self.cache = {}

    def lines(self, style, left, right, text):
        def ink(text):
            return ink_rows([event(0, 1, style, left, right, 100, text)], self.work)

        if style not in self.cache:
            top1, bottom1 = ink("Xg")
            top2, bottom2 = ink("Xg\\NXg")
            self.cache[style] = (bottom1 - top1, (bottom2 - top2) - (bottom1 - top1))
        one, spacing = self.cache[style]
        top, bottom = ink(text)
        return round((bottom - top - one) / spacing) + 1, spacing

    def height(self, style, left, right, text):
        count, spacing = self.lines(style, left, right, text)
        return count * spacing


def panel_events(panel, top, duration):
    """Events drawing a panel's heading and items, with the items' look changing
    over time. panel["states"] is a list of (start, end, [state per item])."""
    events = [event(0, duration + 1, "Heading", panel["left"], panel["right"], top,
                    panel["heading"])]
    for start, end, states in panel["states"]:
        y = top + panel["heading_h"] + HEADING_GAP
        for i, (text, item_h) in enumerate(zip(panel["items"], panel["heights"])):
            marker, style = {
                "bullet": ("•", ""),
                "plain": (f"{i + 1}", ""),
                "done": (CHECK, ""),
                "current": (f"{i + 1}", f"{{\\c{GREEN_ASS}}}"),
                "later": (f"{i + 1}", f"{{\\alpha{DIM_ALPHA}}}"),
            }[states[i]]
            marker_style = f"{{\\c{GREEN_ASS}}}" if states[i] == "done" else style
            left = panel["left"]
            events.append(event(start, end, "Item", left, left + MARKER_W, y,
                                marker_style + marker))
            events.append(event(start, end, "Item", left + MARKER_W, panel["right"], y,
                                style + text))
            y += item_h + ITEM_GAP
    return events


def step_states(steps, done, start, duration):
    """(start, end, states) per interval between the step times, in video time."""
    times = [0] + [max(t - start, 0) for t, _ in steps]
    if done is not None:
        times.append(max(done - start, 0))
    times.append(duration + 1)
    n = len(steps)
    result = []
    for k in range(len(times) - 1):
        if k == 0:
            states = ["plain"] * n
        elif k > n:
            states = ["done"] * n
        else:
            states = ["done"] * (k - 1) + ["current"] + ["later"] * (n - k)
        result.append((times[k], times[k + 1], states))
    return result


def write_panels_ass(content, vid_x, vid_w, logo_w, face_y, start, duration, work, path):
    measure = Measure(work)
    left = {"heading": "What you need", "items": content["needs"],
            "left": PANEL_MARGIN, "right": vid_x - PANEL_MARGIN,
            "states": [(0, duration + 1,
                        ["bullet"] * len(content["needs"]))]}
    right = {"heading": "How to set it up", "items": [text for _, text in content["steps"]],
             "left": vid_x + vid_w + PANEL_MARGIN, "right": W - PANEL_MARGIN,
             "states": step_states(content["steps"], content.get("done"), start, duration)}
    heights = []
    for panel in (left, right):
        panel["heading_h"] = measure.height("Heading", panel["left"], panel["right"],
                                            panel["heading"])
        panel["heights"] = [measure.height("Item", panel["left"] + MARKER_W, panel["right"],
                                           text) for text in panel["items"]]
        heights.append(panel["heading_h"] + HEADING_GAP + sum(panel["heights"])
                       + ITEM_GAP * (len(panel["items"]) - 1))
    # Both headings at the same height, the taller panel vertically centered.
    top = (H - max(heights)) // 2
    events = panel_events(left, top, duration) + panel_events(right, top, duration)
    if content.get("note"):
        # As far from the bottom left corner as the logo is from the top left, never
        # wrapped.
        events.append(f"Dialogue: 0,{ass_time(0)},{ass_time(duration + 1)},Note,,"
                      f"{LOGO_X},0,{LOGO_Y},,{{\\q2\\alpha{DIM_ALPHA}}}↓ {content['note']}\n")
    events.append(brand_event(logo_w, face_y, duration, work))
    path.write_text(ass_header() + "".join(events))


def brand_event(logo_w, face_y, duration, work):
    """The name next to the logo, its ink vertically centered on the logo's face."""
    def brand(y):
        pos = f"{{\\pos({LOGO_X + logo_w + 16},{y})}}"
        return event(0, duration + 1, "Brand", 0, W, 0, pos + "Moblin")

    top, bottom = ink_rows([brand(H // 2)], work)
    return brand(round(H // 2 + face_y - (top + bottom) / 2))


def write_thumbnail_ass(title, arrows, crop, vid_x, vid_y, vid_w, logo_w, face_y, work,
                        path):
    """The title left of the video, as big as fits, and the arrows on top of
    everything."""
    text = make_short.title_text(title)
    left, right = THUMBNAIL_MARGIN, vid_x - THUMBNAIL_MARGIN
    top, bottom = THUMBNAIL_TITLE_TOP, H - THUMBNAIL_MARGIN
    center = (top + bottom) // 2

    def title_event(size, y=center):
        return event(0, 10, "Title", 0, W, 0, f"{{\\q2\\pos({left},{y})\\fs{size}}}{text}")

    def fits(size):
        box = ink_box([title_event(size)], work)
        return box[2] <= right and box[3] - box[1] <= bottom - top

    low, high = 40, 500  # The biggest size that fits is in [low, high).
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if fits(middle) else (low, middle)
    # The ink, not the line boxes, vertically centered.
    _, ink_top, _, ink_bottom = ink_box([title_event(low)], work)
    events = [title_event(low, round(2 * center - (ink_top + ink_bottom) / 2)),
              brand_event(logo_w, face_y, 10, work)]
    scale = vid_w / crop[0]
    for arrow in arrows:
        drawing = make_short.arrow_path(
            vid_x + arrow.x1 * scale, vid_y + (arrow.y1 - crop[2]) * scale,
            vid_x + arrow.x2 * scale, vid_y + (arrow.y2 - crop[2]) * scale, arrow.size)
        events.append(f"Dialogue: 1,{ass_time(0)},{ass_time(10)},Arrow,,0,0,0,,"
                      f"{{\\pos(0,0)\\p1}}{drawing}{{\\p0}}\n")
    path.write_text(ass_header() + "".join(events))


def render_thumbnail(src, time, crop, vid_x, vid_y, vid_w, vid_h, bg, ass, output):
    """The recording's frame at time seconds on the background, with the title."""
    # A still image, as the video's first frame may come after the background's.
    frame = ass.with_name("frame.png")
    run(["ffmpeg", "-v", "error", "-y", "-ss", str(time), "-i", str(src),
         "-frames:v", "1", str(frame)])
    run(["ffmpeg", "-v", "error", "-y", "-i", str(bg), "-i", str(frame),
         "-filter_complex",
         f"[1:v]crop={crop[0]}:{crop[1]}:0:{crop[2]},scale={vid_w}:{vid_h}:flags=lanczos,"
         f"setsar=1[v];[0:v][v]overlay={vid_x}:{vid_y},ass='{ass}'[out]",
         "-map", "[out]", "-frames:v", "1", "-q:v", "2", str(output)])


def logo_face(logo):
    """Width of the logo when LOGO_H tall, and the vertical center of its face (its
    widest rows, below the leaf) in the video."""
    width, height = make_short.probe_size(logo)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(logo), "-vf",
                          "alphaextract,format=gray", "-f", "rawvideo", "-"],
                         check=True, capture_output=True).stdout
    widths = [sum(v > 128 for v in raw[y * width:(y + 1) * width]) for y in range(height)]
    widest = [y for y, w in enumerate(widths) if w >= max(widths) - 6]
    face = (widest[0] + widest[-1]) / 2
    return round(width * LOGO_H / height), LOGO_Y + face * LOGO_H / height


def build_background(logo, path):
    """The Shorts' dark diagonal gradient, with the Moblin logo in the top left
    corner."""
    t = "clip((X*W+Y*H)/(W*W+H*H),0,1)"
    (r0, g0, b0), (r1, g1, b1) = make_short.BACKGROUND_COLORS
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
         f"color=black:s={W}x{H}:d=1:r=1,format=rgba,"
         f"geq=r='{r0}+{r1 - r0}*{t}':g='{g0}+{g1 - g0}*{t}':b='{b0}+{b1 - b0}*{t}':a=255",
         "-i", str(logo), "-filter_complex",
         f"[1:v]scale=-1:{LOGO_H}:flags=lanczos[logo];"
         f"[0:v][logo]overlay={LOGO_X}:{LOGO_Y}:format=rgb",
         "-frames:v", "1", str(path)])


def srt_time(t):
    ms = round(max(t, 0) * 1000)
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(groups, path):
    cues = []
    for gi, group in enumerate(groups):
        text = " ".join(t for _, _, t in group)
        cues.append(f"{gi + 1}\n{srt_time(group[0][0])} --> "
                    f"{srt_time(make_short.group_end(groups, gi))}\n{text}\n")
    path.write_text("\n".join(cues))


def render(src, start, end, crop, vid_x, vid_w, bg, ass, output):
    trim = ["-ss", str(start)] + (["-to", str(end)] if end else [])
    run(["ffmpeg", "-v", "error", "-y",
         "-loop", "1", "-framerate", str(FPS), "-i", str(bg),
         *trim, "-i", str(src),
         "-filter_complex",
         # The recording's first frame may come a bit after 0 after seeking, which
         # would make the video start with only the background.
         f"[1:v]setpts=PTS-STARTPTS,crop={crop[0]}:{crop[1]}:0:{crop[2]},"
         f"scale={vid_w}:{H}:flags=lanczos,setsar=1[v];"
         f"[0:v][v]overlay={vid_x}:0:shortest=1,ass='{ass}',format=yuv420p[out]",
         "-map", "[out]", "-map", "1:a",
         "-r", str(FPS), "-c:v", "libx264", "-preset", "slow", "-crf", "18",
         "-profile:v", "high", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
         str(output)])


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, help="Portrait recording.")
    parser.add_argument("--start", type=float, default=0.0,
                        help="Start time in seconds, to cut an unwanted intro.")
    parser.add_argument("--end", type=float, help="End time in seconds.")
    parser.add_argument("--top-crop", type=int, default=0,
                        help="Pixels to crop at the top of the recording.")
    parser.add_argument("--bottom-crop", type=int, default=0,
                        help="Pixels to crop at the bottom of the recording.")
    parser.add_argument("--logos", type=Path, default=make_short.DEFAULT_LOGOS,
                        help=f"Moblin logos directory (default: {make_short.DEFAULT_LOGOS}).")
    parser.add_argument("--model", type=Path, default=make_short.DEFAULT_MODEL,
                        help=f"whisper.cpp model (default: {make_short.DEFAULT_MODEL}).")
    parser.add_argument("--retranscribe", action="store_true",
                        help="Run whisper again, e.g. after changing --start or --end.")
    parser.add_argument("--thumbnail", type=int, metavar="FRAME",
                        help="Instead of the video, write a thumbnail with the given frame "
                             "of the video (starting at 0, as shown by mpv). Needs --title.")
    parser.add_argument("--title", help="Thumbnail only: the big title. \\N breaks a line "
                                        "and *words* are green.")
    parser.add_argument("--arrow", type=make_short.parse_arrow, action="append", default=[],
                        metavar="X1:Y1:X2:Y2[:SIZE]",
                        help="Thumbnail only: draw an arrow from X1:Y1 to X2:Y2 (recording "
                             "pixels, before cropping). SIZE scales its thickness "
                             "(default 1). Can be given several times.")
    args = parser.parse_args()
    if args.thumbnail is not None and not args.title:
        parser.error("--thumbnail needs --title")

    name = args.input.stem
    base = REPO / "videos" / name / f"{name}.mp4"
    base.parent.mkdir(parents=True, exist_ok=True)
    panels_path = base.with_suffix(".panels.json")
    if not panels_path.exists():
        sys.exit(f"{panels_path} is missing, see --help for its format.")
    content = json.loads(panels_path.read_text())

    src_w, src_h = make_short.probe_size(args.input)
    if src_h <= src_w:
        parser.error("only portrait recordings are supported")
    crop_h = src_h - args.top_crop - args.bottom_crop
    if crop_h <= src_w and args.thumbnail is None:
        parser.error("the cropped recording must still be portrait")
    crop = (src_w, crop_h, args.top_crop)  # Width, height and top.
    vid_w = round(H * src_w / crop_h / 2) * 2
    vid_x = (W - vid_w) // 2
    duration = (args.end or make_short.probe_duration(args.input)) - args.start

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        logo = args.logos / "default/logo-default.png"
        logo_w, face_y = logo_face(logo)
        bg = work / "background.png"
        build_background(logo, bg)
        if args.thumbnail is not None:
            # The frame on the right, the title on the left. Full height, or vertically
            # centered when that would make it too wide.
            vid_w = min(vid_w, THUMBNAIL_VIDEO_W)
            vid_h = min(round(vid_w * crop_h / src_w), H)
            vid_x, vid_y = W - vid_w, (H - vid_h) // 2
            ass = work / "thumbnail.ass"
            write_thumbnail_ass(args.title, args.arrow, crop, vid_x, vid_y, vid_w, logo_w,
                                face_y, work, ass)
            output = base.with_name(f"{name}-thumbnail.jpg")
            render_thumbnail(args.input, args.start + args.thumbnail / FPS, crop, vid_x,
                             vid_y, vid_w, vid_h, bg, ass, output)
            print(f"Wrote {output}", file=sys.stderr)
            return
        groups = make_short.caption_groups(
            args.input, args.start, args.end, args.model, base.with_suffix(".words.json"),
            base.with_suffix(".captions.txt"), args.retranscribe, work)
        srt = base.with_suffix(".srt")
        write_srt(groups, srt)
        print(f"Wrote {srt}", file=sys.stderr)
        ass = work / "panels.ass"
        write_panels_ass(content, vid_x, vid_w, logo_w, face_y, args.start, duration, work,
                         ass)
        render(args.input, args.start, args.end, crop, vid_x, vid_w, bg, ass, base)
        print(f"Wrote {base}", file=sys.stderr)


if __name__ == "__main__":
    main()
