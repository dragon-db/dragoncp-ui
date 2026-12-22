# Uploads (Explore's Local view)

Sending files from your phone or computer straight into a folder of a library
on the media server (2.4.3). It is part of the
[file manager](file-manager.md) and follows its rules.

The case it was built for: a video has no subtitles, you have the subtitle
file on your own device, and you want Jellyfin to show it. Before this that
meant copying the file to the media server by hand and renaming it over SSH.

## Where it is

Open a title in **Explore → Local**, then any of these:

| Where | What it does |
| --- | --- |
| **Upload** beside the folder path | Opens the picker for this folder. Look for the up arrow on narrow screens |
| **⋯** or right click on a video → **Add subtitles** | Opens the pop-up for that one video. What you choose is named after it |
| **Actions** → **Add** → **Upload files** | Uploads into the open folder |
| Right click on the empty space of a folder → **Upload files** | The same |
| Drag files from your desktop onto the page | Highlights the destination, then opens the review with the files already chosen |

It works the same on a phone and on a computer. On a phone the pop-up is a
bottom sheet and **Choose files** opens the phone's own file picker.
Expand **Supported file types** to check the allowed endings.

Uploads go into a folder inside a title. At the top of a library the action
is off: files do not go loose into the library folder.

## What can be uploaded

Only the kinds of file Jellyfin reads from a library folder. The endings come
from Jellyfin's own lists.

| Kind | Endings |
| --- | --- |
| Video | `.mkv .mk3d .webm .mp4 .m4v .mov .qt .3gp .3g2 .f4v .avi .divx .xvid .ts .m2ts .mts .m2t .tp .mpg .mpeg .mpe .m2v .vob .wmv .asf .flv .ogv .ogm .rm .rmvb` |
| Subtitles | `.srt .ass .ssa .vtt .smi .sami .sub .idx .sup .mks` |
| Audio track | `.mka .m4a .mp3 .aac .ac3 .eac3 .ec3 .dts .flac .ogg .oga .opus .wav` |
| Artwork | `.jpg .jpeg .png .webp .gif .tbn` |
| Details | `.nfo` |
| Stream link | `.strm` |

Anything else is refused: programs, scripts, archives, documents, web pages.

Left off on purpose, though Jellyfin knows them:

- Disc images and raw dumps (`.iso .img .bin .nrg .001 .ifo`). Nothing in
  them can be checked from the first bytes.
- `.svg`. It is a picture that can carry scripts.
- `.xml .txt .edl .bif .lrc`. Not needed for a video library here.

### Every file is checked from the inside

The ending alone is never enough. The first bytes of each file must be what
the ending says: a `.mkv` has to start like a Matroska file, a `.png` like a
PNG, a `.srt` has to be text with subtitle timings in it. A program renamed to
`film.mkv` or `subs.srt` is refused, and the refusal is recorded in Activity.

- **Text kinds** (`.srt .ass .ssa .vtt .smi .sami .idx .nfo .strm`) must be
  text from the first byte to the last. Older encodings are fine.
- **A `.nfo`** must be XML details or hold a web address, the two forms
  Jellyfin reads.
- **A `.strm`** may hold web addresses only (`http`, `https`, `rtsp`, `rtmp`),
  one per line. A path to a file is refused, so a stream link can never point
  Jellyfin at a file on the media server.
- **Size.** Video and audio are limited only by the free space on the disk.
  Text subtitles take up to 64 MiB, picture subtitles (`.sup`, `.sub`) 512
  MiB, artwork 64 MiB, a `.nfo` 4 MiB, a `.strm` 8 KiB. An empty file is
  refused.

For video, audio and pictures the check reads the start of the file. It
proves the file is of that kind, not that every later byte is sound. Such a
file can still do nothing on the media server: an upload never gets
permission to run as a program.

## How an upload goes

1. **Choose.** Pick one or more files (up to 100 at a time).
2. **Review.** Each file gets the server's word before anything is sent:
   **Ready**, or why it is left out. Only the name, the size and the first 8
   KiB of each file go to the server for this. An arrow shows the proposed
   name when it changes. Warnings stay visible even with the editor closed.
   Tap a row to edit the name, or use its × to take it off the list. A single
   subtitle or audio track opens for editing automatically.
3. **Upload.** Only ready files go, one at a time. The progress bar stays
   visible while you scroll. **Stop**
   keeps the files that are done and nothing of the rest. Keep the pop-up
   open until it finishes; closing the page cuts the upload off.
4. **Result.** Each file says **Uploaded** or why it was not taken.

The server checks each file again from the bytes that really arrive, so a
review can never be used to get something else through.

## Naming a subtitle after its video

Jellyfin attaches a loose subtitle or audio file to a video only when the
file's name starts with the video's name. After that name it reads a language
and a few marks, each between dots:

```
Example Show - S01E01 - Pilot.mkv
Example Show - S01E01 - Pilot.en.srt
Example Show - S01E01 - Pilot.hin.forced.srt
Example Show - S01E01 - Pilot.en.sdh.srt
```

The pop-up does the naming. Each subtitle or audio file has:

- **Goes with**: the video it belongs to. Opened from a video's own menu, it
  is that video. Opened for a folder, the pop-up pairs each file with the
  episode of the same number (`S01E02`, `1x02`), or with the only video in
  the folder. When it cannot tell, the file keeps its name and the review
  says Jellyfin will not attach it.
- **Language**: a code such as `en`, `hin` or `pt-BR`. A language already in
  the file's name is filled in. The pop-up shows the language's name so a typo
  is seen. **Use language for all** applies the code to all paired tracks
  and rebuilds their names.
- **Forced** and **Hard of hearing**.
- **Saved as**: the resulting name, which you can still edit by hand.

`hi` means "hard of hearing" to Jellyfin, not Hindi. The pop-up refuses `hi`
as a language and says to use `hin`.

A file already named after a video in the folder keeps its name.

## What never happens

- **Nothing is written over.** A name that is taken is refused, in the
  review and again when the file arrives.
- **Nothing lands half-made.** A file arrives under a hidden temporary name
  and takes its real name only when all of it is there and checked. A cut-off
  upload leaves nothing behind.
- **Nothing outside the library folders is reachable**, and no folder reached
  through a link.
- **A title a sync is using takes no upload**, and syncs are kept out of the
  title while a file arrives.
- **One upload at a time**, and never during a file manager run.
- **No upload can run as a program.** A saved file is readable and writable
  as its folder is, and never runnable.
- **Nothing is deleted or replaced** by an upload, ever.

## What is recorded

- **Activity**: one entry per file, naming the admin (`files.upload`). A file
  refused because of what was inside it is recorded too.
- **The media index**: an uploaded video gets a row and a history starting
  "Uploaded in the file manager", the same as a copy. Subtitles, artwork and
  the other kinds are not in the index.

## Test mode

In test mode every check runs and each file is sent and read to its end, but
nothing is saved. The result says so. Activity records it as
`files.rehearsal`. Jellyfin is asked nothing; the result carries what it would
be asked.

## Known limits

- **Jellyfin is told (2.4.5)**, when its connection is on and "Scan the
  library when files arrive" is switched on: each saved file asks for a scan of
  the library it went into, and files uploaded one after another get one scan
  between them, about ten seconds after the last. The result line says so
  ("Jellyfin will be asked to scan "Shows" in a moment."), or why not. With
  Jellyfin off the line reads as before: it shows the file after its next
  scan. A scan that cannot be asked for never fails the upload. See
  [Jellyfin](../jellyfin/README.md).
- An upload runs in the browser tab. It stops if the tab is closed or the
  phone puts the browser to sleep. A connection that sends nothing for two
  minutes is taken as cut off. Send the file again; nothing was kept.
- An upload that is cut off cannot be resumed part way.
- DragonCP's own video tools (What's inside, Edit tracks, the media index)
  cover the endings a sync brings in: `.mkv .mp4 .avi .m4v .mov .wmv .ts
  .m2ts .mpg .mpeg`. A video in another container uploads and plays in
  Jellyfin but is not listed by those tools.
- Folders cannot be uploaded. Make the folder first, then upload into it.

## Where it lives

| Piece | File |
| --- | --- |
| The allowed kinds and the check of what is inside | `services/local_files/upload_rules.py` |
| The review and taking a file | `services/local_files/uploads.py` |
| Routes | `routes/local_files.py` (`/api/file-manager/upload...`) |
| The pop-up | `frontend/src/components/local-files/upload-pop.tsx` |
| Naming after a video | `frontend/src/lib/upload-names.ts` |
| Tests | `tests/test_local_uploads.py`, `frontend/src/lib/upload-names.test.ts` |

API: [`../../reference/api.md`](../../reference/api.md#file-manager).
