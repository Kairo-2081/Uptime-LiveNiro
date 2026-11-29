<#
.SYNOPSIS
  Keeps WSL (and the Run live launcher inside it) running whenever you are logged in.

.DESCRIPTION
  Windows stops WSL a few seconds after the last window closes, which takes the launcher
  down with it. This registers a scheduled task that starts at log-on, attaches to WSL
  without a window (liveniro-keeper hold) and restarts itself if it ever stops.

  -KeepAwakeOnPower also stops the laptop sleeping while it is plugged in, including
  with the lid closed. On battery nothing changes, so the battery is never drained.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File windows\install.ps1
  powershell -ExecutionPolicy Bypass -File windows\install.ps1 -KeepAwakeOnPower
  powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Uninstall
#>
param(
    [string]$Distro = "Ubuntu",
    [switch]$KeepAwakeOnPower,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$TaskName = "LiveNiro Keeper"

function Say($text) { Write-Host "==> $text" -ForegroundColor Cyan }

if ($Uninstall) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Say "Removed the '$TaskName' task. WSL now stops again when you close Ubuntu."
    return
}

# 1. The distro must exist and have the keeper installed (wsl/install.sh).
$distros = (wsl.exe --list --quiet) -replace "`0", "" | ForEach-Object { $_.Trim() } | Where-Object { $_ }
if ($distros -notcontains $Distro) {
    throw "No WSL distro called '$Distro'. Installed: $($distros -join ', '). Use -Distro <name>."
}
wsl.exe -d $Distro -u root -- test -x /usr/local/bin/liveniro-keeper
if ($LASTEXITCODE -ne 0) {
    throw "The keeper isn't installed in $Distro yet. In Ubuntu, run: bash wsl/install.sh"
}

# 2. A task that holds WSL open at log-on, with no window.
Say "Registering the '$TaskName' task (runs when you log in)"
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\conhost.exe" `
    -Argument "--headless $env:SystemRoot\System32\wsl.exe -d $Distro -u root -- /usr/local/bin/liveniro-keeper hold"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Keeps WSL and the LiveNiro Run live launcher running." -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Say "Started. WSL now stays on while you are logged in."

# 3. Optional: no sleep while plugged in.
if ($KeepAwakeOnPower) {
    Say "Plugged in: never sleep, never hibernate, and closing the lid does nothing"
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
    powercfg /setactive SCHEME_CURRENT
    Say "On battery the laptop still sleeps as before."
}

Start-Sleep -Seconds 8
Say "What the keeper sees:"
wsl.exe -d $Distro -u root -- /usr/local/bin/liveniro-keeper status
