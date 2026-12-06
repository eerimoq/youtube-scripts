# YouTube scripts

Scripts that make the [Moblin](https://github.com/eerimoq/moblin) YouTube
videos and Shorts.

- `make_short.py` - Makes a Short from a screen recording.
- `make_video.py` - Makes a landscape video from a screen recording.
- `make_gource.py` - Makes gource videos of how Moblin evolved.

Run a script with `--help` for details.

The scripts expect to live in a `scripts` folder inside the folder that holds
the media, and read and write these folders next to it:

```
assets/      Phone frame, music.
recordings/  Screen recordings.
shorts/      Generated Shorts.
videos/      Generated videos.
scripts/     This repository.
```

## Requirements

- macOS. `make_gource.py` uses the system fonts in `/System/Library/Fonts`,
  and the other scripts use the Avenir Next font.
- `ffmpeg`, `gource` and `whisper-cli` (whisper.cpp) in the path.
- The [Moblin](https://github.com/eerimoq/moblin) repository cloned as
  `moblin` next to the media folder (`../moblin` seen from the media folder),
  for the logos and the history. `--logos` and `--moblin` select another
  location.
- The whisper.cpp model `ggml-small.en.bin` in `~/.cache/whisper.cpp/`. It is
  downloaded automatically if missing. `--model` selects another model.
