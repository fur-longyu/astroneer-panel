# Enable IPv6 in the local Astroneer game client.
# Only needed for "direct" IPv6 mode; AstroBridge does not need this.
$ErrorActionPreference = 'Stop'

$path = Join-Path $env:LOCALAPPDATA 'Astro\Saved\Config\WindowsNoEditor\Engine.ini'
$dir = Split-Path -Parent $path
if (-not (Test-Path -LiteralPath $dir)) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}
if (-not (Test-Path -LiteralPath $path)) {
    New-Item -ItemType File -Path $path -Force | Out-Null
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = "$path.bak-$stamp"
Copy-Item -LiteralPath $path -Destination $backup -Force

$raw = [System.IO.File]::ReadAllText($path)
$lines = New-Object System.Collections.Generic.List[string]
if ($raw.Length -gt 0) {
    foreach ($line in ($raw -split "`r?`n")) {
        if ($line -match '^\s*net\.DisableIPv6\s*=') { continue }
        $lines.Add($line)
    }
    while ($lines.Count -gt 0 -and $lines[$lines.Count - 1] -eq '') {
        $lines.RemoveAt($lines.Count - 1)
    }
}

$sectionIndex = -1
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^\s*\[SystemSettings\]\s*$') {
        $sectionIndex = $i
        break
    }
}

if ($sectionIndex -lt 0) {
    if ($lines.Count -gt 0) { $lines.Add('') }
    $lines.Add('[SystemSettings]')
    $lines.Add('net.DisableIPv6=0')
} else {
    $insertAt = $sectionIndex + 1
    # Keep section keys together, inserting after the header is sufficient and
    # later duplicate keys were removed above.
    $lines.Insert($insertAt, 'net.DisableIPv6=0')
}

[System.IO.File]::WriteAllLines(
    $path,
    $lines.ToArray(),
    (New-Object System.Text.UTF8Encoding($false))
)

Write-Host ''
Write-Host '已为 Astroneer 客户端开启 IPv6：'
Write-Host "  配置：$path"
Write-Host "  备份：$backup"
Write-Host '请重新启动 Astroneer 后生效。'
Write-Host ''
