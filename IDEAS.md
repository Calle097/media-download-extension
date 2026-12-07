# Ideas

Plans for [Media Download Extension](https://github.com/Calle097/media-download-extension), in more detail than the README's **Plans** section. Nothing here is promised. This branch holds only this file, so `main` stays clean.

## Pick the format

**What:** choose the quality, or audio only, before a download starts. Right now you always get whatever `config.txt` says.

**How it could work:**
- A new right-click item, **Download as…**, opens a small window for that address.
- The window asks the helper which formats the video actually has (`yt-dlp -J`). That takes a few seconds. Then it lists them simply: best, each height the video has (1080p, 720p, …), and audio only (MP3 or M4A).
- The extension sends only the choice, like `{"height": 720}` or `{"audio": "mp3"}`. `host.py` turns that into `-f` / `-x` options from a fixed table. It never takes a format string from the extension, for the same reason a URL never becomes a command.
- Plain **Download** keeps using `config.txt`, so nothing changes for it.

**Open questions:**
- Should the window also pick the folder, and so replace **Download to…**?
- Should it remember the last choice for each site?

## Logged-in downloads (cookies)

**What:** videos that need an account (age-restricted, members-only, private) fail today, because yt-dlp gets no login.

**Why yt-dlp can't do it alone:** since Chrome 127, Chrome on Windows encrypts cookies so that only Chrome can decrypt them. `--cookies-from-browser chrome` fails.

**How it could work:** the extension runs inside Chrome, so the `chrome.cookies` API gives it the cookies already decrypted.
- Options gets a list of sites where yt-dlp may use your login. Adding a site asks Chrome for permission for that site only, so the extension never holds access to every site.
- For a site on the list, each download sends that site's cookies to the helper along with the URL. They're read fresh every time, so they never go stale like an exported `cookies.txt`.
- The helper writes them to a temporary file in its own folder, never the download folder, and passes `--cookies`. It deletes the file when yt-dlp exits, and removes leftovers when it starts, in case it crashed.
- They don't go on yt-dlp's command line: `host.py` writes the whole command line into each download's log, and security software often records command lines too.

**Risks:**
- While a download runs, that site's login cookies are in a plain file, which is what Chrome's encryption is there to prevent.
- yt-dlp's documentation warns that YouTube can ban accounts used with yt-dlp. A throwaway account is safer.

**Open questions:**
- Should cookies be used for every site by default, or only for sites you add?
- Should a failed download's notification offer **Try again with my login**?

## Whole playlists

**What:** `--no-playlist` is always passed, so a watch URL with `&list=` only gets the one video.

**How it could work:**
- A **Download whole playlist** menu item. Chrome can show it only on links and pages whose address contains `list=`.
- The panel shows "item 3 of 25" next to the progress bar.
- Cancelling stops the rest. Items that already finished stay, as they do now.

**Open question:** should there be a limit on how many items it downloads?

## Update yt-dlp from Options

**What:** the README tells you to run `yt-dlp -U` by hand. A button in the **Setup** section of Options could do it instead.

**How it could work:** the helper runs `yt-dlp.exe -U`, with no other arguments, and Options shows the version before and after. yt-dlp's version is a date, so Options could also say when it's more than a couple of months old.

## Smaller ones

- **Subtitles:** an Options switch to save them as files or embed them in the video (`--write-subs`, `--embed-subs`).
- **Recent downloads in the panel:** finished downloads stay listed for a while, with **Show in folder**.
- **Edge:** it's built on Chromium, so the extension loads as is. `install.ps1` would also need to write Edge's native-messaging registry key.
