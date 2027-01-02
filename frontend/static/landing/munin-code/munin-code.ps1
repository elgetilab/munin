# munin-code-launcher
# Munin Code launcher helper for Windows. Munin Code is Qwen Code (Apache-2.0,
# https://github.com/QwenLM/qwen-code), unmodified, configured for {{$name := env "MUNIN_PRODUCT_NAME" | trim | default "Munin"}}{{$name}}.
# Installed as %USERPROFILE%\.munin-code\launcher\munin-code.ps1 and called by
# bin\munin-code.cmd. Works on Windows PowerShell 5.1 and PowerShell 7.
# This file begins with a byte order mark. Without it 5.1 does not read it as UTF-8,
# and letters of the name can turn into quotes.
#
#   update [--force]   install the newest approved version now
#   version            show the installed version
#   uninstall [--yes]  remove Munin Code from this computer
#   __check            daily update check (from munin-code.cmd)
#   __install P NAME   first install (from install.ps1)
#
# Env: MUNIN_CODE_BASE overrides the server, MUNIN_CODE_NO_UPDATE_CHECK=1
# skips the daily check, MUNIN_CODE_NODE is a test hook for the node binary.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch { }

$LauncherVersion = 1
$UserHome = [Environment]::GetFolderPath('UserProfile')
$Root = Join-Path $UserHome '.munin-code'
$StatePath = Join-Path $Root 'state.json'
$BinDir = Join-Path $Root 'bin'
$IsWin = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT

function Say([string]$Msg) { Write-Host $Msg }
function Fail([string]$Msg) {
    [Console]::Error.WriteLine("munin-code: $Msg")
    exit 1
}

function Write-Text([string]$Path, [string]$Text) {
    $tmp = "$Path.tmp"
    [IO.File]::WriteAllText($tmp, $Text, (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}

function Get-State {
    $s = [ordered]@{ version = ''; platform = 'win-x64'; base = ''; key_name = ''; last_check = 0 }
    if (Test-Path -LiteralPath $StatePath) {
        try {
            $j = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json
            foreach ($k in @('version', 'platform', 'base', 'key_name', 'last_check')) {
                if ($null -ne $j.$k) { $s[$k] = $j.$k }
            }
        } catch { }
    }
    return $s
}

function Save-State($s) {
    New-Item -ItemType Directory -Force -Path $Root | Out-Null
    $s['launcher'] = $LauncherVersion
    Write-Text $StatePath (($s | ConvertTo-Json) + "`n")
    # Plain copies for munin-code.cmd, which cannot read JSON.
    if ($s['version']) {
        [IO.File]::WriteAllText((Join-Path $Root 'current'), [string]$s['version'], [Text.Encoding]::ASCII)
    }
}

function Get-Base($s) {
    $b = $env:MUNIN_CODE_BASE
    if (-not $b) { $b = $s['base'] }
    if (-not $b) { $b = 'https://muninai.org' }
    return $b.TrimEnd('/')
}

function Get-Now { [int64](([DateTime]::UtcNow - [DateTime]'1970-01-01').TotalSeconds) }

function New-TempDir {
    $t = Join-Path (Join-Path $Root 'tmp') ("run-" + $PID)
    if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $t | Out-Null
    return $t
}

function Get-Web([string]$Url, [string]$OutFile, [int]$TimeoutSec = 120) {
    Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -TimeoutSec $TimeoutSec
}

function Get-NodeExe([string]$App) {
    if ($env:MUNIN_CODE_NODE) { return $env:MUNIN_CODE_NODE }
    return (Join-Path $App 'qwen-code\node\node.exe')
}

# Merge the canonical settings into the user's settings.json (ours win, their
# other choices such as the theme stay). Done by the bundled node so the JSON
# is written exactly like on Linux.
function Update-Settings([string]$Node, [string]$Tmp, $s) {
    $base = Get-Base $s
    $canon = Join-Path $Tmp 'settings.json'
    try { Get-Web "$base/munin-code/settings.json" $canon 60 } catch {
        [Console]::Error.WriteLine("munin-code: Could not download the {{$name}} settings from $base.")
        return $false
    }
    $homeDir = Join-Path $Root 'home'
    New-Item -ItemType Directory -Force -Path $homeDir | Out-Null
    $target = Join-Path $homeDir 'settings.json'
    if (Test-Path -LiteralPath $target) { Copy-Item -LiteralPath $target -Destination "$target.bak" -Force }
    $js = @'
const fs = require("fs");
const [cur, canon, out] = process.argv.slice(2);
const c = JSON.parse(fs.readFileSync(canon, "utf8").replace(/^\uFEFF/, ""));
if (!c || typeof c !== "object" || !c.modelProviders) throw new Error("bad settings");
let u = {};
try { u = JSON.parse(fs.readFileSync(cur, "utf8").replace(/^\uFEFF/, "")); } catch (e) { u = {}; }
const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
const merge = (a, b) => {
  if (!isObj(a) || !isObj(b)) return b;
  const r = { ...a };
  for (const k of Object.keys(b)) r[k] = merge(a[k], b[k]);
  return r;
};
fs.writeFileSync(out, JSON.stringify(merge(u, c), null, 2) + "\n");
'@
    $jsPath = Join-Path $Tmp 'merge.js'
    [IO.File]::WriteAllText($jsPath, $js, (New-Object Text.UTF8Encoding($false)))
    $out = "$target.new"
    try {
        & $Node $jsPath $target $canon $out 2>$null
        $ok = ($LASTEXITCODE -eq 0) -and (Test-Path -LiteralPath $out)
    } catch { $ok = $false }
    if (-not $ok) {
        [Console]::Error.WriteLine('munin-code: The {{$name}} settings could not be applied.')
        return $false
    }
    Move-Item -LiteralPath $out -Destination $target -Force
    return $true
}

function Update-Launcher([string]$Tmp, $s) {
    $base = Get-Base $s
    $f = Join-Path $Tmp 'launcher.ps1'
    try { Get-Web "$base/munin-code/munin-code.ps1" $f 60 } catch { return }
    $first = Get-Content -LiteralPath $f -TotalCount 1
    if ($first -eq '# munin-code-launcher') {
        $dest = Join-Path (Join-Path $Root 'launcher') 'munin-code.ps1'
        Copy-Item -LiteralPath $f -Destination "$dest.new" -Force
        Move-Item -LiteralPath "$dest.new" -Destination $dest -Force
    }
}

# Install the version named in latest.json (if not installed yet), then
# refresh the settings. Returns the new state.
function Install-Latest($s, [bool]$Force) {
    $base = Get-Base $s
    $platform = $s['platform']
    $tmp = New-TempDir
    try {
        Say 'Checking for the newest Munin Code version...'
        try {
            $latest = Invoke-RestMethod -Uri "$base/munin-code/latest.json" -UseBasicParsing -TimeoutSec 60
        } catch {
            $code = 0
            if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
            if ($code -eq 404) { Fail 'No Munin Code version is available yet. Please try again later.' }
            if ($code -gt 0) { Fail "The {{$name}} server answered with an error (HTTP $code). Please try again in a few minutes." }
            Fail "Could not reach $base. Check your internet connection and try again."
        }
        $ver = [string]$latest.version
        $asset = $latest.assets.$platform
        if ($ver -notmatch '^[0-9A-Za-z.+-]+$') { Fail "The version information from $base is not valid." }
        if (-not $asset -or -not ([string]$asset.url -match '^https?://')) {
            Fail "No Munin Code download is available for $platform yet."
        }
        $sha = ([string]$asset.sha256).ToLowerInvariant()
        if ($sha -notmatch '^[0-9a-f]{64}$') { Fail "The version information from $base is not valid." }

        $appRoot = Join-Path $Root 'app'
        $app = Join-Path $appRoot $ver
        $qwenCmd = Join-Path $app 'qwen-code\bin\qwen.cmd'
        if (-not $Force -and (Test-Path -LiteralPath $qwenCmd)) {
            if ($ver -eq $s['version']) { Say "Munin Code $ver is up to date." }
        } else {
            $mb = ''
            if ($asset.size) { $mb = " ({0:N0} MB)" -f ([double]$asset.size / 1MB) }
            Say "Downloading Munin Code $ver$mb..."
            $zip = Join-Path $tmp 'asset.zip'
            try { Get-Web ([string]$asset.url) $zip 1800 } catch {
                Fail 'The download failed. Check your internet connection and try again.'
            }
            $got = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($got -ne $sha) {
                Fail 'The download is damaged (checksum mismatch). Nothing was changed. Please try again; if this keeps happening, tell your {{$name}} admin.'
            }
            Say 'Checksum OK. Unpacking...'
            $x = Join-Path $tmp 'x'
            try {
                Add-Type -AssemblyName System.IO.Compression.FileSystem
                [IO.Compression.ZipFile]::ExtractToDirectory($zip, $x)
            } catch {
                Fail 'Could not unpack the download (is the disk full?).'
            }
            Remove-Item -LiteralPath $zip -Force
            if (-not (Test-Path -LiteralPath (Join-Path $x 'qwen-code\bin\qwen.cmd'))) {
                Fail 'The download does not contain Qwen Code as expected.'
            }
            New-Item -ItemType Directory -Force -Path $appRoot | Out-Null
            if (Test-Path -LiteralPath $app) {
                try { Remove-Item -LiteralPath $app -Recurse -Force } catch {
                    Fail "Munin Code $ver is in use. Close all Munin Code windows and try again."
                }
            }
            Move-Item -LiteralPath $x -Destination $app
        }

        $settings = Join-Path $Root 'home\settings.json'
        $hadSettings = Test-Path -LiteralPath $settings
        if (-not (Update-Settings (Get-NodeExe $app) $tmp $s)) {
            if ($hadSettings) { [Console]::Error.WriteLine('munin-code: Keeping your previous settings.') }
            else { Fail 'Munin Code needs its settings to work. Please run the install command again.' }
        }

        $prev = $s['version']
        $s['version'] = $ver
        $s['base'] = $base
        $s['last_check'] = Get-Now
        Save-State $s

        # Keep only the active version. One that is still running stays until next time.
        Get-ChildItem -LiteralPath $appRoot -Directory | Where-Object { $_.Name -ne $ver } | ForEach-Object {
            try { Remove-Item -LiteralPath $_.FullName -Recurse -Force } catch { }
        }
        if ($prev -and $prev -ne $ver) { Say "Munin Code updated from $prev to $ver." }
        return $s
    } finally {
        try { Remove-Item -LiteralPath $tmp -Recurse -Force } catch { }
    }
}

function Test-Newer([string]$A, [string]$B) {
    $x = $A -split '[.+-]'; $y = $B -split '[.+-]'
    $n = [Math]::Max($x.Count, $y.Count)
    for ($i = 0; $i -lt $n; $i++) {
        [int64]$p = 0; [int64]$q = 0
        if ($i -lt $x.Count) { [void][int64]::TryParse($x[$i], [ref]$p) }
        if ($i -lt $y.Count) { [void][int64]::TryParse($y[$i], [ref]$q) }
        if ($p -gt $q) { return $true }
        if ($p -lt $q) { return $false }
    }
    return $false
}

function Invoke-Check {
    if ($env:MUNIN_CODE_NO_UPDATE_CHECK) { return }
    if ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) { return }
    if (-not (Test-Path -LiteralPath $StatePath)) { return }
    $s = Get-State
    $now = Get-Now
    if (($now - [int64]$s['last_check']) -lt 86400) { return }
    $s['last_check'] = $now
    Save-State $s
    [IO.File]::WriteAllText((Join-Path $Root 'last-check'), [string]$now, [Text.Encoding]::ASCII)
    $base = Get-Base $s
    # A real 2 s limit, DNS included.
    $newest = $null
    try {
        Add-Type -AssemblyName System.Net.Http
        $client = New-Object System.Net.Http.HttpClient
        $task = $client.GetStringAsync("$base/munin-code/latest.json")
        if ($task.Wait(2000)) { $newest = [string](($task.Result | ConvertFrom-Json).version) }
    } catch { return }
    if (-not $newest -or -not (Test-Newer $newest ([string]$s['version']))) { return }
    Write-Host -NoNewline "Update Munin Code to $newest now? [Y/n] "
    $answer = [Console]::ReadLine()
    if ($answer -match '^\s*(n|no)\s*$') {
        Say "Skipped. Run 'munin-code update' any time."
        return
    }
    try {
        $s = Install-Latest $s $false
        $tmp = New-TempDir
        Update-Launcher $tmp $s
        Remove-Item -LiteralPath $tmp -Recurse -Force
    } catch {
        [Console]::Error.WriteLine('munin-code: The update did not finish. Starting the installed version.')
    }
}

function Remove-FromUserPath([string]$Dir) {
    if (-not $IsWin) { return }
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    if (-not $key) { return }
    try {
        $old = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $parts = @($old -split ';' | Where-Object { $_ -and ($_.TrimEnd('\') -ne $Dir.TrimEnd('\')) })
        $new = $parts -join ';'
        if ($new -ne $old) {
            $key.SetValue('Path', $new, [Microsoft.Win32.RegistryValueKind]::ExpandString)
            # Tell Windows the environment changed.
            [Environment]::SetEnvironmentVariable('MUNIN_CODE_PATH_REFRESH', '1', 'User')
            [Environment]::SetEnvironmentVariable('MUNIN_CODE_PATH_REFRESH', $null, 'User')
        }
    } finally { $key.Close() }
}

function Invoke-Uninstall([string[]]$Rest) {
    $s = Get-State
    $yes = ($Rest -contains '--yes') -or ($Rest -contains '-y')
    if (-not $yes) {
        if ([Console]::IsInputRedirected) {
            Fail "Run 'munin-code uninstall --yes' to remove Munin Code without a question."
        }
        Write-Host -NoNewline 'Remove Munin Code and its settings from this computer? [y/N] '
        $answer = [Console]::ReadLine()
        if ($answer -notmatch '^\s*(y|yes)\s*$') { Say 'Nothing was removed.'; return }
    }
    Remove-FromUserPath $BinDir
    try {
        Remove-Item -LiteralPath $Root -Recurse -Force
    } catch {
        Fail "Some files could not be removed (is Munin Code still running?). Close it and run 'munin-code uninstall' again, or delete $Root by hand."
    }
    Say 'Munin Code was removed from this computer.'
    if ($s['key_name']) {
        Say "Its API key `"$($s['key_name'])`" still works until you revoke it in {{$name}} > Settings > API & tools > Your keys."
    } else {
        Say 'Its API key still works until you revoke it in {{$name}} > Settings > API & tools > Your keys.'
    }
}

$cmd = ''
if ($args.Count -gt 0) { $cmd = [string]$args[0] }
$rest = @()
if ($args.Count -gt 1) { $rest = @($args[1..($args.Count - 1)] | ForEach-Object { [string]$_ }) }

switch ($cmd) {
    'update' {
        if (-not (Test-Path -LiteralPath $StatePath)) {
            Fail 'Munin Code is not installed. Get the install command in {{$name}} > Settings > Munin Code.'
        }
        $s = Install-Latest (Get-State) ($rest -contains '--force')
        $tmp = New-TempDir
        Update-Launcher $tmp $s
        Remove-Item -LiteralPath $tmp -Recurse -Force
        exit 0
    }
    'version' {
        if (-not (Test-Path -LiteralPath $StatePath)) { Fail 'Munin Code is not installed.' }
        $s = Get-State
        Say "Munin Code $($s['version']) ($($s['platform']))"
        Say "This is Qwen Code $($s['version']), unmodified (Apache-2.0, https://github.com/QwenLM/qwen-code)."
        Say "Server: $(Get-Base $s)"
        Say "Folder: $Root"
        exit 0
    }
    'uninstall' { Invoke-Uninstall $rest; exit 0 }
    '__check' { try { Invoke-Check } catch { }; exit 0 }
    '__install' {
        $s = Get-State
        if ($rest.Count -gt 0 -and $rest[0]) { $s['platform'] = $rest[0] }
        if ($rest.Count -gt 1 -and $rest[1]) { $s['key_name'] = $rest[1] }
        $s['base'] = Get-Base $s
        Save-State $s
        [void](Install-Latest $s $false)
        [IO.File]::WriteAllText((Join-Path $Root 'last-check'), [string](Get-Now), [Text.Encoding]::ASCII)
        exit 0
    }
    default {
        Fail "Unknown command '$cmd'. Use: munin-code update | version | uninstall"
    }
}
