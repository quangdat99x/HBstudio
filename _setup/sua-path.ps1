# Puts this Tool folder's ffmpeg (video-cutter-portable\ffmpeg) on the user PATH and drops the entry of an old,
# no longer existing Tool folder. Other PATH entries are kept as they are. -DryRun only prints the result.
param([switch]$DryRun)

$ErrorActionPreference = 'Stop'

$ToolDir = Split-Path -Parent $PSScriptRoot
$Ffmpeg  = Join-Path $ToolDir 'video-cutter-portable\ffmpeg'
if (-not (Test-Path (Join-Path $Ffmpeg 'ffmpeg.exe'))) { throw "ffmpeg.exe not found in $Ffmpeg" }

# Raw value (%VAR% not expanded), so writing it back does not change the other entries.
$Key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
try {
    $old = [string]$Key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
    $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
    if ($Key.GetValueNames() -contains 'Path') { $kind = $Key.GetValueKind('Path') }

    $keep = @()
    foreach ($e in ($old -split ';')) {
        $t = $e.Trim().TrimEnd('\')
        if (-not $t -or $t -ieq $Ffmpeg) { continue }
        if ($t -match '\\video-cutter-portable\\ffmpeg$' -and -not (Test-Path $t)) {
            Write-Host "  bo   $t"
            continue
        }
        $keep += $e
    }
    $new = ($keep + $Ffmpeg) -join ';'
    Write-Host "  co   $Ffmpeg"

    if ($DryRun) { Write-Host "  (DryRun) PATH: $($keep.Count + 1) muc, kieu $kind"; return }
    if ($new -cne $old) {
        $Key.SetValue('Path', $new, $kind)
        if ([string]$Key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') -cne $new) { throw 'PATH was not saved' }
        # Setting any user variable through .NET tells running programs that the environment changed.
        [Environment]::SetEnvironmentVariable('TOOL_PATH_REFRESH', '1', 'User')
        [Environment]::SetEnvironmentVariable('TOOL_PATH_REFRESH', $null, 'User')
        Write-Host '  OK   da sua PATH'
    } else {
        Write-Host '  OK   PATH da dung'
    }
} finally {
    $Key.Close()
}
