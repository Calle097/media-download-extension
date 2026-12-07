# Media Download Extension

A personal Chrome extension for Windows that downloads the current page, a link or a video with [yt-dlp](https://github.com/yt-dlp/yt-dlp). Mostly useful for those sites supported by yt-dlp that do not have an easy way to download things like YouTube or X.

## How it works

A Chrome extension can't run programs itself, so it talks to a small helper through Chrome's [native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging):

```
toolbar click / right-click  →  extension (background.js)
                                   │  connectNative("local.ytdlp_bridge"), {type: "download", url, folder}
                                   ▼
                                Chrome finds host\local.ytdlp_bridge.json via the registry
                                   │  runs host\host.bat → host\host.py
                                   ▼
                                host.py starts yt-dlp (hidden), writes its output to a log,
                                and sends progress back to the extension until it finishes
```

The download keeps going if you close Chrome. You just won't get the progress or the notification, and you can't cancel it from the extension anymore.

## Requirements

The extension does nothing on its own. It needs Windows, Chrome, and these programs on `PATH`:

| Program | What it's for | Where to get it |
| --- | --- | --- |
| Python 3 | Runs the helper | [python.org](https://www.python.org/downloads/). Tick **Add python.exe to PATH** when installing. |
| yt-dlp | Does the downloading | [`yt-dlp.exe` from the releases page](https://github.com/yt-dlp/yt-dlp/releases/latest). It must be the `.exe`, because `.bat`/`.cmd` wrappers are refused (see [Security](#security)). Update it with `yt-dlp -U`. |
| ffmpeg | Merges video and audio, converts formats | [yt-dlp's ffmpeg builds](https://github.com/yt-dlp/FFmpeg-Builds/releases/latest) (`win64-gpl`). Put its `bin` folder on `PATH`. |
| deno (recommended) | Without it, some YouTube formats are missing | [deno.com](https://deno.com/) |

If a required program is missing, the toolbar icon shows a red **!**; hover over it for details.
- If yt-dlp or the helper is missing, clicking the icon opens the **Setup** list in Options.
- If only ffmpeg is missing, clicking still downloads, but formats that need merging fail.

## Setup

1. Install the [requirements](#requirements).
2. Register the helper. This writes one registry key under your user and needs no admin rights:
   ```powershell
   powershell -ExecutionPolicy Bypass -File host\install.ps1
   ```
   Run it again if you move the repo folder.
3. Open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, and pick the `extension` folder.
   The extension ID is always `jfgdgkkabcdeanjhomljlcnhclpifgbm`, because the `key` in `manifest.json` fixes it.

## Use

- **Toolbar button:** when nothing is downloading, downloads the current tab to your download folder. While downloads are running, it opens a panel instead:
  - one row per download, with a progress bar, size, speed, time left and **✕** to cancel;
  - **Download this page** and **Download to…** buttons, for starting another download.

  Cancelling stops yt-dlp, and any ffmpeg it started, and deletes that download's partial files.
- **Right-click → Download with yt-dlp ▸**
  - **Download:** saves to your download folder.
  - **Download to…:** asks for a folder for just this download. The dialog opens in the folder you picked last time.

  Which address yt-dlp gets depends on where you right-click:
  - **A link:** the link's address.
  - **A video or audio element:** its file, if it has a plain http(s) address. Otherwise the page's address.
  - **Inside an embedded frame**, such as a video player from another site: that frame's address.
  - **Anywhere else**, including images and selected text: the page's address.

  yt-dlp never saves the page itself:
  - It looks for video or audio at that address, using its support for over 1,700 sites. On other pages, it looks for embedded players and video files.
  - If it finds nothing, nothing is saved and you get a "Download failed" notification.
  - A link that points straight at a file is saved too. An image keeps its extension. Anything else (a PDF, a zip, a program) is saved with the extension `.unknown_video`, so nothing is ever saved as a runnable `.exe`.
- **Twice the same:** starting a download that's already running for the same address and folder just shows "Already downloading".
- **Options** (right-click the toolbar icon → Options) has three sections:
  - **Setup:** which required programs were found.
  - **Download folder:** pick the default folder, or switch back to Downloads.
  - **Keyboard shortcuts:** which keys are set.
- **Keyboard shortcuts:** none are set by default. You can set two at `chrome://extensions/shortcuts`:
  - "Activate the extension", which does the same as the toolbar button.
  - "Download to…".
- **Badge:** shows `42%` for one download, or the number of downloads running. Hover over the icon to see each download's progress, speed and time left.
- **Notification when done:** click it to show the file in Explorer. If the download failed, clicking it opens the log.

## Where things go

| What | Where |
| --- | --- |
| Downloads | The folder from Options (default: your Downloads folder), or the one picked with **Download to…**. It's passed to yt-dlp as `-P`, so it beats a `-P` in your yt-dlp config, but an absolute `-o` there still wins. |
| yt-dlp settings | Only `%APPDATA%\yt-dlp\config.txt` (format, filename template, …). yt-dlp's other config locations are ignored on purpose; see [Security](#security). |
| One log per download | `%LOCALAPPDATA%\yt-dlp-bridge\logs\` (newest 100 kept) |
| Helper's own log | `%LOCALAPPDATA%\yt-dlp-bridge\host.log` |

## Security

The helper runs programs on your PC on behalf of a browser, so it's built to keep websites from steering it:

- **Only this extension can talk to the helper.** `allowed_origins` names its fixed ID. Web pages can't reach the extension at all; they can only decide what a link points to.
- **A URL can never become a command.**
  - It must be an `http(s)` URL.
  - It reaches yt-dlp on its input (`--batch-file -`), never on a command line.
  - Only `yt-dlp.exe` is run, never a `.bat`/`.cmd`. Windows runs those through `cmd.exe`, which would treat `&` or `|` in a URL as a command.
- **Nothing in a download folder is trusted.**
  - yt-dlp is started with `--ignore-config`, so a `yt-dlp.conf` that a website dropped into Downloads is not loaded.
  - yt-dlp runs from the helper's own folder, with ffmpeg and deno passed by full path. A stray `ffmpeg.exe` or `deno.exe` in a download folder is never run.
- **A website can't fake the helper's messages.** The helper only trusts lines from yt-dlp that carry a random marker it generates for each download. **Show in folder** only opens files on local drives, never `\\server` paths.
- **Keep it updated.** yt-dlp and ffmpeg process content straight from websites, so run `yt-dlp -U` and update ffmpeg now and then.
- **Lock down your `PATH`.** Folders on it should be writable only by you and administrators. Anyone who can write to a `PATH` folder can swap in their own `yt-dlp.exe` or `ffmpeg.exe`.

Known limits:
- `--no-playlist` is always passed, so a watch URL with `&list=` gets only that video. A playlist or channel URL still downloads every item. Cancel it from the panel; items that already finished stay.
- Logs keep the full URL of every download in `%LOCALAPPDATA%\yt-dlp-bridge`.

## Troubleshooting

- **"The yt-dlp helper is not installed"**: run `host\install.ps1`.
- **"Access to the specified native messaging host is forbidden"**: the extension ID doesn't match `allowed_origins` in `host\local.ytdlp_bridge.json`.
- Other errors from Chrome show up in the extension's service worker console. Go to `chrome://extensions` and click **service worker** under the extension.

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File host\uninstall.ps1
```

Then remove the extension in `chrome://extensions`. Logs stay in `%LOCALAPPDATA%\yt-dlp-bridge` until you delete them.

## Plans

- **Pick the format:** a window to choose the quality, or audio only, before a download starts.
- **Logged-in downloads:** give yt-dlp Chrome's cookies for sites you allow, so videos that need an account work.
- **Whole playlists:** an option to download every video in a playlist, not just the one you're on.

More detail, and smaller ideas, on the [`ideas` branch](https://github.com/Calle097/media-download-extension/blob/ideas/IDEAS.md).

## License

[MIT](LICENSE)
