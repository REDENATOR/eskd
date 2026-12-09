$ErrorActionPreference = "Stop"
$ProjectDir = $PSScriptRoot
$ZipPath = Join-Path $ProjectDir "eskd_app_portable.zip"

if (Test-Path $ZipPath) {
    Remove-Item -Force $ZipPath
}

$Files = @(
    "app.py",
    "main.py",
    "gost.py",
    "learning.py",
    "requirements.txt",
    "start.bat",
    "bootstrap.ps1",
    "start.sh",
    "README.md",
    ".gitignore",
    ".gitattributes"
) | ForEach-Object { Join-Path $ProjectDir $_ }

Compress-Archive -Path $Files -DestinationPath $ZipPath -CompressionLevel Optimal
Write-Host "Собран архив: $ZipPath ($((Get-Item $ZipPath).Length) байт)" -ForegroundColor Green
