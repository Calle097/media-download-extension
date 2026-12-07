# Registers the yt-dlp helper with Chrome for the current Windows user (no admin needed).
# Run it again if you move the repo folder. Undo with uninstall.ps1.
$ErrorActionPreference = 'Stop'

$name = 'local.ytdlp_bridge'
$manifest = Join-Path $PSScriptRoot "$name.json"
$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$name"

New-Item -Path $key -Force | Out-Null
Set-Item -Path $key -Value $manifest
Write-Host "Registered $name -> $manifest"
Write-Host 'The extension''s Options page (Setup) shows whether Python, yt-dlp and ffmpeg are found.'
