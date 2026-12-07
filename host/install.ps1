# Registers the yt-dlp helper with Chrome for the current Windows user (no admin needed).
# Run it again if you move the repo folder. Undo with uninstall.ps1.
$ErrorActionPreference = 'Stop'

$name = 'local.ytdlp_bridge'
$manifest = Join-Path $PSScriptRoot "$name.json"
$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$name"

New-Item -Path $key -Force | Out-Null
Set-Item -Path $key -Value $manifest
Write-Host "Registered $name -> $manifest"

foreach ($tool in 'python', 'yt-dlp', 'ffmpeg') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        Write-Warning "$tool was not found on PATH. The helper needs it."
    }
}
