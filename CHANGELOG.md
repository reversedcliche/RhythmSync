# RhythmSync changelog

The browser page and the sync tool (`yarg_sync.py`) have their own version numbers.

## First release (page 3.10.5, tool 1.27.19)

- **Add songs:** choose folders with Browse, drop them on the window, or copy them into the Working folder. They are copied, and they show up by themselves. They can also be synced by themselves.
- **Step by step:** each song's page shows which step it is at. Charts, numbers and rarer tools are behind an Advanced switch.
- **Sync:** measures the delay between a music video and its song, writes it to `song.ini`, and checks it across the whole song. When the whole song is off by the same small amount, it corrects the delay once.
- **Star scores:** one to five stars show how well a video lines up, and five gold stars mean a near-perfect match. A `?` means the check couldn't tell. Songs you lined up by hand say Anchored instead. The song list can be sorted by title, artist or stars.
- **Repair:** corrects videos that run at another speed, or that have scenes added or cut.
- **Find a video:** searches YouTube, ranks the results and downloads the one you choose.
- **Preview:** a 25-second clip or the full song, to judge by eye and ear.
- **Anchor editor:** line up difficult videos by hand. It starts with only play, drag and set anchor; More tools adds the rest.
- **Finish:** trims the video, removes its sound and clears the leftovers, inside the song's own folder.
- **Rock Band CONs (YARG only):** put a CON in the Working folder and sync its songs like any other. Finish makes a video beside the CON with the delay built in. The CON itself is never changed. When you take a CON out of the folder, its songs leave the list, and they come back as they were when you put it back.
- **Clone Hero and YARG:** works with both games' song folders. Not tested in Clone Hero yet.
- **Video type:** H.264, H.265 or AV1 for new downloads and repairs, and a button to convert a video you already have.
- **Windows app:** an installer, a Start menu entry and a window of its own. Closing the window stops all work, and a step that is cut off leaves the song as it was.
- **Updates:** looks for a new version once a day (you can switch that off), and updates itself when you press Update.
- **Send feedback:** a button in the menu writes an email for bugs, requests and questions. You see everything before you send it.
- **Privacy:** folders inside your own user folder are shown as `%USERPROFILE%`, so your Windows account name isn't in the window, a screenshot or a video.
- **Credits and licences:** a page under Settings names the software that RhythmSync uses.
- **Vocal and drum separation:** suggested anchors and lyrics in the anchor editor. A line that fits nowhere well gets no suggestion. The installer sets it up unless you untick it. It finds your graphics card (NVIDIA or AMD), downloads what fits it in the background and tests it.
