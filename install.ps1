# Install bbtui for the current user on Windows.
#
#   .\install.ps1                  download the latest release
#   .\install.ps1 dist\bbtui.exe   install a local build
#
# BBTUI_INSTALL_DIR overrides the target directory (default %LOCALAPPDATA%\Programs\bbtui).

function Install-Bbtui([string]$Binary) {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # the progress bar slows downloads in Windows PowerShell
    $releases = 'https://github.com/grietzercs/bitbucket-tui/releases/latest/download'
    $asset = 'bbtui-windows-x86_64.exe'
    $dir = if ($env:BBTUI_INSTALL_DIR) { $env:BBTUI_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\bbtui' }
    $exe = Join-Path $dir 'bbtui.exe'
    $new = Join-Path $dir 'bbtui-new.exe'

    if (-not [Environment]::Is64BitOperatingSystem) { throw 'bbtui install: error: 64-bit Windows is required' }
    New-Item -ItemType Directory -Force $dir | Out-Null
    try {
        if ($Binary) {
            Copy-Item $Binary $new
        } else {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            Write-Host "Downloading $asset"
            Invoke-WebRequest -UseBasicParsing "$releases/$asset" -OutFile $new
            $sums = Join-Path $dir 'SHA256SUMS'
            Invoke-WebRequest -UseBasicParsing "$releases/SHA256SUMS" -OutFile $sums
            $expected = Get-Content $sums | Where-Object { $_.EndsWith("  $asset") } | ForEach-Object { $_.Split(' ')[0] }
            Remove-Item $sums
            if ((Get-FileHash $new -Algorithm SHA256).Hash -ne $expected) { throw "checksum mismatch for $asset" }
        }
        $version = & $new --version
        if ($LASTEXITCODE -ne 0) { throw 'the executable does not run on this system' }
        try { Move-Item -Force $new $exe } catch { throw "cannot replace $exe; close bbtui and try again" }
    } catch {
        Remove-Item -Force -ErrorAction SilentlyContinue $new
        throw "bbtui install: error: $_"
    }
    Write-Host "Installed $version to $exe"

    # Read the raw registry value so that entries such as %USERPROFILE%\bin stay unexpanded.
    $path = (Get-Item 'HKCU:\Environment').GetValue('Path', '', 'DoNotExpandEnvironmentNames')
    if ($path.Split(';') -notcontains $dir) {
        Set-ItemProperty 'HKCU:\Environment' Path "$dir;$path" -Type ExpandString
        # Setting any variable through .NET tells running programs to reload the environment.
        [Environment]::SetEnvironmentVariable('BBTUI_PATH_REFRESH', '1', 'User')
        [Environment]::SetEnvironmentVariable('BBTUI_PATH_REFRESH', $null, 'User')
        Write-Host "Added $dir to PATH; open a new terminal to use bbtui"
    }
    if ($env:Path.Split(';') -notcontains $dir) { $env:Path = "$dir;$env:Path" }

    & $exe --check
    if ($LASTEXITCODE -ne 0) { Write-Warning 'bbtui install: install the programs listed above to use those features' }
    $global:LASTEXITCODE = 0
}

Install-Bbtui @args
