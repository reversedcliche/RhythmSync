# Builds dist\RhythmSync-Setup.exe. Needs Inno Setup 6 and any Python 3.13 with pip.
# Downloads the embeddable Python from python.org and the packages in requirements.txt from PyPI (kept in dist\cache).
param([string]$PythonVersion = '3.13.17')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot; $dist = Join-Path $root 'dist'; $cache = Join-Path $dist 'cache'
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") |
  Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 was not found: winget install JRSoftware.InnoSetup' }
$version = [regex]::Match([IO.File]::ReadAllText("$root\yarg_gui2.py"), '(?m)^GUI_VERSION = "([^"]+)"').Groups[1].Value
New-Item -ItemType Directory -Force $cache | Out-Null
foreach ($d in 'app', 'python') { if (Test-Path "$dist\$d") { Remove-Item -Recurse -Force "$dist\$d" } }

# the program: only files that git tracks, without the parts for building and for running from source
Push-Location $root
$files = git -c core.quotepath=off ls-files | Where-Object { $_ -notmatch '^(packaging|docs|\.git)' -and $_ -notin 'setup.bat', 'start_gui.bat', 'requirements.txt' }
Pop-Location
foreach ($f in $files) {
  $to = Join-Path "$dist\app" $f
  New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
  Copy-Item "$root\$f" $to
}

# Python. Without its ._pth file it reads environment variables and finds the program's modules as usual
$zip = "$cache\python-$PythonVersion-embed-amd64.zip"
if (-not (Test-Path $zip)) { Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" -OutFile $zip -UseBasicParsing }
$sig = $null
Expand-Archive $zip "$dist\python"
$sig = Get-AuthenticodeSignature "$dist\python\python.exe"
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') { throw 'python.exe is not signed by the Python Software Foundation' }
Remove-Item "$dist\python\python*._pth"
$site = "$dist\python\Lib\site-packages"
# pip is included so that the setup page can update yt-dlp
py -3.13 -m pip install --disable-pip-version-check --no-compile --only-binary=:all: --python-version 3.13 --platform win_amd64 --cache-dir "$cache\pip" --target $site -r "$root\requirements.txt" pip
if ($LASTEXITCODE) { throw 'pip failed' }
Copy-Item "$root\python_paths.py" "$site\sitecustomize.py"
# parts that only tests need
Get-ChildItem $site -Recurse -Directory -Filter tests | Sort-Object { $_.FullName.Length } -Descending | Remove-Item -Recurse -Force
if (Test-Path "$site\bin") { Remove-Item -Recurse -Force "$site\bin" }
# yt-dlp.exe that finds python.exe by its own place, so it works wherever RhythmSync is installed
$env:PYTHONNOUSERSITE = '1'
& "$dist\python\python.exe" -c "import sys; from pip._vendor.distlib.scripts import ScriptMaker as S; m = S(None, sys.argv[1]); m.executable = r'<launcher_dir>\..\python.exe'; m.variants = {''}; print(m.make('yt-dlp = yt_dlp:main'))" "$dist\python\Scripts"
if ($LASTEXITCODE) { throw 'yt-dlp.exe could not be made' }
& "$dist\python\Scripts\yt-dlp.exe" --version
if ($LASTEXITCODE) { throw 'yt-dlp.exe does not run' }
Get-ChildItem "$dist\python", "$dist\app" -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

# the credits name everything in the installer, and all licence texts go along
py -3.13 "$PSScriptRoot\credits.py" bundle $dist
if ($LASTEXITCODE) { throw 'the credits are not complete' }

& $iscc /Qp "/DAppVersion=$version" "$PSScriptRoot\rhythmsync.iss"
if ($LASTEXITCODE) { throw 'Inno Setup failed' }
Get-Item "$dist\RhythmSync-Setup.exe" | Select-Object Name, @{ n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } }
