param([Parameter(Mandatory)][string]$Python)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object Windows.Forms.Form
$form.Text = 'Flowinone 控制台'
$form.StartPosition = 'CenterScreen'
$form.Font = New-Object Drawing.Font('Microsoft JhengHei UI', 10)
$form.ClientSize = New-Object Drawing.Size(570, 470)
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$status = New-Object Windows.Forms.Label
$status.SetBounds(20, 14, 530, 78)
$status.Text = '正在檢查服務…'
$form.Controls.Add($status)
$output = New-Object Windows.Forms.TextBox
$output.SetBounds(20, 288, 530, 164)
$output.Multiline = $true
$output.ReadOnly = $true
$output.ScrollBars = 'Vertical'
$form.Controls.Add($output)

function Invoke-FlowCommand([string]$Command) {
    if ($script:pending) { return }
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $Python
    $start.Arguments = "-X utf8 ""$PSScriptRoot\flow_control.py"" $Command"
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.Encoding]::UTF8
    $start.StandardErrorEncoding = [Text.Encoding]::UTF8
    $script:pending = [Diagnostics.Process]::Start($start)
    $script:stdout = $script:pending.StandardOutput.ReadToEndAsync()
    $script:stderr = $script:pending.StandardError.ReadToEndAsync()
    $script:current = $Command
    if ($Command -ne 'status') { $output.Text = "正在執行 $Command…" }
    foreach ($button in $form.Controls) {
        if ($button -is [Windows.Forms.Button]) { $button.Enabled = $false }
    }
}

function Add-FlowButton($Text, $Command, $X, $Y) {
    $button = New-Object Windows.Forms.Button
    $button.SetBounds($X, $Y, 130, 36)
    $button.Text = $Text
    $button.Tag = $Command
    $button.Add_Click({
        if ($this.Tag -eq 'browser') {
            Start-Process 'http://127.0.0.1:5894'
        } else {
            Invoke-FlowCommand $this.Tag
        }
    })
    $form.Controls.Add($button)
}

foreach ($row in 0, 1) {
    $label = New-Object Windows.Forms.Label
    $label.SetBounds(20, (100 + 46 * $row), 125, 32)
    $label.Text = @('Flowinone', 'Eagle')[$row]
    $form.Controls.Add($label)
    $prefix = @('', 'eagle ')[$row]
    Add-FlowButton '啟動' ($prefix + 'start') 152 (94 + 46 * $row)
    Add-FlowButton '停止' ($prefix + 'stop') 286 (94 + 46 * $row)
    Add-FlowButton '重新啟動' ($prefix + 'restart') 420 (94 + 46 * $row)
}
Add-FlowButton '全部啟動' 'all start' 20 186
Add-FlowButton '全部停止' 'all stop' 152 186
Add-FlowButton '更新狀態' 'status' 286 186
Add-FlowButton '查看紀錄' 'logs' 420 186
Add-FlowButton '開啟 Flowinone' 'browser' 20 232
Add-FlowButton '設定排程' 'setup' 152 232

$timer = New-Object Windows.Forms.Timer
$timer.Interval = 200
$timer.Add_Tick({
    if (!$script:pending -or !$script:pending.HasExited) { return }
    $result = ($script:stdout.Result + $script:stderr.Result).Trim()
    $script:pending.Dispose()
    $script:pending = $null
    if ($script:current -eq 'status') {
        $status.Text = $result
    } else {
        $output.Lines = [string[]]($result -split "\r?\n")
    }
    foreach ($button in $form.Controls) {
        if ($button -is [Windows.Forms.Button]) { $button.Enabled = $true }
    }
    if ($script:current -notin @('status', 'logs')) { Invoke-FlowCommand 'status' }
})
$form.Add_Shown({ Invoke-FlowCommand 'status' })
$timer.Start()
try { [Windows.Forms.Application]::Run($form) }
finally { $timer.Dispose(); $form.Dispose() }
