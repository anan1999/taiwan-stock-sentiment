param(
    [Parameter(Mandatory = $true)]
    [string]$PayloadPath
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$group = 'tss-health'
$disabledSettings = @('DisabledForApplication', 'DisabledForUser', 'DisabledByGroupPolicy', 'DisabledByManifest')
$result = [ordered]@{ status = 'error'; setting = $null; history_match = $false }

try {
    $payloadFile = Get-Item -LiteralPath $PayloadPath
    if ($payloadFile.Length -gt 8192) {
        throw 'Invalid toast payload'
    }
    $payload = Get-Content -Raw -Encoding UTF8 -LiteralPath $PayloadPath | ConvertFrom-Json
    if ($null -eq $payload -or $payload.tag -isnot [string] -or
        $payload.tag -cnotmatch '\Atss[0-9a-f]{12}\z' -or
        $payload.message -isnot [string] -or
        $payload.message.Length -lt 1 -or $payload.message.Length -gt 512) {
        throw 'Invalid toast payload'
    }

    $app = Get-StartApps |
        Where-Object { $_.AppID -eq $appId } |
        Select-Object -First 1
    if ($null -eq $app) {
        $result.status = 'unavailable'
    }
    else {
        $null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
        $null = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]
        $null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
        $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app.AppID)
        try {
            $setting = $notifier.get_Setting().ToString()
            if ($setting -ceq 'Enabled' -or $setting -cin $disabledSettings) {
                $result.setting = $setting
            }
        }
        catch {
            $result.setting = $null
        }

        if ($result.setting -cin $disabledSettings) {
            $result.status = 'disabled'
        }
        else {
            $xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
            $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/></binding></visual><audio silent="true"/></toast>')
            $text = $xml.GetElementsByTagName('text')
            $null = $text.Item(0).AppendChild($xml.CreateTextNode('股感觀測站'))
            $null = $text.Item(1).AppendChild($xml.CreateTextNode($payload.message))
            $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
            $toast.Tag = $payload.tag
            $toast.Group = $group
            $notifier.Show($toast)
            $result.status = 'accepted'

            try {
                $history = [Windows.UI.Notifications.ToastNotificationManager]::History
                foreach ($notification in $history.GetHistory($app.AppID)) {
                    if ($notification.Group -ceq $group -and $notification.Tag -ceq $payload.tag) {
                        $result.history_match = $true
                        break
                    }
                }
            }
            catch {
                $result.history_match = $false
            }
        }
    }
}
catch {
    $result.status = 'error'
}
$result | ConvertTo-Json -Compress
