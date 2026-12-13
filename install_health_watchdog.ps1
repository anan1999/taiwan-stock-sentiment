param(
    [string]$Root = $PSScriptRoot,
    [Parameter(Mandatory = $true)][string]$Pythonw,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
$rootPath = (Get-Item -LiteralPath $Root -ErrorAction Stop).FullName
$pythonPath = (Get-Item -LiteralPath $Pythonw -ErrorAction Stop).FullName
$monitor = Join-Path $rootPath 'health_notifications.py'
if (-not (Test-Path -LiteralPath $monitor -PathType Leaf) -or
    [IO.Path]::GetFileName($pythonPath) -ine 'pythonw.exe' -or
    $rootPath.Contains('"') -or $pythonPath.Contains('"')) {
    throw 'Expected a project directory and pythonw.exe'
}
$taskName = 'TaiwanStockSentimentHealth'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$arguments = '-B "' + $monitor + '" --check'
$start = (Get-Date).Date.AddHours((Get-Date).Hour).AddMinutes(10)
while ($start -le (Get-Date)) { $start = $start.AddMinutes(30) }
$plan = [ordered]@{
    TaskName=$taskName; Execute=$pythonPath; Arguments=$arguments
    Start=$start.ToString('o'); IntervalMinutes=30; AtLogon=$true
    UserId=$sid; LogonType='Interactive'; RunLevel='Limited'
    NativeConfigChanged=$false; Apply=[bool]$Apply
}
if (-not $Apply) { $plan | ConvertTo-Json; return }
$existing = @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskName -ceq $taskName -and $_.TaskPath -eq '\' })
if ($existing) {
    if ($existing.Actions.Count -ne 1 -or
        $existing.Actions[0].Execute -ine $pythonPath -or
        $existing.Actions[0].Arguments -cne $arguments -or
        $existing.Principal.UserId -ne $sid) {
        throw 'Existing task does not match this project; preserved unchanged'
    }
}
$action = New-ScheduledTaskAction -Execute $pythonPath -Argument $arguments -WorkingDirectory $rootPath
$triggers = @(
    (New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Minutes 30)),
    (New-ScheduledTaskTrigger -AtLogOn -User $sid)
)
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$registration = @{
    TaskName=$taskName; TaskPath='\'; Action=$action; Trigger=$triggers
    Principal=$principal; Settings=$settings
    Description='Local stock sentiment automation health checks; no model calls.'
}
if ($existing.Count -eq 1) { $registration.Force = $true }
$null = Register-ScheduledTask @registration
$plan | ConvertTo-Json
