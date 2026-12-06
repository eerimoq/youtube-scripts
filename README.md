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
