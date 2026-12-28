<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/rhythmsync-logo-for-dark-background.svg">
    <img src="docs/rhythmsync-logo-for-light-background.svg" alt="RhythmSync" width="380">
  </picture>
</h1>

**Music video sync for Clone Hero and YARG.**

| [![Watch the overview on YouTube](docs/video-overview.jpg)](https://youtu.be/WnnejPihgFo) | [![Watch the tutorial on YouTube](docs/video-tutorial.jpg)](https://youtu.be/ajcnqGzO0Kc) |
|:---:|:---:|
| [▶ **Overview** (41 seconds)](https://youtu.be/WnnejPihgFo) | [▶ **Tutorial** (2 minutes)](https://youtu.be/ajcnqGzO0Kc) |

Lines up background music videos with the songs in your [Clone Hero](https://clonehero.net) or [YARG](https://yarg.in) library. It measures the delay between the video's own sound and the song, writes it to `song.ini`, checks the result across the whole song, and repairs videos that run at another speed or have scenes added or cut.

Everything happens in one folder, the **Working folder**. RhythmSync copies the songs you add into it, you sync them there, and you move them to your game when they are done.

**RhythmSync is in beta.** It works, but expect rough edges. If something goes wrong, tell me with **Send feedback** in the app.

This is an unofficial fan project, not affiliated with Clone Hero, YARG or their developers.

![The song list, with one song open](docs/working.jpg)

## What it does

- **Sync:** finds the delay, sets `video_start_time`, and scores it: one to five stars, five gold stars for a near-perfect match, or `?` when it can't tell. Below four stars, it tries to repair the video and keeps the repair only if it helped.
- **Preview:** a short clip or the full song with the video at its delay, so you can judge by eye and ear.
- **Find videos:** searches YouTube for songs with no video and ranks the results. You choose which one to download.
- **Anchor editor:** for difficult videos. You mark spots where the video matches the song, and the video is repaired around them. It opens with only play, drag and set anchor; **More tools** adds the rest.
- **Finish:** trims the video, removes its sound and clears the leftovers, right in the song's own folder. You choose which of the three to do.

It reads song folders that have a `song.ini` and separate audio files (`.ogg`, `.opus`, `.mp3`, `.wav`). It also reads [Rock Band CONs](#rock-band-cons-yarg-only). Other packed songs, such as `.sng` files, are not supported.

## Quick start

You need Windows 10 or 11 (64-bit).

1. Download `RhythmSync-Setup.exe` from [Releases](https://github.com/reversedcliche/RhythmSync/releases) and run it. It installs for your account only, without administrator rights.
   - Windows may show **Windows protected your PC**, because the installer isn't signed. If you downloaded it from this page, choose **More info > Run anyway**.
   - The installer has a ticked box for [vocal and drum separation](#optional-extras), a big download (2 to 4.5 GB) that runs in the background. Untick it if you don't want it.
2. RhythmSync opens in its own window. The suggested choices are fine for most people: press **Save and start**. You can change them later under **Settings**.
3. If ffmpeg is marked as missing under **Programs**, press **Install ffmpeg**.

The **Overview** always shows what to do next.

![The setup page](docs/setup.jpg)

Close the window when you are done: that stops everything. If jobs are still running it asks first, and a step that is cut off leaves the song as it was before that step.

**Updates:** RhythmSync looks for a new version once a day and shows what's new. Press **Update** and it downloads the new version, closes, updates and opens again by itself. Nothing is downloaded before you press it, and a running job is finished first. You can switch the daily look off, or press **Check now**, under **Settings > Updates**. A copy that you run from the source shows a link to the download page instead.

To remove RhythmSync, use **Settings > Apps** in Windows. Your songs, backups and settings are kept.

### Run it from the source instead

1. Install Python 3.12 or newer and ffmpeg, if you don't have them:

   ```powershell
   winget install Python.Python.3.13
   ```

   ```powershell
   winget install Gyan.FFmpeg
   ```

2. Download this repository (**Code > Download ZIP**) and unzip it to a folder of its own.
3. Run `setup.bat`. It puts the Python packages and yt-dlp in a `.venv` folder next to the tool.
4. Run `start_gui.bat`. The page opens at <http://127.0.0.1:8766> and only your own PC can reach it.

## Sync a song

1. Press **Add songs** and choose song folders, or drop them on the window. You can also copy them into the Working folder yourself: they show up in the list on their own.
2. If it has no video, **Find a video** searches YouTube and you pick one.
3. **Sync** works out when the video has to start, and checks the whole song.
4. **Preview 25 s** or **Full song** lets you check it yourself. You hear the song, not the video's own sound, so watch the singer's lips and the drummer's hands. Songs that Sync isn't sure about wait under **Listen**.
5. **Finish** trims the video, removes its sound and cleans up.
6. Move the song's folder to your game's songs folder, replacing the old one, and rescan songs in the game.

The bar at the top of a song's page shows which step it is at. The page starts with only the main steps. Tick **Advanced** to see the charts, delays, anchors, logs and more tools.

**Sync new songs** in the menu is off at first. When it is on, songs you add that already have a video are synced by themselves.

## Clone Hero and YARG

Both games read `video_start_time` from `song.ini`, so a synced song works in either one. They differ in the videos they play. Choose the **video type** for new downloads and repairs on the Overview or under **Settings**:

- **H.264** (the default) has the biggest files. It is the type [Clone Hero's wiki](https://wiki.clonehero.net/books/guides-and-tutorials/page/custom-content) lists for `.mp4` on Windows and Mac. YARG plays it too.
- **H.265** makes smaller files. It may not play in Clone Hero.
- **AV1** makes the smallest files. It may not play in Clone Hero.

A video that is already in your songs keeps its type unless it needs a repair. To change it, open the song and choose **More > Convert to...**, or tick several songs in the table and choose **Convert**. A small video, or a download that would hardly shrink, stays H.264 when H.265 or AV1 is chosen.

In Clone Hero, turn on **Song Videos** in the settings. The Clone Hero setting follows its wiki and has not been tested in the game yet.

## Rock Band CONs (YARG only)

YARG plays a CON as it is, but it can't read a video delay for one. RhythmSync builds the delay into the video instead.

1. Add the CON with **Add songs**, or drop it on the window. Each song in it appears in the list with a **CON** mark.
2. Find a video, sync it and check it, like any other song.
3. **Finish** makes a video beside the CON, with the delay built in and no sound. A CON with one song gets `<CON file name>.mp4`. In a pack, each song's video is named after its short name.
4. Move the CON and its videos together to your YARG songs folder and rescan. Its songs then leave the list. **Cleanup** can remove the work folders RhythmSync made for them (they are hidden in Explorer). Until then, putting the CON back brings its songs back as they were.

- The CON itself is only read, never changed.
- CONs with encrypted audio can't be used. They are listed with the reason and left alone.
- YARG looks for a video by the song's short name first. If two CONs contain the same song, keep them in different folders.
- The video names follow YARG v0.15.0. Clone Hero doesn't read CONs.

## Your files

- Songs are changed where they are, inside the Working folder. Put copies there and keep your originals until you are happy with the result. For a CON, only the video beside it is new. RhythmSync never touches your game's songs folder.
- Repairs keep the earlier video next to the new one, so **Undo last change** can bring it back.
- **Finish** with **Clean up** ticked moves those earlier videos and the previews to the Recycle Bin. Without it they stay in the song's folder, and **Cleanup** can clear them later.
- A video without sound can't be checked or repaired again, so listen before you remove it.
- Settings are saved in `%LOCALAPPDATA%\RhythmSync`.

## Optional extras

The tool works without any of these. Buttons that need a missing extra are hidden, or say what is missing.

- **Deno:** helps yt-dlp find every YouTube format. Install it under **Settings > Programs**.
- **Audacity:** opens the song and video sound side by side. Found by itself, or set under Settings.
- **Vocal and drum separation:** lets the anchor editor suggest anchors and show lyrics. The installer sets it up unless you untick the box; you can also set it up, stop it or remove it under **Settings**. RhythmSync finds your graphics card, downloads what fits it in the background, and tests it before using it. You can use RhythmSync meanwhile. If you close it, the download goes on the next time. Uninstalling RhythmSync removes these downloads too, except the Demucs model (under 100 MB), which stays in `.cache\huggingface` in your user folder. Other programs may use that folder too.

  | Graphics card | Does the work | Download | Disk |
  |---|---|---|---|
  | AMD RX 7300 to 7900 and RX 9050 to 9070 (also RX 6800 to 6950 and Ryzen AI, which are untested), on Windows 11 | the card | about 3.3 GB | about 6.5 GB |
  | NVIDIA RTX, and GTX 16 | the card | about 4 GB | about 5.5 GB |
  | NVIDIA GTX 750 to 1080 | the card | about 4.3 GB | about 6.5 GB |
  | Anything else | the processor (slow) | about 1.9 GB | about 3 GB |

  Keep your graphics driver up to date. If the card fails the test, the processor is used, and Settings says why. Tested on an RX 9070 XT; not tested on NVIDIA cards yet.

![The anchor editor](docs/anchor-editor.jpg)

## What goes online

There is no account and no tracking. The tool contacts:

- **YouTube**, when you search for or download a video.
- **GitHub**, once a day, for the newest version number, and for the new version when you press Update. You can switch the daily look off under Settings.
- **Apple's public iTunes search**, for album covers.
- The download sites of ffmpeg, Deno and yt-dlp, when you install or update them.
- **For vocal and drum separation:** python.org, PyPI, PyTorch, AMD or NVIDIA, OpenAI's Whisper download and Hugging Face, while it is set up. Your card's name is not sent, only the files for it are downloaded.

You are responsible for the videos you download. Check YouTube's terms and the copyright rules where you live, and don't share songs or videos you have no rights to. This repository contains no songs, charts or videos.

## Command line

The measuring tool also works by itself:

```powershell
.venv\Scripts\python.exe yarg_sync.py --help
```

## Feedback

Found a bug, or want something added? Press **Send feedback** in the menu, or write to [Rhythmsync@protonmail.me](mailto:Rhythmsync@protonmail.me). The button writes an email in your own mail program, so you see everything before you send it. RhythmSync sends nothing by itself.

## Credits

RhythmSync is built on the work of others:

- **In the installer:** [Python](https://www.python.org), [NumPy](https://numpy.org), [SciPy](https://scipy.org), [yt-dlp](https://github.com/yt-dlp/yt-dlp) and its parts, and [Inno Setup](https://jrsoftware.org/isinfo.php).
- **Installed separately:** [FFmpeg](https://ffmpeg.org) (the [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) build, which includes [Chromaprint](https://acoustid.org/chromaprint)) and [Deno](https://deno.com).
- **Downloaded for vocal and drum separation:** [Demucs](https://github.com/adefossez/demucs), [Whisper](https://github.com/openai/whisper), [stable-ts](https://github.com/jianfch/stable-ts), [audio-separator](https://github.com/nomadkaraoke/python-audio-separator), the Mel-Band RoFormer Karaoke model by aufr33 and viperx, [PyTorch](https://pytorch.org), and AMD's or NVIDIA's libraries. Some of these have limits on commercial use.
- **Music in the two videos:** "Cool Hard Facts" by Kevin MacLeod ([incompetech.com](https://incompetech.com)), edited. Licensed under [Creative Commons: By Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).

[CREDITS.md](CREDITS.md) lists everything with its licence. The licence texts are in the app, under **Settings > Credits and licences**.

## More

- [CHANGELOG.md](CHANGELOG.md) lists the changes in each release.
- Released under the [MIT licence](LICENSE).
