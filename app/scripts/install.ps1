# Installs the library into its own folder. Install Library.bat starts it, and Start Library.bat with
# -FromStart when nothing is installed yet or the packages are older than the app's files.
# Windows PowerShell 5.1, ASCII only.
#
# It looks at the PC and the folder, says what will be downloaded, asks once, and lets repair-runtime.ps1
# do the work. That one puts everything together beside what is there and exchanges it at the end, so an
# installation can be broken off and started again at any time. Nothing outside this folder is changed,
# except for an icon on the desktop when the user wants one.
#
# Exit codes: 0 the library is ready; 76 it is not, and the window shows why in plain words; 3 (only after
# -FromStart) its packages stay as they are for now. Anything else: this script did not run to its end.
param(
    [string]$Root = '',
    [switch]$Yes,           # ask nothing
    [ValidateSet('auto', 'cuda', 'cpu')][string]$Gpu = 'auto',  # which build of PyTorch
    [switch]$NoShortcut,    # no icon on the desktop
    [switch]$NoStart,       # Install Library.bat does not open the library afterwards
    [switch]$Offline,       # no download: only what is in the folder already
    [switch]$FromStart,
    [switch]$FunctionsOnly  # for the tests: do nothing but define the functions
)

$ErrorActionPreference = 'Continue'
$Root = $Root.TrimEnd('\')

# What the library needs of a card: the same numbers as in vislib\gpu.py (a test compares them).
$CAPABILITY_MIN = [version]'7.5'
$SMALLEST_MB = 3500
$DRIVER_MIN = 580
# Downloads, and the room they take, in MB. Tests compare them with repair-runtime.ps1 and vislib\repair.py.
$UV_MB = 16
$PYTHON_MB = 25
$VC_MB = 19
$PACKAGES_MB = @{ cuda = 2234; cpu = 339 }
$ROOM_MB = @{ cuda = 7000; cpu = 2000 }    # while it works: the files that come, and what they are unpacked to
$COPIES_MB = @{ cuda = 5000; cpu = 2700 }  # so much more on a drive where a file cannot have two names
$LONGEST = 126                             # characters of the folder's path (see vl.cmd)
$DLLS = 'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_atomic_wait.dll',
    'vcruntime140_threads.dll'             # vislib\vcruntime.py
$ELSEWHERE = 'Move the whole folder to another place, for example to C:\Library, then double-click Install Library.bat there.'

# ------------------------------------------------------------------ the window and the log

$script:log = ''
function Write-Log([string]$text) {
    if (-not $script:log) { return }
    try { [IO.File]::AppendAllText($script:log, ('{0} install: {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $text) + "`r`n") } catch { }
}

# A line ends between two words. $label: a word before the text, which stands in a column of its own.
function Show([string]$text = '', [string]$label = '') {
    $width = 99
    try { $width = [Math]::Max(40, [Math]::Min($width, [Console]::WindowWidth - 1)) } catch { }
    $before = $(if ($label) { ('  ' + $label).PadRight(14) } else { '' })
    $room = $width - $before.Length
    if (-not $text) { Write-Host $before; return }
    foreach ($m in [regex]::Matches($text, ('(.{{1,{0}}})(?: +|$)|(\S{{{0}}})' -f $room))) {
        Write-Host ($before + $m.Groups[1].Value + $m.Groups[2].Value)
        $before = ' ' * $before.Length
    }
}

function Stop-Told([string]$why) {
    Write-Log $why
    Show
    Show $why
    Show
    Show 'What else can help: docs\troubleshooting.md in this folder.'
    exit 76
}

function Get-Words([double]$mb) {
    $c = [Globalization.CultureInfo]::InvariantCulture
    if ($mb -lt 1000) { return [string]::Format($c, '{0:0} MB', $mb) }
    if ($mb -lt 10000) { return [string]::Format($c, '{0:0.0} GB', $mb / 1024) }
    return [string]::Format($c, '{0:0} GB', [Math]::Floor($mb / 1024))
}

# Enter, y or yes. The end of the input (nobody is there to answer) is a no.
function Read-Yes([string]$question) {
    if ($Yes) { return $true }
    Write-Host $question -NoNewline
    $line = [Console]::In.ReadLine()
    Show
    return ($null -ne $line) -and ($line.Trim() -match '^(y|yes)?$')
}

# ------------------------------------------------------------------ this folder: '' or what is wrong with it

function Test-Within([string]$path, [string]$folder) {
    if (-not $folder) { return $false }
    return ($path.TrimEnd('\') + '\').StartsWith($folder.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Get-PathProblem([string]$root, [string]$driveType = '') {
    if ($root.Contains(';')) {
        return 'The path of this folder has a semicolon (;) in it, and the library cannot start from there. Rename that folder, then double-click Install Library.bat again.'
    }
    if ($root.Length -gt $LONGEST) {
        return "The path of this folder is too long for Windows ($($root.Length) characters, $LONGEST are possible). $ELSEWHERE"
    }
    if ($root.StartsWith('\\') -or $driveType -eq 'Network') {
        return "This folder is on a network drive. The library's database does not work safely there. $ELSEWHERE"
    }
    return ''
}

# $synced: folders that a program keeps in step with the internet, as @{ Name; Folder }. $programs: folders of
# Windows and its programs. $whole: Desktop, Downloads ...: the library must not lie in one without a folder of its own.
function Get-PlaceProblem([string]$root, $synced = @(), [string[]]$programs = @(), [string[]]$whole = @(), [string]$label = '') {
    if ($root -match '\\Temp\\(Temp\d+_|7z[EOS][0-9A-F]|Rar\$|wz[0-9a-f]{4}|BNZ\.|peazip|[^\\]+\.(zip|7z|rar)(\.[0-9a-f]{3})?(\\|$))') {
        return 'This folder is still inside the ZIP file: Windows shows it only for a moment and then deletes it. Close this window, right-click the ZIP file, choose "Extract All...", then double-click Install Library.bat in the new folder.'
    }
    foreach ($p in $programs) {
        if (Test-Within $root $p) { return "This folder belongs to Windows ($p), and programs may not change their files there. $ELSEWHERE" }
    }
    $by = @($synced | Where-Object { Test-Within $root $_.Folder } | ForEach-Object { $_.Name })[0]
    if (-not $by -and $label -eq 'Google Drive') { $by = $label }
    if (-not $by -and $root -match '\\(OneDrive|Dropbox|Google ?Drive|My Drive|iCloud ?Drive|Nextcloud|ownCloud|Yandex\.?Disk)( [-(][^\\]*)?(\\|$)') {
        $by = $(if ($Matches[1] -match 'Drive$' -and $Matches[1] -match '^(My|Google)') { 'Google Drive' } else { $Matches[1] })
    }
    if ($by) {
        return "This folder is inside $by, which keeps its files in step with the internet. That can damage the library's database, and some gigabytes of programs would be sent there. $ELSEWHERE"
    }
    foreach ($w in $whole) {
        if ($w -and $root.TrimEnd('\') -ieq $w.TrimEnd('\')) {
            return "The files of the library lie directly in $w, among your other ones. Make a new folder for them, move all of them into it, then double-click Install Library.bat there."
        }
    }
    return ''
}

function Get-SyncedFolders {
    foreach ($name in 'OneDrive', 'OneDriveConsumer', 'OneDriveCommercial') {
        $f = [Environment]::GetEnvironmentVariable($name)
        if ($f) { @{ Name = 'OneDrive'; Folder = $f } }
    }
    foreach ($base in $env:APPDATA, $env:LOCALAPPDATA) {
        if (-not $base) { continue }
        $info = Join-Path $base 'Dropbox\info.json'
        if (-not [IO.File]::Exists($info)) { continue }
        try {
            foreach ($account in (ConvertFrom-Json ([IO.File]::ReadAllText($info))).PSObject.Properties) {
                if ($account.Value.path) { @{ Name = 'Dropbox'; Folder = [string]$account.Value.path } }
            }
        } catch { }
    }
}

function Get-WriteProblem([string]$root) {
    try {
        $folder = Join-Path $root 'data\logs'
        [IO.Directory]::CreateDirectory($folder) | Out-Null
        $f = Join-Path $folder ('write-test-{0}.tmp' -f $PID)
        [IO.File]::WriteAllText($f, '1')
        [IO.File]::Delete($f)
        return ''
    }
    catch { return ('Windows does not let the library write to this folder ({0}). {1}' -f $_.Exception.GetBaseException().Message.TrimEnd('.'), $ELSEWHERE) }
}

# ------------------------------------------------------------------ this PC

# $cpu: AMD64 (also for Intel), ARM64 or x86, as the registry has it. An environment variable would say what
# this PowerShell is made for.
function Get-WindowsProblem([version]$version, [string]$cpu) {
    if ($cpu -eq 'x86') { return 'This Windows is a 32-bit one. The library needs a 64-bit Windows 10 or 11.' }
    if ($version.Major -lt 10) { return 'This Windows is too old. The library needs a 64-bit Windows 10 or 11.' }
    if ($cpu -eq 'ARM64' -and $version.Build -lt 22000) {
        return 'This PC has an ARM processor, and Windows 10 cannot run the library on it. Windows 11 may be able to; nobody has tried that yet.'
    }
    return ''
}

function Test-SmartAppControl {
    $p = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' -ErrorAction SilentlyContinue
    return ($p.VerifiedAndReputablePolicyState -eq 1)
}

# What a program prints; '' when it fails or does not end in time.
function Get-Answer([string]$exe, [string]$arguments, [int]$seconds) {
    try {
        $i = New-Object Diagnostics.ProcessStartInfo $exe, $arguments
        $i.UseShellExecute = $false
        $i.RedirectStandardOutput = $true
        $i.CreateNoWindow = $true
        $p = [Diagnostics.Process]::Start($i)
        $text = $p.StandardOutput.ReadToEndAsync()
        if (-not $p.WaitForExit(1000 * $seconds)) { $p.Kill(); return '' }
        if ($p.ExitCode -ne 0) { return '' }
        return $text.Result
    }
    catch { return '' }
}

# nvidia-smi's lines "memory, name, driver, capability"; an old driver does not say the last one.
function ConvertFrom-Smi([string]$text) {
    foreach ($line in ($text -split '\r?\n')) {
        $c = @($line -split ',' | ForEach-Object { $_.Trim() })
        if ($c.Count -lt 3 -or $c[0] -notmatch '^\d+$' -or $c[2] -notmatch '^\d+') { continue }
        $capability = $(if ($c.Count -gt 3 -and $c[3] -match '^\d+\.\d+$') { [version]$c[3] } else { $null })
        [pscustomobject]@{ MB = [int]$c[0]; Name = $c[1]; Driver = [int]($c[2] -split '\.')[0]; Version = $c[2]; Capability = $capability }
    }
}

function Get-Cards {
    $smi = Join-Path $env:SystemRoot 'System32\nvidia-smi.exe'
    foreach ($fields in 'memory.total,name,driver_version,compute_cap', 'memory.total,name,driver_version') {
        $cards = @(ConvertFrom-Smi (Get-Answer $smi "--query-gpu=$fields --format=csv,noheader,nounits" 30))
        if ($cards.Count) { return $cards }
    }
    # no driver from NVIDIA: is there a card of theirs all the same?
    try {
        Get-CimInstance Win32_VideoController -OperationTimeoutSec 15 -ErrorAction Stop | Where-Object { $_.Name -match 'NVIDIA|GeForce' } |
            ForEach-Object { [pscustomobject]@{ MB = 0; Name = $_.Name; Driver = 0; Version = ''; Capability = $null } }
    } catch { }
}

# Which build of PyTorch, and a sentence about it. "cuda" is for a card the library can use, "cpu" for all other PCs.
# $installed: the one that is there; a card that is not found just now must not take it away.
function Select-Kind($cards, [string]$wanted = 'auto', [string]$installed = '') {
    $card = @($cards | Where-Object { $_ } | Sort-Object MB -Descending)[0]
    $kind = 'cpu'
    if (-not $card) {
        $text = 'No NVIDIA card: the library works on the processor. Everything works, but new pictures take longer.'
    }
    elseif ($card.Capability -and $card.Capability -lt $CAPABILITY_MIN) {
        $text = "$($card.Name) is too old for the library, so it works on the processor. Everything works, but new pictures take longer."
    }
    elseif ($card.MB -and $card.MB -lt $SMALLEST_MB) {
        $text = "$($card.Name) has only $(Get-Words $card.MB) of memory, so the library works on the processor. Everything works, but new pictures take longer."
    }
    elseif ($card.Driver -lt $DRIVER_MIN -or -not $card.Capability) {
        $have = $(if ($card.Version) { "its driver $($card.Version) is too old" } else { 'it has no driver from NVIDIA' })
        $text = "$($card.Name) could make the library much faster, but $have. It works on the processor for now. For the card: " +
            "install driver $DRIVER_MIN or a newer one (the NVIDIA app does that), then double-click Install Library.bat again."
    }
    else {
        $kind = 'cuda'
        $text = "$($card.Name) with $(Get-Words $card.MB): the library will use it."
    }
    if ($kind -eq 'cpu' -and $installed -eq 'cuda' -and $wanted -eq 'auto') {
        return [pscustomobject]@{ Kind = 'cuda'; Text = 'The library stays ready for a graphics card, as it was installed.' }
    }
    if ($wanted -ne 'auto' -and $wanted -ne $kind) {
        $kind = $wanted
        $text = $(if ($wanted -eq 'cuda') { 'The library is made ready for an NVIDIA card, as you asked.' } else { 'The library works on the processor, as you asked.' })
    }
    return [pscustomobject]@{ Kind = $kind; Text = $text }
}

# ------------------------------------------------------------------ how much, and from where

function Get-Floor([string]$toml, [bool]$onWindowsDrive) {
    $name = $(if ($onWindowsDrive) { 'min_free_gb' } else { 'min_free_other_gb' })
    if ($toml -match "(?m)^[ \t]*$name[ \t]*=[ \t]*(\d+(\.\d+)?)") { return [double]$Matches[1] }
    return $(if ($onWindowsDrive) { 10.0 } else { 1.0 })
}

# All in MB. $here: what an installation that was broken off has brought already.
function Get-RoomProblem([string]$drive, [long]$free, [double]$need, [double]$floor, [double]$here = 0) {
    $need = [Math]::Max(300, $need - $here)
    if ($free -ge $need + $floor) { return '' }
    return "There is not enough room on $drive for the installation. It needs $(Get-Words $need) for a while, and $(Get-Words $floor) must stay free, " +
        "but only $(Get-Words $free) is free now. Free $(Get-Words ($need + $floor - $free + 50)) more, or unpack the library on another drive, then double-click Install Library.bat again."
}

function Get-FolderMB([string]$folder) {
    $sum = [long]0
    if ([IO.Directory]::Exists($folder)) {
        try { foreach ($f in (New-Object IO.DirectoryInfo $folder).EnumerateFiles('*', 'AllDirectories')) { $sum += $f.Length } } catch { }
    }
    return $sum / 1MB
}

# The servers that are asked: those of app\uv.lock, and those of the parts that repair-runtime.ps1 gets.
function Get-Hosts([string]$lock, [bool]$uv, [bool]$python, [bool]$vc) {
    $names = @([regex]::Matches($lock, 'url = "https://([^/"]+)/') | ForEach-Object { $_.Groups[1].Value })
    if ($uv) { $names += 'github.com' }
    if ($python) { $names += 'releases.astral.sh' }
    if ($vc) { $names += 'download.visualstudio.microsoft.com' }
    return @($names | Select-Object -Unique)
}

# Whatever a server answers, also "not found": it can be reached.
function Test-Host([string]$name) {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ask = [Net.HttpWebRequest]::Create("https://$name/")
        $ask.Method = 'HEAD'
        $ask.Timeout = 10000
        $ask.AllowAutoRedirect = $false
        $set = @($env:HTTPS_PROXY, $env:ALL_PROXY | Where-Object { $_ })[0]
        $ask.Proxy = $(if ($set) { New-Object Net.WebProxy $set } else { [Net.WebRequest]::GetSystemWebProxy() })
        if ($ask.Proxy) { $ask.Proxy.Credentials = [Net.CredentialCache]::DefaultCredentials }
        $ask.GetResponse().Dispose()
        return $true
    }
    catch {
        $e = $_.Exception.GetBaseException()
        Write-Log "${name}: $($e.Message)"
        if ($e -is [Net.WebException] -and $e.Response) {
            $code = [int]$e.Response.StatusCode
            $e.Response.Dispose()
            return ($code -ne 407 -and $code -lt 500)  # a proxy that wants a password, or that cannot get there
        }
        return $false
    }
}

# '' to go on, or why not. When only some of the servers do not answer the user decides: this look can be wrong.
function Get-ConnectionProblem([string[]]$hosts) {
    $lost = @()
    foreach ($h in $hosts) {
        if (Test-Host $h) { continue }
        Start-Sleep -Seconds 2
        if (Test-Host $h) { continue }  # a connection can fail once
        $lost += $h
        if ($lost.Count -eq 2 -and $lost[0] -eq $hosts[0] -and $lost[1] -eq $hosts[1]) { $lost = $hosts; break }  # no need to wait for all
    }
    if (-not $lost.Count) { return '' }
    if ($lost.Count -eq $hosts.Count) {
        return 'This PC cannot reach the internet just now, and the installation needs it (once; the library itself works without it). Check the connection, then double-click Install Library.bat again.'
    }
    $why = "This PC cannot reach $($lost -join ' and '), and a part of the library comes from there. A firewall, a virus scanner or the network of a company can be the reason."
    Write-Log $why
    Show $why
    Show
    if (Read-Yes 'Press Enter to try it all the same, or close this window: ') { return '' }
    return 'Nothing was downloaded, and nothing was changed.'
}

# ------------------------------------------------------------------ what is there already

function Get-InstalledKind([string]$root) {
    $site = Join-Path $root 'runtime\venv\Lib\site-packages'
    if (-not [IO.Directory]::Exists($site)) { return '' }
    $torch = @([IO.Directory]::GetDirectories($site, 'torch-*.dist-info'))[0]
    if ($torch) { return $(if ($torch -like '*+cu*') { 'cuda' } else { 'cpu' }) }
    try { $note = [IO.File]::ReadAllText((Join-Path $root 'runtime\pytorch.txt')).Trim() } catch { $note = '' }
    return $(if ($note -in 'cuda', 'cpu') { $note } else { 'cpu' })
}

function Test-Python([string]$root) {
    $folder = Join-Path $root 'runtime\python'
    if (-not [IO.Directory]::Exists($folder)) { return $false }
    foreach ($d in [IO.Directory]::GetDirectories($folder, 'cpython-3.12.*')) {
        if ([IO.File]::Exists((Join-Path $d 'python.exe'))) { return $true }
    }
    return $false
}

function Test-VcRuntime([string]$root) {
    foreach ($folder in (Join-Path $env:SystemRoot 'System32'), (Join-Path $root 'runtime\vcruntime')) {
        if (-not @($DLLS | Where-Object { -not [IO.File]::Exists((Join-Path $folder $_)) }).Count) { return $true }
    }
    return $false
}

# ------------------------------------------------------------------ the work

$POWERSHELL = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$CMD = Join-Path $env:SystemRoot 'System32\cmd.exe'

# Its progress goes to the window. MB: so much more it would have to download.
function Invoke-Repair([string]$kind, [int]$mb) {
    $script = Join-Path $Root 'app\scripts\repair-runtime.ps1'
    $out = @(& $POWERSHELL -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $script -Root $Root -Installing -Kind $kind -AllowMB $mb)
    $code = $LASTEXITCODE
    $more = $(if ($code -eq 2) { [int](([string]$out[-1]) -split '=')[1] } else { 0 })
    return [pscustomobject]@{ Code = $code; MB = $more }
}

# vl.cmd from the library's folder: its path never goes through cmd's command line, which would change a % in it.
function Invoke-Vl {
    Push-Location -LiteralPath $Root
    $before = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = [Text.Encoding]::UTF8  # what our Python writes
        $out = @(& $CMD /d /c '.\vl.cmd' @args 2>&1 | ForEach-Object { [string]$_ })
        return [pscustomobject]@{ Code = $LASTEXITCODE; Lines = $out }
    }
    finally {
        [Console]::OutputEncoding = $before
        Pop-Location
    }
}

# Windows marks every file of a ZIP that came from the internet, and asks before it starts one of them. The user has
# started this installation, so the app's own files lose the mark. Nobody else's: no picture, no book.
function Clear-Mark([string]$root) {
    $own = @(Get-ChildItem -LiteralPath $root -File -Force | Where-Object { $_.Name -match '\.(bat|cmd|sh|toml|md)$|^LICENSE$' })
    foreach ($name in 'app', 'docs', 'tools', '.github') {
        $folder = Join-Path $root $name
        if ([IO.Directory]::Exists($folder)) { $own += @(Get-ChildItem -LiteralPath $folder -File -Recurse -Force) }
    }
    $own | Unblock-File -ErrorAction SilentlyContinue
}

if ($FunctionsOnly) { return }

# ------------------------------------------------------------------ is this the place, and is this the PC?

if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {  # nothing else works then, not even the functions above
    Write-Host 'Windows on this PC lets PowerShell do only a part of its work (a rule of a company, for example), so the library cannot be installed here.'
    exit 76
}
Show
Show 'Offline Visual Library: installation'
Show

$drive = $null
if ($Root -match '^[A-Za-z]:') { $drive = New-Object IO.DriveInfo $Root.Substring(0, 1) }
$problem = Get-PathProblem $Root $(if ($drive) { [string]$drive.DriveType } else { '' })
if ($problem) { Stop-Told $problem }
$label = ''
try { $label = $drive.VolumeLabel } catch { }
$me = [Environment]::GetFolderPath('UserProfile')
$problem = Get-PlaceProblem $Root @(Get-SyncedFolders) @($env:SystemRoot, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramW6432 | Where-Object { $_ }) `
    @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('MyDocuments'), [Environment]::GetFolderPath('MyPictures'), (Join-Path $me 'Downloads'), $me) $label
if ($problem) { Stop-Told $problem }
if ([IO.File]::Exists((Join-Path $Root 'data\copy.json'))) {
    Stop-Told 'This folder is a copy that the library made on a drive. It has everything it needs: double-click Start Library.bat.'
}
$problem = Get-WriteProblem $Root
if ($problem) { Stop-Told $problem }
$script:log = Join-Path $Root 'data\logs\install.log'
$version = [Environment]::OSVersion.Version
$cpu = [string](Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment').PROCESSOR_ARCHITECTURE
Write-Log "start: Windows $version $cpu, options: Gpu=$Gpu Yes=$Yes Offline=$Offline FromStart=$FromStart, $Root"
$problem = Get-WindowsProblem $version $cpu
if ($problem) { Stop-Told $problem }
if ($Offline) { $env:UV_OFFLINE = '1' }
if ("$env:UV_OFFLINE" -notin '', '0', 'false') { $Offline = $true }

$installed = Get-InstalledKind $Root
$update = $FromStart -and $installed
if ($update) { $choice = [pscustomobject]@{ Kind = $installed; Text = '' } }
else { $choice = Select-Kind @(Get-Cards) $Gpu $installed }
$kind = $choice.Kind
Write-Log "PyTorch: $kind (here now: $(if ($installed) { $installed } else { 'none' })). $($choice.Text)"

# How it ends when the packages of a library that works cannot be brought up to date now.
function Stop-Update([string]$why = '') {
    if ($why) { Write-Log $why; Show $why }
    if ($update) {
        Show 'The library opens with the packages it has. The next start asks again.'
        exit 3
    }
    Show 'What else can help: docs\troubleshooting.md in this folder.'
    exit 76
}

# ------------------------------------------------------------------ something is installed: is it whole, and the right one?

if ($installed) {
    if ($update) { Show 'The app''s files were updated. Now its packages follow.' }
    else {
        Show 'The library is installed already. Looking whether everything is there and up to date...'
        Show $choice.Text
    }
    Show
    Clear-Mark $Root
    $r = Invoke-Repair $kind 0
    while ($r.Code -eq 2) {
        $mb = $r.MB
        $what = $(if ($kind -ne $installed) { "PyTorch for the $(if ($kind -eq 'cuda') { 'graphics card' } else { 'processor' })" } else { 'Some packages' })
        Show "$what must be downloaded: up to about $(Get-Words $mb)."
        if (-not $Offline) {
            $lock = [IO.File]::ReadAllText((Join-Path $Root 'app\uv.lock'))
            $problem = Get-ConnectionProblem (Get-Hosts $lock $false $false $false)
            if ($problem) { Stop-Update $problem }
        }
        if (-not (Read-Yes 'Press Enter to download it, or type n and Enter for not now: ')) {
            if ($kind -eq $installed) { Stop-Update 'Nothing was downloaded, and nothing was changed.' }
            Show 'The library stays as it is.'
            $kind = $installed
            $mb = 0
        }
        $r = Invoke-Repair $kind $mb
        if ($mb -and $r.Code -eq 2 -and $r.MB -le $mb) { break }  # it asks for the same again: something is wrong
    }
    Show
    if ($r.Code -ne 0) { Stop-Update }
    Show 'Everything is there and up to date.'
}

# ------------------------------------------------------------------ nothing is installed yet

else {
    $needUv = -not [IO.File]::Exists((Join-Path $Root 'runtime\bin\uv.exe'))
    $needPython = -not (Test-Python $Root)
    $needVc = -not (Test-VcRuntime $Root)
    $mb = $PACKAGES_MB[$kind] + $(if ($needUv) { $UV_MB }) + $(if ($needPython) { $PYTHON_MB }) + $(if ($needVc) { $VC_MB })
    $cache = Join-Path $Root 'runtime\uv-cache'
    $left = 0  # a uv that was ended in the middle leaves this; the repair deletes it first
    if ([IO.Directory]::Exists($cache)) { foreach ($d in [IO.Directory]::GetDirectories($cache, '.tmp*')) { $left += Get-FolderMB $d } }
    $here = (Get-FolderMB $cache) - $left + (Get-FolderMB (Join-Path $Root 'data\cache\downloads'))
    $need = $ROOM_MB[$kind]
    $format = ''
    try { $format = $drive.DriveFormat } catch { }
    if ($format -notin 'NTFS', 'ReFS') { $need += $COPIES_MB[$kind] }
    $toml = ''
    try { $toml = [IO.File]::ReadAllText((Join-Path $Root 'library.toml')) } catch { }
    $floor = 1024 * (Get-Floor $toml (Test-Within $Root ($env:SystemDrive + '\')))
    $free = $drive.AvailableFreeSpace / 1MB + $left
    Write-Log ('{0}, {1:0} MB free, floor {2:0}, needs {3:0}, here already {4:0}; downloads {5} MB (uv {6}, Python {7}, C++ runtime {8})' -f `
        $format, $free, $floor, $need, $here, $mb, $needUv, $needPython, $needVc)
    $problem = Get-RoomProblem $drive.Name.TrimEnd('\') $free $need $floor $here
    if ($problem) { Stop-Told $problem }

    Show 'The library will live in this folder. You can move the whole folder later, whenever you like.'
    Show
    Show $Root 'Folder'
    Show $choice.Text 'Graphics'
    if ($Offline) { Show 'Nothing: only what is in this folder already is used.' 'Download' }
    else {
        $list = "$(if ($needPython) { 'Python, ' })PyTorch and the other packages$(if ($needVc) { ', and Microsoft''s C++ runtime' })"
        $quick, $slow = 100, 10 | ForEach-Object { [Math]::Ceiling($mb * 8 / $_ / 60) + 3 }
        Show "$(if ($here -gt 50) { 'up to ' })about $(Get-Words $mb): $list, from their official pages. That takes about $quick to $slow minutes, depending on your connection." 'Download'
    }
    Show "$(Get-Words ($need - $(if ($here -lt $need) { $here } else { 0 }))) for a while, $(Get-Words $free) is free on $($drive.Name.TrimEnd('\'))" 'Room'
    Show
    Show 'Everything goes into this folder. Nothing is installed into Windows, and no administrator is needed. The models for searching by meaning and for descriptions are not part of this: the app offers them on its page "Getting started".'
    if ($cpu -eq 'ARM64') {
        Show
        Show 'This PC has an ARM processor. The library is made for Intel and AMD processors. Windows 11 can run such programs too, more slowly, but nobody has tried it with this library yet.'
    }
    if (Test-SmartAppControl) {
        Write-Log 'Smart App Control is on'
        Show
        Show 'Please note: "Smart App Control" is on in Windows on this PC. It lets only programs run that it knows, and Python or one of its packages may not be among them. Then the installation ends with a message, and nothing on this PC has changed. Whether to turn it off is up to the owner of this PC: Windows Security, App & browser control, Smart App Control.'
    }
    Show
    if (-not (Read-Yes 'Press Enter to install, or close this window: ')) {
        Write-Log 'not wanted'
        Show 'Nothing was installed.'
        exit 76
    }
    if (-not $Offline) {
        $lock = ''
        try { $lock = [IO.File]::ReadAllText((Join-Path $Root 'app\uv.lock')) } catch { }
        $problem = Get-ConnectionProblem (Get-Hosts $lock $needUv $needPython $needVc)
        if ($problem) { Stop-Told $problem }
    }
    Clear-Mark $Root
    $r = Invoke-Repair $kind $mb
    if ($r.Code -eq 2) { $r = Invoke-Repair $kind ($mb + $r.MB) }  # a part that looked whole was not
    Show
    if ($r.Code -ne 0) {
        Stop-Told 'The installation is not complete. What has arrived stays, so double-click Install Library.bat again to go on. (Details are in data\logs\install.log)'
    }
}

# ------------------------------------------------------------------ a last look, and the icon

Show 'Checking the library...'
$r = Invoke-Vl doctor --quick --fix
$r.Lines | ForEach-Object { Write-Log $_ }
if ($r.Code -ne 0) {
    $r.Lines | Where-Object { $_ -match '^\s*(FAIL|Error)' } | ForEach-Object { Show ($_.Trim() -replace '^FAIL ', '') }
    if ($update) { Stop-Update }
    Stop-Told 'Something is not right yet (see above). Double-click Repair Library.bat.'
}
if (-not $update) {
    # The largest packages, also so that a virus scanner looks at them now and not at the first start.
    $r = Invoke-Vl python -P -c 'import torch, onnxruntime'
    if ($r.Code -ne 0) {
        $r.Lines | ForEach-Object { Write-Log $_ }
        Show ('PyTorch does not start on this PC: {0}. The library works, but searching by meaning, suggested tags and reading text in pictures may not. "Repair Library.bat" may help.' -f ([string]$r.Lines[-1]).TrimEnd('.'))
    }
}
Write-Log 'ready'
if (-not $installed) {
    Show 'The library is installed.'
    $icon = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Offline Visual Library.lnk'
    if (-not $NoShortcut -and -not [IO.File]::Exists($icon)) {
        Show
        if (Read-Yes 'Press Enter for an icon on your desktop, or type n and Enter for none: ') {
            $r = Invoke-Vl shortcut
            Show $(if ($r.Code -eq 0) { 'The icon is on your desktop.' } else { 'The icon could not be made. "Start Library.bat" in this folder opens the library, too.' })
        }
    }
}
if ($NoStart -and -not $FromStart) { Show 'Double-click Start Library.bat to open it.' }
else { Show 'It opens now...' }
exit 0
