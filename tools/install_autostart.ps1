<#
Register the host-side service that /monitor drives, so it comes back after a reboot without
anyone opening a terminal (SCRUM-64 follow-up).

    powershell -ExecutionPolicy Bypass -File tools\install_autostart.ps1            # install
    powershell -ExecutionPolicy Bypass -File tools\install_autostart.ps1 -Uninstall # remove
    powershell -ExecutionPolicy Bypass -File tools\install_autostart.ps1 -Status    # show state

Only the ENGINE is registered here, on purpose. The engine is the button-box behind the monitor
(it spawns the chain and starts/stops the merge-watcher and kb-sync daemons), so it is the one
process that cannot be started from the page itself - everything else already has a button.
Registering the daemons too would take that choice away from whoever is watching the board.

The task runs at logon as the current user (no admin, no stored password) because the agents need
this user's git credentials, Docker context and workspaces.

NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads .ps1 as ANSI, so a UTF-8 emoji or
an em dash here becomes a parse error rather than a character.
#>
param([switch]$Uninstall, [switch]$Status)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Python)) { $Python = Join-Path $Root ".venv\Scripts\python.exe" }
$TaskName = "Olympus-Engine"

if ($Status) {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) {
        $info = Get-ScheduledTaskInfo -TaskName $TaskName
        Write-Output ("[ok] {0} registered - state: {1}, last run: {2}, result: {3}" -f `
            $TaskName, $t.State, $info.LastRunTime, $info.LastTaskResult)
    } else {
        Write-Output ("[--] {0} is not registered" -f $TaskName)
    }
    return
}

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output ("[ok] removed {0}" -f $TaskName)
    } else {
        Write-Output ("[--] {0} was not registered" -f $TaskName)
    }
    return
}

$action = New-ScheduledTaskAction -Execute $Python -Argument "run_engine.py" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# RestartCount: a crashed engine comes back by itself instead of silently leaving the board dead
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Olympus host engine - serves the /monitor control API (run/stop chain, daemons, KB sync)" | Out-Null

Write-Output ("[ok] registered {0} (starts at logon, restarts up to 3x on crash)" -f $TaskName)
Write-Output ("     python : {0}" -f $Python)
Write-Output ("     cwd    : {0}" -f $Root)
Write-Output ("     log    : {0}" -f (Join-Path $Root "logs\engine.out"))
Write-Output "     check  : powershell -ExecutionPolicy Bypass -File tools\install_autostart.ps1 -Status"
