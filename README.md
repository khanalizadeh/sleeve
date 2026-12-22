# Sleeve

An offline CLI for cleaning tags and arranging a music library. Requires Python 3.12 or later.

From this directory:

```powershell
python -m pip install -r requirements.txt
python . "D:\Music" "D:\Organized Music"
python . "D:\Music" "D:\Organized Music" --apply
```

The first organizer command previews the changes. Use `--apply` to write organized
copies, or `--move` to remove each source file once its organized copy is verified.
Use separate, non-nested library and output folders. Empty source folders and
non-audio files are left in place.

Files go into `Album Artist/Album/01 - Title.ext`. Multi-disc sets use names such
as `02.01 - Title.ext` so tracks sort in playback order. The CLI uses the track
artist when album artist is missing, and groups mixed-artist album folders under
`Various Artists`.

Album and title tags lose labels such as `(Album Version)`, `[Deluxe Edition]`,
and `- 2011 Remaster`. Recording labels such as `(Live)`, `(Demo)`, and
`(Radio Edit)` are retained. The CLI normalizes whitespace and shared album tags,
infers missing tags from the library and filenames, and reports track numbers it
assigns from filename order. It supports MP3, FLAC, M4A, MP4, Ogg Vorbis, Opus,
WAV, and AIFF.

Unreadable tracks and conflicting output paths are reported and skipped. An
existing destination can be reused if the cleaned file matches byte for byte.
The CLI exits with status 1 if any track or folder was skipped due to an error.
