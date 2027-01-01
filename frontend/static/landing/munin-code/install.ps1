# Munin Code installer for Windows (Windows PowerShell 5.1 and PowerShell 7).
# Munin Code is Qwen Code (Apache-2.0, https://github.com/QwenLM/qwen-code),
# unmodified, configured for {{$name := env "MUNIN_PRODUCT_NAME" | trim | default "Munin"}}{{$name}}.
#
# Usage (the command from {{$name}} > Settings > Munin Code):
#   powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((irm https://muninai.org/munin-code/install.ps1))) -Code CODE"
#
# Installs into %USERPROFILE%\.munin-code and adds its bin folder to your user
# PATH. No admin rights needed.
# Env for testing: MUNIN_CODE_BASE (default https://muninai.org),
# MUNIN_CODE_API (default: the api. host of MUNIN_CODE_BASE),
# MUNIN_CODE_PLATFORM (skip the Windows check, for tests only).
param([string]$Code)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch { }

function Say([string]$Msg) { Write-Host $Msg }
function Fail([string]$Msg) {
    Write-Host ''
    Write-Host "Munin Code install failed: $Msg" -ForegroundColor Red
    exit 1
}

$Code = ([string]$Code).Trim().ToUpperInvariant()
if (-not $Code) { Fail 'No install code given. Copy the full install command from {{$name}} > Settings > Munin Code.' }
if ($Code -notmatch '^[A-Z0-9-]+$') {
    Fail "The install code '$Code' does not look right. Copy the full install command from {{$name}} > Settings > Munin Code."
}

# Platform
$IsWin = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
$Platform = $env:MUNIN_CODE_PLATFORM
if (-not $Platform) {
    if (-not $IsWin) { Fail 'This installer is for Windows. On Linux use install.sh from {{$name}} > Settings > Munin Code.' }
    $arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    switch ($arch) {
        'AMD64' { $Platform = 'win-x64' }
        'ARM64' { Fail 'Windows on ARM is not supported yet. Munin Code runs on 64-bit Intel/AMD Windows.' }
        default { Fail "This processor type ($arch) is not supported. Munin Code runs on 64-bit Windows." }
    }
}

$Base = $env:MUNIN_CODE_BASE
if (-not $Base) { $Base = 'https://muninai.org' }
$Base = $Base.TrimEnd('/')
$Api = $env:MUNIN_CODE_API
if ($Api) { $Api = $Api.TrimEnd('/') } else {
    $u = [Uri]$Base
    $Api = "$($u.Scheme)://api.$($u.Authority)"
}

$UserHome = [Environment]::GetFolderPath('UserProfile')
if (-not $UserHome) { Fail 'Your user profile folder was not found.' }
$Root = Join-Path $UserHome '.munin-code'
$BinDir = Join-Path $Root 'bin'
$LauncherDir = Join-Path $Root 'launcher'

$HostName = ($env:COMPUTERNAME, [Environment]::MachineName | Where-Object { $_ } | Select-Object -First 1)
$HostName = ([string]$HostName -replace '[^A-Za-z0-9._-]', '')
if ($HostName.Length -gt 40) { $HostName = $HostName.Substring(0, 40) }
if (-not $HostName) { $HostName = 'windows' }

New-Item -ItemType Directory -Force -Path $Root, $BinDir, $LauncherDir | Out-Null

# Redeem the code for this computer's own API key.
Say "Connecting this computer ($HostName) to {{$name}}..."
$body = @{ code = $Code; hostname = $HostName; platform = $Platform } | ConvertTo-Json -Compress
try {
    $resp = Invoke-RestMethod -Method Post -Uri "$Api/munin-code/redeem" -ContentType 'application/json' `
        -Body $body -UseBasicParsing -TimeoutSec 60
} catch {
    $status = 0
    if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
    $detail = $null
    if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
        try { $detail = ($_.ErrorDetails.Message | ConvertFrom-Json).error } catch { }
    }
    if ($status -eq 0) {
        Fail "Could not reach $Api. Check your internet connection (and proxy settings) and try again."
    }
    if ($status -eq 400 -and $detail -and $detail.code -ne 'invalid_code' -and $detail.message) {
        Fail ([string]$detail.message)
    }
    if ($status -eq 400 -or $status -eq 404 -or $status -eq 410) {
        Fail 'This install code is not valid any more. Codes work once and expire after 15 minutes. Get a new install command in {{$name}} > Settings > Munin Code.'
    }
    if ($status -eq 429) { Fail 'Too many attempts from this network. Please wait 10 minutes and try again.' }
    Fail "The {{$name}} server answered with an error (HTTP $status). Please try again in a few minutes."
}

$key = [string]$resp.api_key
if ($key -notmatch '^sk-[A-Za-z0-9_-]+$') {
    Fail 'The {{$name}} server sent an unexpected answer. Please try again in a few minutes.'
}
$keyName = ([string]$resp.key_name) -replace '[^A-Za-z0-9 ()._-]', ''
if (-not $keyName) { $keyName = "Munin Code ($HostName)" }
$keyPath = Join-Path $Root 'key'
[IO.File]::WriteAllText("$keyPath.tmp", $key, [Text.Encoding]::ASCII)
Move-Item -LiteralPath "$keyPath.tmp" -Destination $keyPath -Force
$key = $null
$resp = $null
Say "This computer has its own API key: $keyName"

# Launcher files.
$ps1 = Join-Path $LauncherDir 'munin-code.ps1'
$cmdFile = Join-Path $BinDir 'munin-code.cmd'
try {
    $tmpPs1 = "$ps1.download"
    Invoke-WebRequest -Uri "$Base/munin-code/munin-code.ps1" -OutFile $tmpPs1 -UseBasicParsing -TimeoutSec 60
    $cmdText = (Invoke-WebRequest -Uri "$Base/munin-code/munin-code.cmd" -UseBasicParsing -TimeoutSec 60).Content
} catch {
    Fail "Could not download the munin-code command from $Base. Check your internet connection and try again."
}
if ($cmdText -is [byte[]]) { $cmdText = [Text.Encoding]::ASCII.GetString($cmdText) }
if ((Get-Content -LiteralPath $tmpPs1 -TotalCount 1) -ne '# munin-code-launcher' -or $cmdText -notmatch 'rem munin-code-launcher') {
    Fail "The munin-code command from $Base looks wrong. Please try again later."
}
Move-Item -LiteralPath $tmpPs1 -Destination $ps1 -Force
# cmd.exe needs CRLF line ends and no byte order mark.
$cmdText = ($cmdText -replace "`r`n", "`n") -replace "`n", "`r`n"
[IO.File]::WriteAllText($cmdFile, $cmdText, [Text.Encoding]::ASCII)
try {
    Invoke-WebRequest -Uri "$Base/munin-code/README.txt" -OutFile (Join-Path $Root 'README.txt') -UseBasicParsing -TimeoutSec 60
} catch { }

# Download, check and unpack Qwen Code (done by the launcher, shared with updates).
$psExe = (Get-Process -Id $PID).Path
$env:MUNIN_CODE_BASE = $Base
& $psExe -NoProfile -ExecutionPolicy Bypass -File $ps1 __install $Platform $keyName
if ($LASTEXITCODE -ne 0) {
    Fail "See the message above. Your API key is saved: run 'munin-code update' in a new terminal to finish the install."
}
$version = ''
try { $version = [string]((Get-Content -LiteralPath (Join-Path $Root 'state.json') -Raw | ConvertFrom-Json).version) } catch { }

# Put bin on the user PATH (no admin needed).
$pathChanged = $false
if ($IsWin) {
    $regKey = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try {
        $old = [string]$regKey.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $parts = @($old -split ';' | Where-Object { $_ })
        $present = $parts | Where-Object { $_.TrimEnd('\') -ieq $BinDir.TrimEnd('\') }
        if (-not $present) {
            $new = (@($parts) + $BinDir) -join ';'
            $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
            $regKey.SetValue('Path', $new, $kind)
            # Tell Windows the environment changed so new terminals see it.
            [Environment]::SetEnvironmentVariable('MUNIN_CODE_PATH_REFRESH', '1', 'User')
            [Environment]::SetEnvironmentVariable('MUNIN_CODE_PATH_REFRESH', $null, 'User')
            $pathChanged = $true
        }
    } finally { $regKey.Close() }
}

Say ''
Say "Munin Code $version is installed."
Say ''
if ($pathChanged) {
    Say 'Open a NEW terminal window (PowerShell or Command Prompt) so it finds the'
    Say 'munin-code command. Then, in your project folder:'
} else {
    Say 'To start, open a terminal in your project folder and run:'
}
Say ''
Say '    cd path\to\your\project'
Say '    munin-code'
Say ''
Say 'Other commands: munin-code update, munin-code version, munin-code uninstall'
Say 'Munin Code is Qwen Code (Apache-2.0), unmodified, configured for {{$name}}.'
