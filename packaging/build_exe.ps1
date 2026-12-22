param(
    [string]$Python = "",
    [switch]$SkipInstall,
    [switch]$Zip
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not $Python) {
    if (Test-Path "$Root\.venv\Scripts\python.exe") {
        $Python = "$Root\.venv\Scripts\python.exe"
    } else {
        $Python = "python"
    }
}

Write-Host "Python: $Python"
& $Python -c "import sys; print(sys.version)"
& $Python -c "import PySide6; print('PySide6', PySide6.__version__)"

if (-not $SkipInstall) {
    Write-Host "Installing runtime and packaging dependencies..."
    $ErrorActionPreference = "Continue"
    & $Python -m pip install -r requirements.txt "pyinstaller>=6.10,<7"
    $code = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($code -ne 0) { throw "pip install failed" }
}

# Only remove this project's build outputs; never touch user documents.
foreach ($dir in @("$Root\build", "$Root\dist")) {
    $full = [System.IO.Path]::GetFullPath($dir)
    if (-not $full.StartsWith([System.IO.Path]::GetFullPath($Root))) {
        throw "Refusing to delete outside project: $full"
    }
    if (Test-Path $full) { Remove-Item -LiteralPath $full -Recurse -Force }
}

$pyiArgs = @(
    "-m", "PyInstaller", "packaging\docclean.spec", "--noconfirm", "--clean",
    "--distpath", "$Root\dist", "--workpath", "$Root\build"
)
# Windows PowerShell 5 counts any native stderr (PyInstaller INFO logs) as an
# ErrorRecord under ErrorActionPreference=Stop.  Let the tool finish and decide
# success by its real exit code instead.
$ErrorActionPreference = "Continue"
& $Python @pyiArgs 2>&1 | ForEach-Object { Write-Host "$_" }
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($code -ne 0) { throw "PyInstaller failed (exit $code)" }

$exe = "$Root\dist\DocCleanStudio\DocCleanStudio.exe"
if (-not (Test-Path $exe)) { throw "EXE not found: $exe" }
Write-Host "Built: $exe"

if ($Zip) {
    $zip = "$Root\dist\DocCleanStudio-windows-x64.zip"
    if (Test-Path $zip) { Remove-Item -LiteralPath $zip -Force }
    Compress-Archive -Path "$Root\dist\DocCleanStudio\*" -DestinationPath $zip
    Write-Host "Zipped: $zip"
}
Write-Host "Run the EXE from dist\DocCleanStudio; do not move the EXE alone."
