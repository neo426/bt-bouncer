# BT Bouncer & iFi GO blu Studio — Windows 10/11 Hub Setup Script
# Run in PowerShell (Run as Administrator to open LAN firewall & link Equalizer APO).

param(
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"

Write-Host "==> Checking Python 3..." -ForegroundColor Cyan
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "Python 3 not found. Install it with: winget install Python.Python.3.12" -ForegroundColor Red
    exit 1
}
python --version

Write-Host "==> Checking ffmpeg (optional, for FLAC/MP3/ALAC Fake FLAC analysis)..." -ForegroundColor Cyan
if (Get-Command ffmpeg -ErrorAction SilentlyContinue) {
    Write-Host "  [ok] ffmpeg found." -ForegroundColor Green
} else {
    Write-Host "  [optional] ffmpeg not found. Install with: winget install Gyan.FFmpeg" -ForegroundColor Yellow
}

Write-Host "==> Checking Equalizer APO (for live system-wide Parametric EQ & Sound Enhancements)..." -ForegroundColor Cyan
$apoDir = "C:\Program Files\EqualizerAPO\config"
if (Test-Path $apoDir) {
    $conf = Join-Path $apoDir "config.txt"
    $inc = "Include: bt-bouncer-dsp.txt"
    if (Test-Path $conf) {
        $text = Get-Content $conf -Raw
        if ($text -notmatch [regex]::Escape($inc)) {
            Add-Content -Path $conf -Value "`n$inc"
            Write-Host "  [ok] Linked bt-bouncer-dsp.txt inside Equalizer APO config.txt" -ForegroundColor Green
        } else {
            Write-Host "  [ok] Equalizer APO already linked." -ForegroundColor Green
        }
    } else {
        Set-Content -Path $conf -Value $inc
        Write-Host "  [ok] Created Equalizer APO config.txt with BT Bouncer include." -ForegroundColor Green
    }
} else {
    Write-Host "  [optional] Equalizer APO not found at $apoDir." -ForegroundColor Yellow
    Write-Host "  Install Equalizer APO from https://sourceforge.net/projects/equalizerapo/ and enable it on your iFi GO blu output." -ForegroundColor Yellow
}

Write-Host "==> Opening Windows Firewall for local Wi-Fi remote on TCP port $Port..." -ForegroundColor Cyan
try {
    $ruleName = "BT Bouncer iFi Studio ($Port)"
    if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Profile Private -Action Allow | Out-Null
        Write-Host "  [ok] Allowed Private Wi-Fi traffic on port $Port." -ForegroundColor Green
    } else {
        Write-Host "  [ok] Firewall rule already exists." -ForegroundColor Green
    }
} catch {
    Write-Host "  [note] Run PowerShell as Administrator to add the Windows Firewall rule for port $Port." -ForegroundColor Yellow
}

Write-Host "`nDone! Launch the app anytime with: .\launch-windows.bat" -ForegroundColor Green
