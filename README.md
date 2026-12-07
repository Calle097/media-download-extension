# Media Download Extension

A personal Chrome extension that downloads the current page, a link or a video with [yt-dlp](https://github.com/yt-dlp/yt-dlp).

## How it works

A Chrome extension can't run programs itself, so it talks to a small helper through Chrome's [native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging):

```
toolbar click / right-click  →  extension (background.js)
                                   │  connectNative("local.ytdlp_bridge"), {url}
                                   ▼
                                Chrome finds host\local.ytdlp_bridge.json via the registry
                                   │  runs host\host.bat → host\host.py
                                   ▼
                                host.py starts yt-dlp (hidden), writes its output to a log,
                                and sends progress back to the extension until it finishes
```

The download keeps going if you close Chrome. You just won't get the progress or the notification.

## Setup

You need Chrome, plus Python, yt-dlp and ffmpeg on `PATH`. yt-dlp uses ffmpeg to merge video and audio.

1. Open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, and pick the `extension` folder.
   The ID should be `jfgdgkkabcdeanjhomljlcnhclpifgbm`. It's fixed by the `key` in `manifest.json`.
2. Register the helper (writes one registry key under your user, no admin needed):
   ```powershell
   powershell -ExecutionPolicy Bypass -File host\install.ps1
   ```
   Run it again if you move the repo folder.

## Use

- **Toolbar button:** downloads the current tab to your download folder.
- **Right-click → Download with yt-dlp ▸**
  - **Download:** saves to your download folder.
  - **Download to…:** asks for a folder for just this download. The dialog opens in the folder you picked last time.

  Both work on a link (the link is downloaded) or a video or audio element (that file). Anywhere else on the page, they download the page.
- **Options** (right-click the toolbar icon → Options): choose the default download folder, or go back to Downloads.
- **Keyboard shortcuts:** "Download this page" and "Download to…" exist but have no keys assigned. Set them at `chrome://extensions/shortcuts`.
- **Badge:** shows `42%` for one download, or the number of downloads running. Hover for titles.
- **Notification when done:** click it to show the file in Explorer. If the download failed, clicking it opens the log.

Defaults the helper adds: `--no-playlist`, so a watch URL with `&list=` gets only that video.

## Where things go

| What | Where |
| --- | --- |
| Downloads | The folder from Options (default: your Downloads folder), or the one picked with **Download to…**. Passed to yt-dlp as `-P`, so it beats a `-P` in your yt-dlp config. An absolute `-o` there still wins. |
| yt-dlp settings | yt-dlp's own config file, e.g. `%APPDATA%\yt-dlp\config.txt` (format, filename template, …) |
| One log per download | `%LOCALAPPDATA%\yt-dlp-bridge\logs\` (newest 100 kept) |
| Helper's own log | `%LOCALAPPDATA%\yt-dlp-bridge\host.log` |

## Troubleshooting

- **"The yt-dlp helper is not installed"**: run `host\install.ps1`.
- **"Access to the specified native messaging host is forbidden"**: the extension ID doesn't match `allowed_origins` in `host\local.ytdlp_bridge.json`.
- Other errors from Chrome show up in the extension's service worker console. Go to `chrome://extensions` and click **service worker** under the extension.
- `host.py` must never print to stdout, because stdout is Chrome's message channel. Use `log()`, which writes to `host.log`.

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File host\uninstall.ps1
```

Then remove the extension in `chrome://extensions`. Logs stay in `%LOCALAPPDATA%\yt-dlp-bridge` until you delete them.
