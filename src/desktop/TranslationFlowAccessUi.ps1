Set-StrictMode -Version Latest

function Copy-DiagnosticSummary([string]$Text) {
    [Windows.Clipboard]::SetText($Text)
}

function Start-DesktopAccess([ValidateSet('login','check','diagnostics')][string]$Action) {
    if ($script:IsRunning -or $null -ne $script:AccessBridge) { return }
    $localOnly = $Action -eq 'diagnostics'
    if ($localOnly) { $DiagnosticsText.Text = '正在检查本机工具和保存位置…' }
    $script:AccessAction = $Action
    $script:AccessWait = $null
    $script:AccessCancelled = $false
    if (-not $localOnly) { $PreparationText.Visibility = 'Visible' }
    $script:AccessLines.Clear()
    $InputErrorText.Text = ''
    try {
        $script:AccessBridge = New-Object TranslationFlow.ProcessBridge
        $python = Resolve-TranslationPython
        if ($Action -eq 'login') {
            $PreparationText.Text = '正在打开官方登录页面，请在浏览器完成。无需向本程序提供账号密码。'
            $script:AccessBridge.StartCodexLogin($python, $ProjectRoot)
        } else {
            if (-not $localOnly) { $PreparationText.Text = '正在检查本地工具和服务响应，尚未开始处理文件…' }
            $mode = Get-SelectedTaskMode
            $checkMode = $(if ($mode -eq 'media_repackage') { 'repackage' } elseif ($mode -eq 'picture_only') { 'picture' } elseif ($mode -eq 'translation_picture_final') { 'full' } elseif ($mode -eq 'srt_translation') { 'srt' } else { 'video' })
            if ($mode -eq 'super_resolution') { $checkMode = 'sr' }
            if ($mode -eq 'translation_super_resolution') { $checkMode = 'translation_sr' }
            if ($checkMode -eq 'srt' -and @($script:SelectedFiles | Where-Object { [IO.Path]::GetExtension($_) -ine '.srt' }).Count) { $checkMode='video' }
            $settings = $(if ($localOnly) { [pscustomobject]@{Id=[string]$ProviderBox.SelectedItem.Tag;Model='local'} }
                elseif ($checkMode -in @('repackage','picture','sr')) { [pscustomobject]@{Id='codex';Model='cli-default'} } else { Get-SelectedProviderSettings })
            $endpoint = ''; $cap = ''
            if (-not $localOnly -and $settings.Id -notin @('codex','deepseek')) { $endpoint=[string]$settings.EndpointProfile; $cap=[string]$settings.MaxOutputTokens }
            $key = $(if ($localOnly) { '' } else { $ApiKeyBox.Password })
            $script:AccessBridge.StartReadiness($python, $ProjectRoot, $checkMode, $settings.Id,
                $settings.Model, $endpoint, $cap, (Get-TaskToolRoot), $key, (Get-TaskJasnaPath), $script:CurrentWhisperAModel, $OutputDirectoryBox.Text, $script:CurrentAsrMode, $localOnly)
        }
        Set-InputEnabled $false
    } catch {
        if ($null -ne $script:AccessBridge) { $script:AccessBridge.Dispose() }
        $script:AccessBridge=$null
        if ($localOnly) {
            $DiagnosticsText.Text='请在本地工具中指定可启动的 Python 3.12 python.exe，检查工具路径后重新检测。'
            return
        }
        $InputErrorText.Text="无法开始检查：$($_.Exception.Message)"
        $PreparationText.Text='尚未开始处理文件，请修正提示后重试。'
        Set-InputEnabled $true
        return
    }
    $script:AccessTimer = New-Object System.Windows.Threading.DispatcherTimer
    $script:AccessTimer.Interval=[TimeSpan]::FromMilliseconds(200)
    $script:AccessTimer.Add_Tick({
        if ($null -eq $script:AccessBridge) { return }
        $line=''
        while ($script:AccessBridge.TryGetOutput([ref]$line)) { [void]$script:AccessLines.Add($line) }
        while ($script:AccessBridge.TryGetError([ref]$line)) {
            if ($script:AccessAction -ne 'check' -or $script:AccessCancelled -or $line -notmatch 'provider_retry') { continue }
            try {
                $info = $line | ConvertFrom-Json
                if ($info.event -ne 'provider_retry') { continue }
                if ($info.state -eq 'waiting') {
                    $info | Add-Member NoteProperty timestamp_utc ([DateTimeOffset]::UtcNow.ToString('o'))
                    $script:AccessWait = $info
                    $CancelAccessRetryButton.Visibility='Visible'
                } else {
                    $script:AccessWait = $null
                    $CancelAccessRetryButton.Visibility='Collapsed'
                    $PreparationText.Text = '正在重新检查翻译服务…'
                }
            } catch { continue }
        }
        if ($script:AccessWait) {
            $notice = Get-UiRetryText @($script:AccessWait)
            if ($notice) { $PreparationText.Text = $notice + '。尚未开始处理文件。' }
        }
        if (-not $script:AccessBridge.HasExited) { return }
        $startTask=$false; $refresh=$false
        try {
            $script:AccessBridge.FinishReading()
            while ($script:AccessBridge.TryGetOutput([ref]$line)) { [void]$script:AccessLines.Add($line) }
            $result=($script:AccessLines -join "`n") | ConvertFrom-Json
            if ($script:AccessBridge.ExitCode -ne 0) { throw '检查进程未正常结束，请重新检测。' }
            if ($script:AccessAction -eq 'diagnostics') {
                if ($result.status -ne 'diagnostic') { throw '未生成本机摘要' }
                try {
                    Copy-DiagnosticSummary ([string]$result.message)
                    $DiagnosticsText.Text="已复制脱敏摘要。`n$($result.message)"
                } catch { $DiagnosticsText.Text="剪贴板被占用，请重试。`n$($result.message)" }
                return
            }
            $PreparationText.Text=[string]$result.message
            if ($script:AccessCancelled) { $PreparationText.Text='已取消检查，尚未开始处理文件。' }
            elseif ($script:AccessAction -eq 'login') { $refresh=$true }
            elseif ($result.status -eq 'ready') { $startTask=$true }
            else { $InputErrorText.Text=[string]$result.message }
        } catch {
            if ($script:AccessAction -eq 'diagnostics') {
                $DiagnosticsText.Text='未能完成检测。请确认 Python 可运行、项目文件完整，再重新检测。'
                return
            }
            $InputErrorText.Text='无法完成开始前检查，尚未启动任务。请重新检测或检查本地工具设置。'
        } finally {
            $CancelAccessRetryButton.Visibility='Collapsed'
            $script:AccessWait = $null
            $script:AccessTimer.Stop()
            $script:AccessBridge.Dispose()
            $script:AccessBridge=$null
            $script:AccessLines.Clear()
            Set-InputEnabled (-not $script:IsRunning)
        }
        if ($refresh) { Start-CodexStatusCheck }
        if ($startTask) {
            try { Start-AuthorizedBatch }
            catch { $InputErrorText.Text="无法建立任务：$($_.Exception.Message)" }
        }
    })
    $script:AccessTimer.Start()
}

function Start-CheckedBatch {
    # Recovery is owned by the existing backend: a completed result may need
    # neither a model installation nor a new billable connection request.
    if ($script:AccessResumeIntent -or $script:RestoringTask -or $script:PendingQueueResumeId -or $script:PendingSrtRequestPath) {
        $script:AccessResumeIntent=$false
        Start-AuthorizedBatch
    } else {
        Start-DesktopAccess 'check'
    }
}
