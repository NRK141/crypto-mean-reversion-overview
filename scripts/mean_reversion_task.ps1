param(
    [Parameter(Mandatory=$true)]
    [ValidateSet('install','start','status','stop','uninstall')][string]$Mode,
    [switch]$Interactive
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$task = 'Coinbase Crypto Mean Reversion Live'
$python = Join-Path $root '.venv\Scripts\python.exe'
$engine = Join-Path $root 'live_engine.py'
$watchdog = Join-Path $root 'live_watchdog.py'
$data = Join-Path $root 'data'
$stopFlag = Join-Path $data 'stop_live_requested.flag'
Set-Location -LiteralPath $root
if (!(Test-Path -LiteralPath $python)) { throw 'Run setup_live.cmd first.' }
New-Item -ItemType Directory -Path $data -Force | Out-Null
function Get-MRTask { Get-ScheduledTask -TaskName $task -TaskPath '\' -ErrorAction SilentlyContinue }
function Request-MRStop {
    # Never kill the child or cancel orders to stop supervision.
    New-Item -ItemType File -Path $stopFlag -Force | Out-Null
    if (Get-MRTask) { Disable-ScheduledTask -TaskName $task -TaskPath '\' | Out-Null }
    Write-Host 'Stop requested: new entries blocked; existing positions continue to be managed until verified flat.'
    Write-Host 'If the runner is not running, verify Coinbase positions/orders manually. Do not force-stop an active runner.'
}
if ($Mode -ne 'status') {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principalCheck = [Security.Principal.WindowsPrincipal]::new($identity)
    if (!$principalCheck.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Open PowerShell as Administrator for this operation.' }
}
switch ($Mode) {
    'install' {
        if (!(Test-Path -LiteralPath $watchdog)) { throw 'Missing watchdog source.' }
        if (Get-MRTask) { throw 'Task already exists. Stop it gracefully and uninstall it before reinstalling.' }
        $action = New-ScheduledTaskAction -Execute $python -Argument ('-u "' + $watchdog + '"') -WorkingDirectory $root
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2)
        $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        if ($Interactive) { throw 'Interactive installation retired. Use default passwordless S4U.' }
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $trigger.Delay = 'PT1M'
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
        $definition = New-ScheduledTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'Mean reversion live watchdog (passwordless S4U background)'
        $definition.Settings.Enabled = $false
        Register-ScheduledTask -TaskName $task -TaskPath '\' -InputObject $definition | Out-Null
        Disable-ScheduledTask -TaskName $task -TaskPath '\' | Out-Null
        Write-Host 'Installed DISABLED. Run check_live_connection.cmd, enable live config explicitly, then start_unattended_task.cmd.'
    }
    'start' {
        $t=Get-MRTask
        if (!$t) { throw 'Install the unattended task first.' }
        if ($t.State -eq 'Running') { throw 'Task already running; wait for a requested stop to complete.' }
        $cfg=Get-Content -LiteralPath (Join-Path $root 'live_config.json') -Raw | ConvertFrom-Json
        if ($cfg.enable_live -ne $true -or $cfg.dedicated_portfolio_confirmed -ne $true) { throw 'Explicit live opt-in and portfolio confirmation required.' }
        & $python $engine doctor
        if ($LASTEXITCODE -ne 0) { throw 'Authenticated diagnostic failed. Task not started.' }
        if (Test-Path -LiteralPath $stopFlag) { Remove-Item -LiteralPath $stopFlag }
        Enable-ScheduledTask -TaskName $task -TaskPath '\' | Out-Null
        Start-ScheduledTask -TaskName $task -TaskPath '\'
        Write-Host 'Start requested. Verify status_unattended_task.cmd and live.log. Existing halt flag is preserved.'
    }
    'status' {
        $t=Get-MRTask
        if ($t) {
            $t | Select-Object TaskName, State, @{Name='LogonType';Expression={$_.Principal.LogonType}}, @{Name='RunLevel';Expression={$_.Principal.RunLevel}} | Format-List
            Get-ScheduledTaskInfo -TaskName $task -TaskPath '\' | Select-Object LastRunTime,LastTaskResult,NextRunTime,NumberOfMissedRuns | Format-List
        } else { Write-Host 'Task not installed.' }
        Write-Host "Graceful stop requested: $(Test-Path -LiteralPath $stopFlag)"
        & $python $engine status
        foreach($file in @('live_watchdog.log','live.log')) {
            $path=Join-Path $data $file
            if (Test-Path -LiteralPath $path) { Write-Host "--- $file ---"; Get-Content -LiteralPath $path -Tail 12 }
        }
    }
    'stop' { Request-MRStop }
    'uninstall' {
        $t=Get-MRTask
        if (!$t) { Write-Host 'Task not installed.'; break }
        if ($t.State -eq 'Running') { throw 'Request graceful stop and wait for completion before uninstalling.' }
        # An independent/manual child may still exist; never kill it.
        Unregister-ScheduledTask -TaskName $task -TaskPath '\' -Confirm:$false
        Write-Host 'Task removed; credentials, database, and logs preserved.'
    }
}
