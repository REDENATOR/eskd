$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding  = [System.Text.Encoding]::UTF8

Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class Win32WindowHelper {
    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool BringWindowToTop(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

    public static readonly IntPtr HWND_TOPMOST   = new IntPtr(-1);
    public static readonly IntPtr HWND_NOTOPMOST = new IntPtr(-2);
    public const uint SWP_NOMOVE   = 0x0002;
    public const uint SWP_NOSIZE   = 0x0001;
    public const uint SWP_SHOWWINDOW = 0x0040;
    public const int SW_RESTORE    = 9;

    public static void FocusWindow(IntPtr hWnd) {
        if (hWnd == IntPtr.Zero) return;
        ShowWindow(hWnd, SW_RESTORE);
        SetWindowPos(hWnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
        SetWindowPos(hWnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
        BringWindowToTop(hWnd);
        SetForegroundWindow(hWnd);
    }
}
"@

try {
$ProjectDir = $PSScriptRoot
$ModelName  = "qwen3-vl:4b-instruct"
$VenvDir    = Join-Path $ProjectDir "venv"
$ReqFile    = Join-Path $ProjectDir "requirements.txt"
$AppFile    = Join-Path $ProjectDir "app.py"

Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "  ЕСКД ИИ-Агент — автоматическая настройка и запуск " -ForegroundColor Cyan
Write-Host "====================================================" -ForegroundColor Cyan
Write-Host ""

function Refresh-SessionPath {
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath    = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path    = "$machinePath;$userPath"
}

function Test-ValidPython($ExePath, $ExtraArgs = @()) {
    try {
        $ver = & $ExePath @ExtraArgs -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -match '^(\d+)\.(\d+)$') {
            $major = [int]$Matches[1]
            $minor = [int]$Matches[2]
            if ($major -ge 3 -and $minor -ge 10) {
                return $true
            }
        }
    } catch {}
    return $false
}

function Find-Python {
    # 1. Проверяем py launcher
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd -and (Test-ValidPython $pyCmd.Source @("-3"))) {
        $realExe = & $pyCmd.Source -3 -c "import sys; print(sys.executable)" 2>$null
        if ($realExe -and (Test-Path $realExe)) { return $realExe.Trim() }
    }

    # 2. Проверяем python / python3 в PATH
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike "*WindowsApps*" -and (Test-ValidPython $cmd.Source)) {
            return $cmd.Source
        }
    }

    # 3. Проверяем стандартные папки установки Python
    $searchDirs = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python"),
        (Join-Path $env:ProgramFiles "Python*")
    )
    foreach ($pattern in $searchDirs) {
        $candidates = Get-ChildItem -Path $pattern -Filter "python.exe" -Recurse -Depth 2 -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending
        foreach ($c in $candidates) {
            if (Test-ValidPython $c.FullName) { return $c.FullName }
        }
    }

    # 4. Проверяем реестр PythonCore
    foreach ($regRoot in @("HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore")) {
        if (Test-Path $regRoot) {
            $vers = Get-ChildItem $regRoot -ErrorAction SilentlyContinue | Sort-Object PSChildName -Descending
            foreach ($v in $vers) {
                $installKey = Join-Path $v.PSPath "InstallPath"
                if (Test-Path $installKey) {
                    $exe = (Get-ItemProperty $installKey -ErrorAction SilentlyContinue).ExecutablePath
                    if (-not $exe) {
                        $dir = (Get-ItemProperty $installKey -ErrorAction SilentlyContinue).'(default)'
                        if ($dir) { $exe = Join-Path $dir "python.exe" }
                    }
                    if ($exe -and (Test-Path $exe) -and (Test-ValidPython $exe)) { return $exe }
                }
            }
        }
    }
    return $null
}

function Find-Ollama {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd -and (Test-Path $cmd.Source)) { return $cmd.Source }

    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"),
        (Join-Path $env:ProgramFiles "Ollama\ollama.exe")
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { return $p }
    }

    # Проверяем путь установки из реестра (если пользователь выбрал другой диск/папку)
    $uninstallPaths = @(
        "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    foreach ($uPath in $uninstallPaths) {
        $items = Get-ItemProperty $uPath -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like "*Ollama*" }
        foreach ($item in $items) {
            if ($item.InstallLocation) {
                $exe = Join-Path $item.InstallLocation "ollama.exe"
                if (Test-Path $exe) { return $exe }
            }
        }
    }
    return $null
}

function Download-File($Url, $OutFile) {
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        & curl.exe -fL --progress-bar -o $OutFile $Url
        if ($LASTEXITCODE -eq 0 -and (Test-Path $OutFile)) { return }
    }
    $prev = $ProgressPreference
    $ProgressPreference = "SilentlyContinue"
    try {
        Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing
    } finally {
        $ProgressPreference = $prev
    }
}

function Test-OllamaServer {
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -Method Get -TimeoutSec 2
        return $resp
    } catch {
        return $null
    }
}

function Bring-InstallerToFront($ProcessNamePattern) {
    $procs = Get-Process -ErrorAction SilentlyContinue | Where-Object {
        ($_.ProcessName -like $ProcessNamePattern) -and ($_.MainWindowHandle -ne [IntPtr]::Zero)
    }
    foreach ($p in $procs) {
        [Win32WindowHelper]::FocusWindow($p.MainWindowHandle)
        return $true
    }
    return $false
}

# --- ШАГ 1: Python ---
Write-Host "[1/5] Проверка Python..." -ForegroundColor Yellow
$PythonExe = Find-Python
if (-not $PythonExe) {
    Write-Host "  Python 3.10+ не найден. Устанавливаю Python 3.12 автоматически..." -ForegroundColor Cyan
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    $installedViaWinget = $false
    if ($winget) {
        try {
            & winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -eq 0) { $installedViaWinget = $true }
        } catch {}
    }

    if (-not $installedViaWinget) {
        $pyInstaller = Join-Path $env:TEMP "python-3.12.9-amd64.exe"
        Write-Host "  Скачиваю установщик Python 3.12.9 с python.org..." -ForegroundColor Cyan
        Download-File "https://www.python.org/ftp/python/3.12.9/python-3.12.9-amd64.exe" $pyInstaller
        Write-Host "  Устанавливаю Python (подождите)..." -ForegroundColor Cyan
        $proc = Start-Process -FilePath $pyInstaller -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0" -Wait -PassThru
        if ($proc.ExitCode -ne 0) {
            throw "Не удалось установить Python (код $($proc.ExitCode)). Установите Python 3.12 вручную с https://www.python.org/downloads/"
        }
    }

    Write-Host "  Ожидаю завершения регистрации Python в системе..." -ForegroundColor Cyan
    for ($i = 0; $i -lt 30; $i++) {
        Refresh-SessionPath
        $PythonExe = Find-Python
        if ($PythonExe) { break }
        Start-Sleep -Seconds 2
    }
    if (-not $PythonExe) {
        throw "Python не удалось обнаружить после установки. Проверьте установку Python 3.12."
    }
}
Write-Host "  OK: $PythonExe" -ForegroundColor Green

# --- ШАГ 2: Ollama ---
Write-Host "[2/5] Проверка Ollama..." -ForegroundColor Yellow
$OllamaExe = Find-Ollama
if (-not $OllamaExe) {
    Write-Host "  Ollama не найдена. Скачиваю установщик Ollama..." -ForegroundColor Cyan
    $ollamaInstaller = Join-Path $env:TEMP "OllamaSetup.exe"
    Download-File "https://ollama.com/download/OllamaSetup.exe" $ollamaInstaller

    Write-Host "  Запускаю установщик Ollama — завершите установку в открывшемся окне..." -ForegroundColor Cyan
    $installerProc = Start-Process -FilePath $ollamaInstaller -PassThru

    $focusedOnce = $false
    $waitAfterExit = 0
    while ($true) {
        Start-Sleep -Seconds 1

        # Выводим окно установщика Ollama на передний план, как только оно появится
        if (-not $focusedOnce) {
            if ($installerProc -and -not $installerProc.HasExited) {
                $installerProc.Refresh()
                if ($installerProc.MainWindowHandle -ne [IntPtr]::Zero) {
                    [Win32WindowHelper]::FocusWindow($installerProc.MainWindowHandle)
                    $focusedOnce = $true
                }
            }
            if (-not $focusedOnce) {
                if (Bring-InstallerToFront "OllamaSetup*") {
                    $focusedOnce = $true
                }
            }
        }

        # На лету перепроверяем, установилась ли уже Ollama
        Refresh-SessionPath
        $OllamaExe = Find-Ollama
        $installerStillRunning = ($installerProc -and -not $installerProc.HasExited) -or
            [bool](Get-Process -Name "OllamaSetup*" -ErrorAction SilentlyContinue)

        if ($OllamaExe -and -not $installerStillRunning) {
            break
        }

        if (-not $installerStillRunning) {
            $waitAfterExit++
            if ($waitAfterExit -ge 15) {
                if ($OllamaExe) { break }
                throw "Окно установки Ollama закрылось, но Ollama не найдена. Завершите установку Ollama и попробуйте снова."
            }
        }
    }
}
Write-Host "  OK: $OllamaExe" -ForegroundColor Green

# --- ШАГ 3: Запуск сервера Ollama и загрузка модели ---
Write-Host "[3/5] Проверка сервера Ollama и модели $ModelName..." -ForegroundColor Yellow
$tags = Test-OllamaServer
if (-not $tags) {
    Write-Host "  Запускаю сервер Ollama в фоне..." -ForegroundColor Cyan
    Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 45; $i++) {
        Start-Sleep -Seconds 1
        $tags = Test-OllamaServer
        if ($tags) { break }
    }
    if (-not $tags) {
        throw "Не удалось дождаться запуска сервера Ollama (127.0.0.1:11434)."
    }
}

$hasModel = $false
if ($tags.models) {
    foreach ($m in $tags.models) {
        if ($m.name -eq $ModelName -or $m.model -eq $ModelName) {
            $hasModel = $true
            break
        }
    }
}

if (-not $hasModel) {
    Write-Host "  Скачиваю модель $ModelName (это займёт несколько минут при первом запуске)..." -ForegroundColor Cyan
    & $OllamaExe pull $ModelName
    if ($LASTEXITCODE -ne 0) {
        throw "Ошибка при загрузке модели $ModelName. Проверьте подключение к интернету."
    }
}
Write-Host "  OK: модель $ModelName готова." -ForegroundColor Green

# --- ШАГ 4: Виртуальное окружение и зависимости Python ---
Write-Host "[4/5] Проверка виртуального окружения и библиотек Python..." -ForegroundColor Yellow
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$venvWorks  = (Test-Path $VenvPython) -and (Test-ValidPython $VenvPython)

if (-not $venvWorks) {
    if (Test-Path $VenvDir) {
        Write-Host "  Пересоздаю виртуальное окружение (перенесено с другого ПК)..." -ForegroundColor Cyan
        Remove-Item -Recurse -Force $VenvDir
    } else {
        Write-Host "  Создаю виртуальное окружение Python..." -ForegroundColor Cyan
    }
    & $PythonExe -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось создать виртуальное окружение Python."
    }
}

$reqHashFile = Join-Path $VenvDir ".deps_hash"
$currentHash = (Get-FileHash -Path $ReqFile -Algorithm SHA256).Hash
$savedHash   = if (Test-Path $reqHashFile) { (Get-Content $reqHashFile -Raw).Trim() } else { "" }

$importsOk = $false
if ($currentHash -eq $savedHash) {
    & $VenvPython -c "import gradio, ollama, pandas, openpyxl, PIL, pydantic" 2>$null
    if ($LASTEXITCODE -eq 0) { $importsOk = $true }
}

if (-not $importsOk) {
    Write-Host "  Устанавливаю зависимости из requirements.txt..." -ForegroundColor Cyan
    & $VenvPython -m pip install --upgrade pip --quiet
    & $VenvPython -m pip install -r $ReqFile
    if ($LASTEXITCODE -ne 0) {
        throw "Ошибка при установке Python-зависимостей."
    }
    Set-Content -Path $reqHashFile -Value $currentHash -NoNewline
}
Write-Host "  OK: все библиотеки установлены." -ForegroundColor Green

# --- ШАГ 5: Запуск приложения ---
Write-Host "[5/5] Запускаю ЕСКД ИИ-Агент..." -ForegroundColor Yellow
Write-Host "Браузер откроется автоматически. Для остановки закройте это окно или нажмите Ctrl+C." -ForegroundColor Cyan
Write-Host ""
& $VenvPython $AppFile
exit $LASTEXITCODE
} catch {
    Write-Host ""
    Write-Host "ОШИБКА: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host ""
    Read-Host "Нажмите Enter для выхода"
    exit 1
}
