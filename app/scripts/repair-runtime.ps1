# Visual Library runtime. Its job: everything in runtime\ that the app needs is there and
# complete. Called by vl.cmd / vl.sh when Python or the packages are missing, by
# Repair Library.bat, and by install.ps1 for the first installation. A move needs no repair:
# nothing in the start stores where the library is. Windows PowerShell 5.1, ASCII only.
#
# (1) The library's own Python starts. If not, it is downloaded beside the old one, tried, and
# only then put in its place. (2) Microsoft's C++ runtime is there, in Windows or in
# runtime\vcruntime. (3) The rest needs only Python: app\vislib\repair.py does the same as (1)
# for the packages. So a library that started before the repair starts after it too, however
# the repair ends. Only one repair of a library runs at a time; another one waits.
# What gets Python and the packages is runtime\bin\uv.exe, which is downloaded first when it
# is needed and missing.
#
# Exit codes: 0 ok; 1 failed (data\logs\launcher.log has the details, after an installation
# data\logs\install.log); 2 more must be downloaded than -AllowMB (stdout's last line is then
# "ONLINE_NEEDED_MB=<n>"); 76 it cannot be repaired here or now, and the window shows why in
# plain words; 77 there is nothing to repair: the library was never installed.
param(
    [Parameter(Mandatory = $true)][string]$Root,
    [switch]$Force,      # put the packages together anew even if they look fine
    [int]$AllowMB = 0,   # the size of the download the user agreed to
    [ValidateSet('', 'cuda', 'cpu')][string]$Kind = '',  # this build of PyTorch; '': the one that is there
    [switch]$Installing  # install.ps1 calls: the log and the words of an installation
)

# Native programs may write to stderr; with 'Stop' PS 5.1 would turn that into a
# terminating error. Cmdlets below use -ErrorAction Stop explicitly instead.
$ErrorActionPreference = 'Continue'
$Root = $Root.TrimEnd('\')

# What somebody has set for uv in general (another Python, another index) would mislead ours.
# Only what makes a download possible at all in some networks stays.
$keep = 'UV_OFFLINE', 'UV_HTTP_TIMEOUT', 'UV_HTTP_RETRIES', 'UV_SYSTEM_CERTS', 'UV_NATIVE_TLS',
    'UV_CONCURRENT_DOWNLOADS', 'UV_PYTHON_INSTALL_MIRROR', 'UV_PYTHON_DOWNLOADS_JSON_URL', 'UV_INSTALLER_GITHUB_BASE_URL'
foreach ($name in @([Environment]::GetEnvironmentVariables().Keys)) {
    if ($name -like 'UV_*' -and $name -notin $keep) { [Environment]::SetEnvironmentVariable($name, $null) }
}

# Same environment as the wrappers, so this script also works on its own. Without
# the packages: vislib\repair.py must work when they are what is missing.
$env:VL_ROOT = $Root
$env:UV_PYTHON_INSTALL_DIR = "$Root\runtime\python"
$env:UV_PROJECT_ENVIRONMENT = "$Root\runtime\venv"
$env:UV_CACHE_DIR = "$Root\runtime\uv-cache"
$env:UV_PROJECT = "$Root\app"
$env:UV_TOOL_DIR = "$Root\runtime\uv-tools"
$env:UV_TOOL_BIN_DIR = "$Root\runtime\uv-tools\bin"
$env:UV_PYTHON_BIN_DIR = "$Root\runtime\python\bin"
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_PYTHON_INSTALL_BIN = '0'
$env:UV_PYTHON_INSTALL_REGISTRY = '0'
$env:UV_NO_CONFIG = '1'
$env:UV_NO_MODIFY_PATH = '1'
$env:HF_HOME = "$Root\models\hf"
$env:TORCH_HOME = "$Root\models\torch"
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$Root\app"
$env:PYTHONNOUSERSITE = '1'
foreach ($name in 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONEXECUTABLE', 'PYTHONOPTIMIZE',
    'PYTHONINSPECT', 'PYTHONPLATLIBDIR', 'PYTHONPYCACHEPREFIX', 'PYTHONDONTWRITEBYTECODE') {
    [Environment]::SetEnvironmentVariable($name, $null)
}

$logDir = Join-Path $Root 'data\logs'
$log = Join-Path $logDir $(if ($Installing) { 'install.log' } else { 'launcher.log' })
try { [IO.Directory]::CreateDirectory($logDir) | Out-Null } catch { }  # .NET: no wildcard handling of [ ] in the path

function Write-Log([string]$msg) {
    $line = '{0} repair-runtime: {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    try { [IO.File]::AppendAllText($log, $line + "`r`n") } catch { }
}

# For the user, in the window (the wrappers show stderr only). A line ends between two words.
function Say([string]$msg) {
    Write-Log $msg
    if (-not [Console]::IsErrorRedirected) {
        try { $msg = [regex]::Replace($msg, ('(.{{1,{0}}})( +|$)' -f ([Console]::WindowWidth - 1)), "`$1`n").TrimEnd() } catch { }
    }
    [Console]::Error.WriteLine($msg)
}

function Exit-Told([string]$why) {
    Say $why
    exit 76
}

$uv = Join-Path $Root 'runtime\bin\uv.exe'
$pyDir = Join-Path $Root 'runtime\python'
$pyNew = Join-Path $Root 'runtime\.new-python'
$pyOld = Join-Path $Root 'runtime\.old-python'
$cache = Join-Path $Root 'data\cache'
$PYTHON_MB = 25
$UV_MB = 16
$VC_MB = 19
$again = 'double-click {0} Library.bat again.' -f $(if ($Installing) { 'Install' } else { 'Repair' })

# uv: https://github.com/astral-sh/uv, the checksum from the .sha256 file beside it there. The second
# address is its maker's own mirror of the same files.
$UV_FILE = 'uv/releases/download/0.13.15/uv-x86_64-pc-windows-msvc.zip'
$UV_SHA256 = 'acd56d3aa1f34368c52f7f5d3230abdf3e17f43247c396c0096821f5219b5c6c'
$github = $(if ($env:UV_INSTALLER_GITHUB_BASE_URL) { $env:UV_INSTALLER_GITHUB_BASE_URL.TrimEnd('/') } else { 'https://github.com' })
$UV_URLS = "$github/astral-sh/$UV_FILE", "https://releases.astral.sh/github/$UV_FILE"

# Microsoft Visual C++ runtime 14.52 (where https://aka.ms/vc14/vc_redist.x64.exe led to)
$VC_SHA256 = '7aca0477c32519e54d888102ecf02495c8c05f83d61858a73bf75958ddc29835'
$VC_URL = 'https://download.visualstudio.microsoft.com/download/pr/c5d455ba-0384-409f-a5c4-c8faba4b0205/' +
    $VC_SHA256.ToUpperInvariant() + '/VC_redist.x64.exe'
$VC_PAGE = 'https://aka.ms/vc14/vc_redist.x64.exe'

# the same words as copyinfo.REPAIR (a test compares them)
$COPY = 'This copy cannot repair itself. Plug the drive into the PC with the main library, choose "Copy to a drive" there and update the copy: whatever is damaged or missing is copied again.'
$offline = "$env:UV_OFFLINE" -notin '', '0', 'false'
$OFFLINE_TEXT = 'It was asked to work without the internet, and {0} is not in this folder yet. Start it once without that.'
$NOT_INSTALLED = 'The library is not installed yet: Install Library.bat does that.'
$SMART = 'Windows blocked a program of the library, because it runs only programs it knows here ("Smart App Control", or a rule of a company). Whether to allow it is up to the owner of this PC: Windows Security, App & browser control, Smart App Control.'
$NO_PROGRAMS = 'Windows does not let programs run from this folder. The owner of this PC may have forbidden it for USB drives, or a virus scanner holds the library''s Python back. Copy the library to a drive of this PC, or ask the owner of the PC.'

# The size of a download goes to stdout and to a small file that Repair Library.bat reads (a
# "for /f" there would re-expand %% pairs in the root path).
$needFile = Join-Path $Root 'data\cache\online-needed-mb.txt'
function Exit-OnlineNeeded([long]$mb) {
    Write-Log ("up to about {0} MB must be downloaded" -f $mb)
    [IO.Directory]::CreateDirectory((Split-Path -Parent $needFile)) | Out-Null
    [IO.File]::WriteAllText($needFile, [string]$mb, (New-Object Text.UTF8Encoding($false)))
    Write-Output ("ONLINE_NEEDED_MB={0}" -f $mb)
    exit 2
}

# A second double-click while the first start still installs: wait, then find all done. Windows
# gives the turn on when the other program ends, however it ends (then WaitOne throws, and it
# is ours).
function Wait-ForOtherRepair {
    try {
        $script:turn = New-Object Threading.Mutex($false, ('Local\vl-repair ' + $Root.ToLowerInvariant().Replace('\', '/')))
        if (-not $script:turn.WaitOne(0)) {
            Say 'The library is being installed or repaired already; waiting until that is done...'
            [void]$script:turn.WaitOne()
        }
    } catch { }
}

function Get-VersionKey([string]$name) {
    # cpython-3.12.16-windows-x86_64-none -> [version]3.12.16 (numeric: 3.12.16 > 3.12.9)
    try { return [version](($name -split '-')[1]) } catch { return [version]'0.0' }
}

function Find-ManagedPython([string]$where) {
    if (-not (Test-Path -LiteralPath $where)) { return $null }
    # Skip uv's minor-version junction (cpython-3.12-...): it stores an absolute target
    # and points at the OLD folder after a move. Use the real versioned folder.
    $c = Get-ChildItem -LiteralPath $where -Directory -Filter 'cpython-3.12.*' -ErrorAction SilentlyContinue |
        Where-Object { -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
        Where-Object { $e = New-Object IO.FileInfo (Join-Path $_.FullName 'python.exe'); $e.Exists -and $e.Length -gt 0 } |
        Sort-Object { Get-VersionKey $_.Name } -Descending |
        Select-Object -First 1
    if ($c) { return $c.FullName }
    return $null
}

# A fresh download, or an installation that was broken off, has nothing to repair. A copy that the app
# made on a drive was never installed there, but it is a whole library.
function Test-Installed {
    foreach ($p in 'runtime\installed.txt', 'runtime\venv\Lib\site-packages', 'runtime\.old\Lib\site-packages', 'data\copy.json') {
        if (Test-Path -LiteralPath (Join-Path $Root $p)) { return $true }
    }
    return $false
}

# ------------------------------------------------------------------ downloads of this script's own

# uv itself reads the proxy that is typed into Windows' settings, but not the one that a network
# chooses by a script. .NET knows both.
function Set-Proxy {
    if ($env:HTTPS_PROXY -or $env:HTTP_PROXY -or $env:ALL_PROXY) { return }
    try {
        $there = [Uri]'https://files.pythonhosted.org/'
        $p = [Net.WebRequest]::GetSystemWebProxy().GetProxy($there)
        if ($p -and $p.Host -ne $there.Host) {
            $env:HTTPS_PROXY = $env:HTTP_PROXY = $p.GetLeftPart([UriPartial]::Authority)
            if (-not $env:NO_PROXY) { $env:NO_PROXY = 'localhost,127.0.0.1' }
            Write-Log ('proxy: ' + $env:HTTPS_PROXY)
        }
    } catch { }
}

function Get-Sha256([string]$file) {
    if (-not [IO.File]::Exists($file)) { return '' }
    $sum = New-Object Security.Cryptography.SHA256CryptoServiceProvider
    $fh = [IO.File]::OpenRead($file)
    try { return ([BitConverter]::ToString($sum.ComputeHash($fh)) -replace '-', '').ToLowerInvariant() }
    finally { $fh.Dispose(); $sum.Dispose() }
}

# Adds to $part what is still missing of it.
function Receive-File([Uri]$url, [string]$part) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $have = [long]0
    if ([IO.File]::Exists($part)) { $have = (New-Object IO.FileInfo $part).Length }
    $ask = [Net.HttpWebRequest]::Create($url)
    $ask.UserAgent = 'offline-visual-library'
    $ask.Timeout = 30000
    $ask.ReadWriteTimeout = 60000
    $set = @($env:HTTPS_PROXY, $env:ALL_PROXY | Where-Object { $_ })[0]
    if ($url.IsLoopback) { $ask.Proxy = New-Object Net.WebProxy }
    elseif ($set) { $ask.Proxy = New-Object Net.WebProxy $set }
    else { $ask.Proxy = [Net.WebRequest]::GetSystemWebProxy() }
    if ($ask.Proxy) { $ask.Proxy.Credentials = [Net.CredentialCache]::DefaultCredentials }
    if ($have) { $ask.AddRange($have) }
    $answer = $ask.GetResponse()
    try {
        $mode = [IO.FileMode]::Create
        if ([int]$answer.StatusCode -eq 206) { $mode = [IO.FileMode]::Append } else { $have = [long]0 }
        $all = $(if ($answer.ContentLength -ge 0) { $have + $answer.ContentLength } else { [long]-1 })
        $from = $answer.GetResponseStream()
        $to = New-Object IO.FileStream $part, $mode
        try {
            $buffer = New-Object byte[] 262144
            $shown = -1
            while (($n = $from.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $to.Write($buffer, 0, $n)
                $have += $n
                $percent = $(if ($all -gt 0) { [int](100 * $have / $all) } else { 0 })
                if ($percent -ne $shown -and -not [Console]::IsErrorRedirected) { [Console]::Error.Write("`r  $percent % ") }
                $shown = $percent
            }
        } finally { $to.Dispose(); $from.Dispose() }
        if (-not [Console]::IsErrorRedirected) { [Console]::Error.Write("`r         `r") }
        if ($have -lt $all) { throw "the connection broke off after $have of $all bytes" }  # .NET takes that for the end
    } finally { $answer.Dispose() }
}

# $to is the file with this SHA-256 afterwards; $false when it cannot be had. What has arrived stays
# beside it, and the next try goes on from there. A file that is there already is not asked for again.
function Get-File([string[]]$urls, [string]$sha256, [string]$to) {
    $part = $to + '.part'
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to)) | Out-Null
    if ((Get-Sha256 $to) -eq $sha256) { return $true }
    if ($offline) { $urls = @() }
    foreach ($url in @('') + $urls + $urls) {
        $wrong = $false
        if ($url) {
            try {
                Receive-File $url $part
                $wrong = $true  # all of it is there; so if it is not the right file, it never will be
            }
            catch {
                $e = $_.Exception.GetBaseException()
                Write-Log ('{0}: {1}' -f $url, $e.Message)
                $wrong = ($e -is [Net.WebException]) -and $e.Response -and ([int]$e.Response.StatusCode -eq 416)  # nothing after it
            }
        }
        if ((Get-Sha256 $part) -eq $sha256) {
            [IO.File]::Delete($to)
            [IO.File]::Move($part, $to)
            return $true
        }
        if ($wrong) { [IO.File]::Delete($part) }
    }
    return $false
}

function Install-Uv {
    if ($script:AllowMB -lt $UV_MB) { Exit-OnlineNeeded $UV_MB }
    $script:AllowMB -= $UV_MB
    if (-not $offline) { Say ('Downloading uv, the program that gets Python and the packages (about {0} MB)...' -f $UV_MB) }
    $zip = Join-Path $cache 'uv.zip'
    if (-not (Get-File $UV_URLS $UV_SHA256 $zip)) {
        if ($offline) { Exit-Told ($OFFLINE_TEXT -f 'uv.exe') }
        Say ('uv could not be downloaded from github.com. Check the internet connection of this PC (a firewall can be the reason, too), then ' + $again)
        exit 1
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        $entry = $z.Entries | Where-Object { $_.Name -eq 'uv.exe' } | Select-Object -First 1
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($uv)) | Out-Null
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, "$uv.new", $true)
    } finally { $z.Dispose() }
    [IO.File]::Delete($uv)
    [IO.File]::Move("$uv.new", $uv)
    [IO.File]::Delete($zip)
}

# ------------------------------------------------------------------ Python

# Did Windows refuse to start a program? 5: access denied. 1260, 4551: a rule says which programs
# may run (Smart App Control is one).
$script:blocked = ''
function Set-Blocked($problem) {
    $e = $problem.Exception.GetBaseException()
    $code = $(if ($e -is [ComponentModel.Win32Exception]) { $e.NativeErrorCode } else { 0 })
    $script:blocked = $(if ($code -eq 5) { $NO_PROGRAMS } elseif ($code -in 1260, 4551) { $SMART } else { '' })
    if ($code) { Write-Log ('a program did not start: Windows error {0}' -f $code) }
}

# Does this Python start, with everything of it that the app uses? A copy that was cut off can
# have python.exe without the rest.
$uses = 'import ' +
    'argparse, asyncio, base64, bz2, cProfile, calendar, colorsys, concurrent.futures.process, ' +
    'configparser, csv, ctypes, dataclasses, datetime, decimal, difflib, email.message, ' +
    'encodings.idna, filecmp, fractions, functools, getpass, gettext, glob, graphlib, gzip, ' +
    'hashlib, hmac, html.parser, http.client, importlib.metadata, inspect, ipaddress, json, ' +
    'locale, logging.handlers, lzma, mimetypes, modulefinder, multiprocessing.spawn, ' +
    'multiprocessing.pool, optparse, pathlib, pickle, pickletools, pkgutil, platform, pprint, ' +
    'pstats, pyexpat, queue, quopri, random, runpy, secrets, select, selectors, shlex, shutil, ' +
    'socketserver, sqlite3, ssl, statistics, string, subprocess, sysconfig, tarfile, tempfile, ' +
    'textwrap, threading, timeit, tomllib, traceback, unicodedata, unittest.mock, urllib.request, ' +
    'uuid, winreg, xml.etree.ElementTree, zipfile, zoneinfo'
function Test-Python([string]$pyHome) {
    if (-not $pyHome) { return $false }
    foreach ($anew in $false, $true) {
        if ($anew) {
            # a compiled file that is cut short stops the import; Python makes them again
            try {
                foreach ($d in [IO.Directory]::GetDirectories((Join-Path $pyHome 'Lib'), '__pycache__', 'AllDirectories')) {
                    [IO.Directory]::Delete($d, $true)
                }
            } catch { }
        }
        try { & (Join-Path $pyHome 'python.exe') -I -c $uses 2>$null | Out-Null }
        catch {  # Windows did not start it: cut short, or not allowed
            Set-Blocked $_
            return $false
        }
        if ($LASTEXITCODE -eq 0) { return $true }
    }
    return $false
}

function Remove-Folder([string]$folder) {
    try {
        if (-not (Test-Path -LiteralPath $folder)) { return }
        foreach ($d in (New-Object IO.DirectoryInfo $folder).GetDirectories()) {
            if ($d.Attributes -band [IO.FileAttributes]::ReparsePoint) { $d.Delete() }  # uv's link: only the link
        }
        [IO.Directory]::Delete($folder, $true)
    } catch { }
}

# Beside the old one, and put in its place when it works. The old one goes back if that fails.
function Install-Python {
    $script:AllowMB -= $PYTHON_MB
    if (-not $offline) { Say ('Downloading Python (about {0} MB)...' -f $PYTHON_MB) }
    $env:UV_PYTHON_INSTALL_DIR = $pyNew
    foreach ($try in 1, 2) {
        Remove-Folder $pyNew
        try { & $uv python install 3.12 | Out-Host }
        catch { Set-Blocked $_ }
        $fresh = Find-ManagedPython $pyNew  # what counts: on a drive without links uv may end with an error after it is done
        if ($fresh -or $script:blocked) { break }
        $env:UV_SYSTEM_CERTS = '1'  # Windows' own list of certificates: see repair.py
    }
    $env:UV_PYTHON_INSTALL_DIR = $pyDir
    if (-not (Test-Python $fresh)) {
        Remove-Folder $pyNew
        if ($script:blocked) { Exit-Told $script:blocked }
        if ($offline) { Exit-Told ($OFFLINE_TEXT -f 'Python') }
        Say ('Python could not be downloaded. Check the internet connection of this PC (a firewall can be the reason, too), then ' + $again + ' Nothing was changed.')
        exit 1
    }
    $place = Join-Path $pyDir (Split-Path -Leaf $fresh)
    $aside = Join-Path $pyOld (Split-Path -Leaf $fresh)
    [IO.Directory]::CreateDirectory($pyDir) | Out-Null
    if (Test-Path -LiteralPath $place) {
        Remove-Folder $pyOld
        [IO.Directory]::CreateDirectory($pyOld) | Out-Null
        try { [IO.Directory]::Move($place, $aside) }
        catch { Exit-Told ('The library is open, or another program uses its files. Close it, then ' + $again + ' Nothing was changed.') }
    }
    try { [IO.Directory]::Move($fresh, $place) }
    catch {
        if (Test-Path -LiteralPath $aside) { [IO.Directory]::Move($aside, $place) }
        throw
    }
    return $place
}

# A repair that was cut off between those two steps left the library without Python.
function Restore-Python {
    $aside = Find-ManagedPython $pyOld
    if ($aside -and -not (Find-ManagedPython $pyDir)) {
        $place = Join-Path $pyDir (Split-Path -Leaf $aside)
        Remove-Folder $place
        [IO.Directory]::Move($aside, $place)
        Write-Log 'a repair was cut off: its old Python is back'
    }
}

# uv links "cpython-3.12-..." -> "cpython-3.12.16-..." with a junction (absolute target).
# After a move it may point at the OLD folder: re-point it at this library's real folder.
# Only uv uses it, and uv also works without it: a drive that has no junctions (exFAT) is no
# reason to stop. Deleting a junction removes only the link, never the folder it points to.
function Repair-PythonJunction([string]$PyHome) {
    $realName = Split-Path -Leaf $PyHome                               # cpython-3.12.16-windows-x86_64-none
    $linkName = $realName -replace '^(cpython-\d+\.\d+)\.\d+', '$1'    # cpython-3.12-windows-x86_64-none
    $link = Join-Path $pyDir $linkName
    try {
        if (Test-Path -LiteralPath $link) {
            $item = Get-Item -LiteralPath $link -Force -ErrorAction Stop
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                $target = [string]($item.Target | Select-Object -First 1)
                if ($target.TrimEnd('\') -ieq $PyHome) { return }
                Write-Log ("python junction '{0}' pointed at '{1}'; re-pointing at '{2}'" -f $linkName, $target, $PyHome)
            }
            elseif (Test-Path -LiteralPath (Join-Path $link 'python.exe')) { return }  # a real copy: fine
            [IO.Directory]::Delete($link, $false)  # the link, or the empty folder that Explorer makes of it
        }
        # -Target is a wildcard pattern in PS 5.1: escape [ ] * ? in the root path.
        $escaped = [Management.Automation.WildcardPattern]::Escape($PyHome)
        New-Item -ItemType Junction -Path $link -Target $escaped -ErrorAction Stop | Out-Null
    }
    catch {
        Write-Log ('no python junction here, going on without it: ' + $_.Exception.Message)
        # New-Item makes the folder before it turns it into a link: leave no empty folder behind
        try {
            $left = Get-Item -LiteralPath $link -Force -ErrorAction Stop
            if (-not ($left.Attributes -band [IO.FileAttributes]::ReparsePoint)) { [IO.Directory]::Delete($link, $false) }
        } catch { }
    }
}

# ------------------------------------------------------------------ Microsoft's C++ runtime

# A fresh Windows does not have it. vislib\vcruntime.py knows which files are needed, and takes them out
# of Microsoft's package: that needs no administrator.
function Repair-VcRuntime([string]$python) {
    $call = 'import sys; from vislib import vcruntime; sys.exit(vcruntime.main(sys.argv[1:]))'
    $lacking = @(& $python -P -c $call 2>$null)
    if ($lacking.Count -eq 0) { return }
    if ($script:AllowMB -lt $VC_MB) { Exit-OnlineNeeded $VC_MB }
    $script:AllowMB -= $VC_MB
    if (-not $offline) { Say ('Downloading Microsoft''s C++ runtime, which this Windows does not have (about {0} MB)...' -f $VC_MB) }
    $package = Join-Path $cache 'vc_redist.x64.exe'
    $got = Get-File @($VC_URL) $VC_SHA256 $package
    if ($got) {
        $lacking = @(& $python -P -c $call $package)
        $got = $LASTEXITCODE -eq 0
    }
    if (-not $got -or $lacking.Count) {
        Say ('Microsoft''s C++ runtime could not be put into the library. Install it from ' + $VC_PAGE +
            ' (Windows asks for an administrator), then ' + $again)
        exit 1
    }
    [IO.File]::Delete($package)
}

try {
    if ($Root.Contains(';')) { Exit-Told 'The library cannot start here: the path of its folder has a semicolon (;) in it. Rename that folder, then start again.' }
    if ($Root.Length -gt 126) { Exit-Told 'The library cannot start here: the path of its folder is too long for Windows. Move the folder closer to the top of the drive, then start again.' }
    Wait-ForOtherRepair
    if (Test-Path -LiteralPath $needFile) { [IO.File]::Delete($needFile) }
    if (-not $Installing -and -not (Test-Installed)) { Say $NOT_INSTALLED; exit 77 }
    $isCopy = Test-Path -LiteralPath (Join-Path $Root 'data\copy.json')
    if ($AllowMB) { Set-Proxy }

    # (1) Python
    Restore-Python
    $pyHome = Find-ManagedPython $pyDir
    if (-not (Test-Python $pyHome)) {
        Write-Log 'Python 3.12 in runtime\python is missing, or it does not start'
        if ($script:blocked) { Exit-Told $script:blocked }
        $getUv = -not (Test-Path -LiteralPath $uv)
        if ($getUv -and $isCopy) { Exit-Told $COPY }
        $need = $PYTHON_MB + $(if ($getUv) { $UV_MB } else { 0 })
        if ($AllowMB -lt $need) { Exit-OnlineNeeded $need }
        if ($getUv) { Install-Uv }
        $pyHome = Install-Python
    }
    Remove-Folder $pyNew
    Remove-Folder $pyOld
    Repair-PythonJunction $pyHome
    $python = Join-Path $pyHome 'python.exe'

    # (2) Microsoft's C++ runtime
    if (-not $isCopy) { Repair-VcRuntime $python }

    # (3) the packages; a second time when uv.exe was what they lacked
    foreach ($time in 1, 2) {
        $more = @('--allow-mb', [string]$AllowMB)
        if ($Force) { $more += '--force' }
        if ($Kind) { $more += '--kind', $Kind }
        if ($Installing) { $more += '--installing' }
        $out = @(& $python -P -m vislib.repair @more)
        $code = $LASTEXITCODE
        if ($code -ne 2 -or (Test-Path -LiteralPath $uv)) { break }
        Install-Uv
    }
    if ($code -eq 2) { Exit-OnlineNeeded ([long](([string]$out[-1]) -split '=')[1]) }
    if ($code -eq 0) { Write-Log ('ok, root ' + $Root) }
    elseif ($code -notin 1, 76) { Say ('The work on the packages broke off ({0}).' -f $code); exit 1 }
    exit $code
}
catch {
    Say ('It did not work: ' + $_.Exception.Message)
    exit 1
}
