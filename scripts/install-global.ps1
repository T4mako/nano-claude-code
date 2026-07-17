param(
    [switch]$NoPath
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")

$PythonExe = $null
$PythonArgs = @()

if (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonExe = "py"
    $PythonArgs = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonExe = "python"
} else {
    throw "Python was not found. Install Python 3.10+ and try again."
}

Write-Host "[ncc] Installing from $ProjectRoot"
& $PythonExe @PythonArgs -m pip install --user -e "$ProjectRoot"

$UserBase = (& $PythonExe @PythonArgs -m site --user-base).Trim()
$ScriptsDir = Join-Path $UserBase "Scripts"

if (-not (Test-Path $ScriptsDir)) {
    throw "Python user Scripts directory was not found: $ScriptsDir"
}

if (-not $NoPath) {
    $UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $UserPath) {
        $UserPath = ""
    }

    $NeedAdd = $true
    foreach ($Part in ($UserPath -split ";")) {
        if ($Part.Trim().TrimEnd("\") -ieq $ScriptsDir.TrimEnd("\")) {
            $NeedAdd = $false
            break
        }
    }

    if ($NeedAdd) {
        $NewUserPath = if ($UserPath.Trim()) { "$UserPath;$ScriptsDir" } else { $ScriptsDir }
        [Environment]::SetEnvironmentVariable("Path", $NewUserPath, "User")
        Write-Host "[ncc] Added to user PATH: $ScriptsDir"
    } else {
        Write-Host "[ncc] PATH already contains: $ScriptsDir"
    }

    if (-not (($env:Path -split ";") | Where-Object { $_.Trim().TrimEnd("\") -ieq $ScriptsDir.TrimEnd("\") })) {
        $env:Path = "$env:Path;$ScriptsDir"
    }
}

$NccExe = Join-Path $ScriptsDir "ncc.exe"
if (Test-Path $NccExe) {
    Write-Host "[ncc] Installed successfully."
    Write-Host "[ncc] Open a new terminal, then run: ncc"
} else {
    Write-Warning "ncc.exe was not found in $ScriptsDir. Check the pip install output above."
}
