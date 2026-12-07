# Tests

These live on the `tests` branch, which is `main` plus this folder. To bring in newer code, run `git merge main` while on this branch.

## Running them

You need everything from the main README's [Requirements](../README.md#requirements), plus:
- the helper registered from this repo (`host\install.ps1`);
- [Node.js](https://nodejs.org/), with `npm install` run once in this folder. That installs puppeteer-core, which drives Chrome.

Then, from the repo root:

```powershell
python tests\run.py
```

It takes about four minutes and ends with a summary. Set `CHROME_PATH` if Chrome isn't in `C:\Program Files\Google\Chrome\Application\`.

## What a run does to your PC

- It makes a sample video with ffmpeg: a test pattern plus a tone. Nothing is downloaded from the internet.
- It serves that video from a local server on `127.0.0.1:8765`.
- It starts a headless Chrome with a throwaway profile. Your own Chrome and its settings aren't touched.
- For the length of the run, it adds a small hook to `host/host.py`: the folder dialog takes its answer from a file instead of opening. The hook is always removed, even after a failure or Ctrl+C. If the run is killed outright, restore the file with `git checkout host/host.py`. The next run refuses to start until you do.
- At the end, it deletes its downloads (in `tests\.work`) and its own logs from `%LOCALAPPDATA%\yt-dlp-bridge\logs`. Your other logs stay.

## The suites

| File | Checks |
| --- | --- |
| `test_security.py` | The helper's defences from the README's Security section, by attacking `host.py` directly: `.cmd` wrappers, command injection, planted `yt-dlp.conf`, faked output, network paths, malformed messages |
| `test_cancel.py` | Cancel: yt-dlp really stops, partial files are removed (and nothing else), no leftovers in `%TEMP%` |
| `e2e.js` | The whole extension in Chrome: toolbar, right-click menu, **Download to…**, Options, setup check, badge, tooltip, panel, cancel, double starts, closing Chrome mid-download, missing yt-dlp or ffmpeg |
