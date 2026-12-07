# Unregisters the yt-dlp helper from Chrome. Logs in %LOCALAPPDATA%\yt-dlp-bridge are left alone.
$ErrorActionPreference = 'Stop'
$key = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts\local.ytdlp_bridge'

if (Test-Path $key) {
    Remove-Item -Path $key -Recurse
    Write-Host 'Removed local.ytdlp_bridge'
} else {
    Write-Host 'local.ytdlp_bridge was not registered'
}
