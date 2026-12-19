# Presentation only: consume public events, never synthesize completion or task identity.
Set-StrictMode -Version Latest
$script:PictureWorkProgress = $null
$script:SuperResolutionWorkProgress = $null
$script:AsrWorkProgress = $null
$script:SubtitleWorkProgress = $null
$script:RetryWaits = @{}
$script:LastProgressAt = $null
$script:RestartNotice = ''

function Set-UiPage([string]$Page) {
    $Window.FindName('HomePanel').Visibility = $(if ($Page -eq 'home') { 'Visible' } else { 'Collapsed' })
    $Window.FindName('LibraryPageHost').Visibility = $(if ($Page -eq 'library') { 'Visible' } else { 'Collapsed' })
    $SetupPanel.Visibility = $(if ($Page -eq 'setup') { 'Visible' } else { 'Collapsed' })
    $RunPanel.Visibility = $(if ($Page -eq 'run') { 'Visible' } else { 'Collapsed' })
    $TaskCenterPanel.Visibility = $(if ($Page -eq 'tasks') { 'Visible' } else { 'Collapsed' })
    $script:UiPage = $Page
    Set-DesignNavigation $Page
    $MainScroll.ScrollToTop()
}

function Update-ProgressPresentation {
    $work = [pscustomobject]@{asr_a=$script:AsrWorkProgress;translation_flow=$script:SubtitleWorkProgress;
        picture_workflow=$script:PictureWorkProgress;super_resolution=$script:SuperResolutionWorkProgress}
    $view = Get-UiWorkPresentation $script:LastActiveStage $work
    $count = Get-UiSubtitleCount $script:SubtitleWorkProgress
    $dual = $script:IsRunning -and $count -and $null -ne $view -and $view.Caption -in @('画面进度','超分进度')
    (Get-Control 'ParallelSubtitlePanel').Visibility = $(if ($dual) { 'Visible' } else { 'Collapsed' })
    if ($dual) {
        (Get-Control 'ParallelSubtitleText').Text = "$($view.Secondary)    $count"
        (Get-Control 'ParallelSubtitleBar').Value = 100 * $script:SubtitleWorkProgress.completed_units / $script:SubtitleWorkProgress.total_units
    }
    if ($script:IsRunning -and $null -ne $view) {
        (Get-Control 'ProgressCaption').Text = $view.Caption
        $ProgressText.Text = $view.Text
        $RunStateText.Text = $view.Status + $(if ($view.Secondary) { ' · ' + $view.Secondary } else { '' })
        $StageText.Text = $(if ($view.Caption -eq '字幕进度') { '已保存字幕进度' } else { $view.Text })
        if ($view.Caption -eq '对白时间位置') { $StageText.Text = '按最近识别到的对白显示，静音期间位置可能不变。' }
        if ($view.Status -eq '处理画面') {
            $frames = Get-UiObjectProperty $script:PictureWorkProgress 'processed_frames' 0
            if ($frames -gt 0) {
                $segment = $script:PictureWorkProgress.completed_units + 1
                $StageText.Text = "第 $segment 段已处理 $frames 帧，检查通过后计入完成段数。"
            } elseif ($dual) {
                $StageText.Text = '画面和字幕分别保存，任一分支暂停时另一边可继续。'
            }
        }
        if ($view.Status -eq '拼接与检查') { $StageText.Text += '；正在拼接并检查视频轨' }
        $ProgressBar.Visibility = $(if ($view.Caption -eq '超分进度') { 'Hidden' } else { 'Visible' })
        $ProgressBar.BeginAnimation([Windows.Controls.Primitives.RangeBase]::ValueProperty, $null)
        $ProgressBar.Value = $view.Value
        $ProgressBar.IsIndeterminate = $view.Indeterminate
        return
    }
    $ProgressBar.IsIndeterminate = $false
    $unknownAsrProgress = $script:IsRunning -and $script:LastActiveStage -in @('asr_a','whisper_a','asr_c','whisper_c')
    (Get-Control 'ProgressCaption').Text = $(if ($unknownAsrProgress) { '阶段状态' } else { '总进度' })
    $ProgressText.Text = $(if ($unknownAsrProgress) { '识别中' } else { '{0}%' -f [Math]::Round($script:CurrentProgress) })
    if ($unknownAsrProgress) { $StageText.Text = "$(Get-StageLabel $script:LastActiveStage)；完成后自动更新进度。" }
    # Old runs and the auxiliary recognizer may emit only stage boundaries.
    # Keep their status honest when no completed-segment count is available.
    $ProgressBar.Visibility = $(if ($unknownAsrProgress) { 'Hidden' } else { 'Visible' })
}

function Reset-RunPresentation {
    $script:RetryWaits = @{}
    $script:LastProgressAt = $null
    $script:RestartNotice = ''
    (Get-Control 'RunNoticeText').Visibility = 'Collapsed'
    (Get-Control 'ParallelSubtitlePanel').Visibility = 'Collapsed'
    $RetryRunButton.Content = '继续任务'
    $RetryRunButton.Tag = $null
    $script:PictureWorkProgress = $null
    $script:SuperResolutionWorkProgress = $null
    $script:AsrWorkProgress = $null
    $script:SubtitleWorkProgress = $null
    $script:CurrentProgress = 0.0
    $script:EtaObservation = $null
    $script:EtaRange = ''
    $script:RunEndedAt = $null
    $script:RunPresentationState = 'running'
    $ProgressBar.BeginAnimation([Windows.Controls.Primitives.RangeBase]::ValueProperty, $null)
    $ProgressBar.Value = 0
    $ProgressBar.Visibility = 'Visible'
    (Get-Control 'ProgressCaption').Text = '总进度'
    $ProgressText.Text = '0%'
    $ProgressBar.Foreground = Convert-ToBrush '#00A5A2'
    $ProgressText.Foreground = Convert-ToBrush '#00A5A2'
    $RunStateText.Foreground = Convert-ToBrush '#142333'
    $RunSourceText.Text = [IO.Path]::GetFileName($InputVideoBox.Text)
    $RunSourceText.ToolTip = $InputVideoBox.Text
    $ElapsedText.Text = '00:00'
    $EtaText.Text = '正在估算'
    (Get-Control 'EtaLabel').Text = '当前阶段预计还需'
    $RecoverySummaryText.Text = ''
    (Get-Control 'FailureDetailText').Text = ''
    (Get-Control 'FailureDetailText').Visibility = 'Collapsed'
    $RunDetails.IsExpanded = $false
    $ResultFilesPanel.Visibility = 'Collapsed'
    $RetryRunButton.Visibility = 'Collapsed'
    $OpenOutputButton.Visibility = 'Collapsed'
    $OpenResultButton.Visibility = 'Collapsed'
    $RecognizeStep.Visibility = $(if ($script:CurrentWorkflowMode -eq 'srt_translation' -or $script:CurrentWorkflowMode -in @('media_repackage','picture_only')) { 'Collapsed' } else { 'Visible' })
    $TranslateStep.Visibility = $(if ($script:CurrentWorkflowMode -in @('media_repackage','picture_only','super_resolution')) { 'Collapsed' } else { 'Visible' })
    $ExportStep.Visibility = $(if ($script:CurrentWorkflowMode -eq 'srt_translation') { 'Collapsed' } else { 'Visible' })
    if ($script:CurrentWorkflowMode -eq 'picture_only') { $RecognizeStep.Visibility='Visible' }
    (Get-Control 'RecognizeLabel').Text = $(if ($script:CurrentWorkflowMode -eq 'super_resolution') { '超分' } elseif ($script:CurrentWorkflowMode -eq 'picture_only') { '去马' } else { '识别' })
    (Get-Control 'TranslateLabel').Text = $(if ($script:CurrentWorkflowMode -eq 'translation_super_resolution') { '字幕与超分' } elseif ($script:CurrentWorkflowMode -eq 'translation_picture_final') { '字幕与去马' } else { '翻译' })
    Set-StageIndicators ''
    Set-UiPage 'run'
}

function Set-StageIndicators([string]$Stage, [bool]$Completed = $false) {
    $index = 0
    if ($Stage -match '^(source_review|asr_review|context|translation|translate_initial|polish|kana_repair|subtitle_validation)$') { $index = 1 }
    if ($Stage -eq 'picture_workflow' -and $script:CurrentWorkflowMode -eq 'translation_picture_final') { $index = 1 }
    if ($Stage -eq 'super_resolution' -and $script:CurrentWorkflowMode -eq 'translation_super_resolution') { $index = 1 }
    if ($Stage -match '^(packaging|mkv_packaging|technical_validation|media_probe|compatibility_preflight|media_repackage|mp4_delivery|final_mux)$') { $index = 2 }
    $dots = @($RecognizeDot, $TranslateDot, $ExportDot)
    $marks = @($RecognizeMark, $TranslateMark, $ExportMark)
    for ($i = 0; $i -lt 3; $i++) {
        $active = $Completed -or $i -le $index
        $dots[$i].Background = Convert-ToBrush $(if ($active) { '#00A5A2' } else { '#DDF2F1' })
        $marks[$i].Foreground = Convert-ToBrush $(if ($active) { '#FFFFFF' } else { '#778599' })
        $marks[$i].Text = $(if ($Completed -or $i -lt $index) { [char]0x2713 } else { [string]($i + 1) })
        if (-not $Completed -and $i -eq $index -and $script:RunPresentationState -in @('failed','stopped')) {
            $dots[$i].Background = Convert-ToBrush '#BA7A14'
        }
    }
}

function Update-EtaObservation($Event) {
    $stage = [string](Get-JsonProperty $Event 'stage' '')
    # Overall percentages are stage weights, not elapsed-time predictions.
    # Estimate only a measurable current phase from fresh completed-work observations.
    if ($stage -notin @('context','translate_initial','polish')) { $script:EtaObservation = $null; $script:EtaRange = ''; return }
    $detail = [string](Get-JsonProperty $Event 'detail' '')
    if ($detail -notmatch '(\d+)\s*/\s*(\d+)' -or (Get-JsonProperty $Event 'resumed' $false) -eq $true) { return }
    $current = [int]$Matches[1]; $total = [int]$Matches[2]
    if ($total -le 0 -or $current -gt $total -or $detail -match '_started') { return }
    $at = ConvertTo-UiEventTime $Event
    if ($null -eq $at) { return }
    $previous = $script:EtaObservation
    if ($null -eq $previous -or $previous.Stage -ne $stage -or $previous.Total -ne $total -or $current -lt $previous.Current) {
        $script:EtaObservation = @{ Stage=$stage; Total=$total; Current=$current; At=$at; LastAt=$at }
        $script:EtaRange = ''
        return
    }
    if ($current -le $previous.Current) { return }
    $seconds = ($at - $previous.At).TotalSeconds
    $previous.LastAt = $at
    if ($seconds -lt 10) { return }
    $remaining = $seconds / ($current - $previous.Current) * ($total - $current)
    if ($current -eq $total) { $script:EtaRange = '即将完成'; return }
    $low = [Math]::Max(1, [Math]::Floor($remaining * 0.75 / 60))
    $high = [Math]::Max($low + 1, [Math]::Ceiling($remaining * 1.35 / 60))
    $script:EtaRange = $(if ($remaining -lt 45) { '不到 1 分钟' } else { "${low}–${high} 分钟" })
}

function Update-LivePresentation($Event) {
    $eventName = [string](Get-JsonProperty $Event 'event' '')
    $stage = [string](Get-JsonProperty $Event 'stage' '')
    if ($eventName -eq 'job_started') {
        $script:PictureWorkProgress = $null; $script:SuperResolutionWorkProgress = $null
        $script:AsrWorkProgress = $null; $script:SubtitleWorkProgress = $null
    }
    if ($eventName -in @('job_started','stage_started','stage_progress','stage_completed')) {
        $script:LastProgressAt = ConvertTo-UiEventTime $Event
    }
    if ($eventName -in @('provider_retry','resource_retry')) {
        if ($Event.state -eq 'waiting') { $script:RetryWaits[$Event.retry_id] = $Event }
        else { $script:RetryWaits.Remove($Event.retry_id) }
    }
    if ($eventName -in @('job_started','job_completed','job_failed','job_cancelled') -or
        ($eventName -eq 'stage_failed' -and $stage -eq 'translation_flow')) {
        $script:RetryWaits = @{}
    }
    $subtitle = Get-UiSubtitleProgressState $Event
    if ($null -ne $subtitle) { $script:SubtitleWorkProgress = $subtitle }
    if ($stage -eq 'asr_a') {
        if (Get-UiSegmentProgressText $Event) { $script:AsrWorkProgress = $Event }
        if ($eventName -eq 'stage_completed') { $script:AsrWorkProgress = $null }
    }
    if ($stage -eq 'super_resolution') {
        if ($eventName -eq 'stage_progress') { $script:SuperResolutionWorkProgress = $Event }
        if ($eventName -eq 'stage_completed') { $script:SuperResolutionWorkProgress = $null }
    }
    if ($stage -eq 'picture_workflow') {
        if (Get-UiSegmentProgressText $Event) { $script:PictureWorkProgress = $Event }
        # Frame samples refresh the current segment without changing the subtitle phase.
        if ($eventName -eq 'stage_progress' -and (Get-JsonProperty $Event 'processed_frames' 0) -gt 0) {
            Update-ClockPresentation
            return
        }
        if ($eventName -in @('stage_completed','stage_failed')) {
            $script:PictureWorkProgress = [pscustomobject]@{phase=$eventName.Substring(6)}
        }
    }
    if ($eventName -in @('stage_started','stage_progress','stage_completed')) {
        if ($stage) {
            if ($null -ne $script:EtaObservation -and ($script:EtaObservation.Stage -ne $stage -or $eventName -eq 'stage_completed')) {
                $script:EtaObservation = $null
                $script:EtaRange = ''
            }
            $script:LastActiveStage = $stage
        }
        if ($eventName -ne 'stage_completed') {
            $RunStateText.Text = Get-StageLabel $stage
            $detail = [string](Get-JsonProperty $Event 'detail' '')
            $StageText.Text = ''
            if ($stage -in @('asr_a','whisper_a','asr_c','whisper_c')) {
                $StageText.Text = "$(Get-StageLabel $stage)；完成后自动更新进度。"
            }
            if ($detail -match '(\d+)\s*/\s*(\d+)') { $StageText.Text = "已完成 $($Matches[1]) / $($Matches[2])" }
            if ($stage -eq 'picture_workflow' -and (Get-UiSegmentProgressText $Event)) {
                $StageText.Text = "已完成 $(Get-UiSegmentProgressText $Event)"
                if ((Get-JsonProperty $Event 'phase' '') -eq 'assembling') { $StageText.Text += '；正在拼接并检查视频轨' }
            }
            if ($stage -eq 'super_resolution') { $StageText.Text = Get-SuperResolutionProgressText ([pscustomobject]@{super_resolution=$Event}) }
            if ((Get-JsonProperty $Event 'resumed' $false) -eq $true) { $StageText.Text = '正在接着上次的进度继续' }
            Update-EtaObservation $Event
        }
        Set-StageIndicators $stage
    }
    if ($eventName -eq 'job_started') { $RunStateText.Text = '正在准备'; $StageText.Text = '已接收任务' }
    Update-ClockPresentation
}

function Update-ClockPresentation {
    $end = $(if ($null -ne $script:RunEndedAt) { $script:RunEndedAt } else { [DateTimeOffset]::UtcNow })
    if ($null -ne $script:JobStartedAt) {
        $seconds = [Math]::Max(0, ($end - $script:JobStartedAt).TotalSeconds)
        $span = [TimeSpan]::FromSeconds($seconds)
        $ElapsedText.Text = $(if ($span.TotalHours -ge 1) { '{0}:{1:00}:{2:00}' -f [int][Math]::Floor($span.TotalHours),$span.Minutes,$span.Seconds } else { '{0:00}:{1:00}' -f [int][Math]::Floor($span.TotalMinutes),$span.Seconds })
    }
    if (-not $script:IsRunning) { return }
    Update-DurationSummary
    Update-ProgressPresentation
    $EtaText.Text = $(if ($script:EtaRange) { $script:EtaRange } elseif ($script:LastActiveStage -in @('asr_a','whisper_a','asr_c','whisper_c','super_resolution')) { '暂无可靠估算' } else { '正在估算' })
    $notice = Get-Control 'RunNoticeText'
    $message = Get-UiRetryText $script:RetryWaits.Values
    $picture = Get-UiLaneNotice $script:PictureWorkProgress '画面' $end
    $subtitle = Get-UiLaneNotice $script:SubtitleWorkProgress '字幕' $end
    $last = $(if ($null -ne $script:LastProgressAt) { $script:LastProgressAt } else { $script:JobStartedAt })
    (Get-Control 'EtaLabel').Text = $(if ($message) { '自动恢复' }
        elseif ($script:EtaRange -and $null -ne $script:PictureWorkProgress) { '字幕阶段预计还需' }
        else { '当前阶段预计还需' })
    if ($message) {
        $EtaText.Text = '等待自动重试'
    } elseif ($picture -or $subtitle) {
        $EtaText.Text = '暂无可靠估算'
    } elseif ($null -ne $last -and ($end - $last).TotalSeconds -gt 120) {
        $EtaText.Text = '暂无可靠估算'
        $message = "上次进度更新于 $($last.ToLocalTime().ToString('HH:mm:ss'))。暂未收到新进度，正在等待后台更新。"
    }
    $picturePhase = Get-UiObjectProperty $script:PictureWorkProgress 'phase' ''
    $subtitlePhase = Get-UiObjectProperty $script:SubtitleWorkProgress 'phase' ''
    if ($picturePhase -eq 'failed' -and $subtitlePhase -eq 'running') { $picture += " 字幕仍在继续。" }
    if ($subtitlePhase -eq 'failed' -and $picturePhase -in @('preparing','segments','assembling')) {
        $subtitle += " 画面仍在继续。"
    }
    $message = (@($picture, $subtitle, $message, $script:RestartNotice) | Where-Object { $_ }) -join [Environment]::NewLine
    $notice.Text = $message
    $notice.Visibility = $(if ($message) { 'Visible' } else { 'Collapsed' })
}

function Complete-RunPresentation([bool]$Succeeded, [bool]$Cancelled) {
    (Get-Control 'RunNoticeText').Visibility = 'Collapsed'
    $StopRunButton.Visibility = 'Collapsed'
    if ($Succeeded -or $Cancelled) {
        (Get-Control 'FailureDetailText').Text = ''
        (Get-Control 'FailureDetailText').Visibility = 'Collapsed'
    }
    $terminal = $(if ($Succeeded) { $script:CompletedEvent } elseif ($Cancelled) { $script:CancelledEvent } else { $script:FailedEvent })
    if ($null -ne $terminal) { $script:RunEndedAt = ConvertTo-UiEventTime $terminal }
    if ($null -eq $script:RunEndedAt) { $script:RunEndedAt = [DateTimeOffset]::UtcNow }
    $script:RunPresentationState = $(if ($Succeeded) { 'completed' } elseif ($Cancelled) { 'stopped' } else { 'failed' })
    Update-ProgressPresentation
    $EtaText.Text = $(if ($Succeeded) { '已完成' } elseif ($Cancelled) { '已停止' } else { '等待继续' })
    (Get-Control 'EtaLabel').Text = '状态'
    $OpenOutputButton.Visibility = $(if ($Succeeded) { 'Visible' } else { 'Collapsed' })
    $OpenResultButton.Visibility = $OpenOutputButton.Visibility
    $ResultFilesPanel.Visibility = $OpenOutputButton.Visibility
    $RetryRunButton.Visibility = $(if (-not $Succeeded -and [IO.File]::Exists($script:CurrentRequestPath)) { 'Visible' } else { 'Collapsed' })
    $BackgroundButton.Visibility = 'Collapsed'
    if ($Succeeded) {
        $RunStateText.Text = $(if ($script:CurrentWorkflowMode -in @('media_repackage','picture_only','translation_picture_final','super_resolution','translation_super_resolution')) { '视频已导出' } else { '翻译好了' })
        $RunStateText.Foreground = Convert-ToBrush '#142333'
        $StageText.Text = $(if ($script:CurrentWorkflowMode -eq 'super_resolution') { '打开视频，看看画面效果。' } elseif ($script:CurrentWorkflowMode -eq 'srt_translation') { '打开字幕，看看翻译效果。' } else { '打开视频，看看字幕效果。' })
        $OpenResultButton.Content = $(if ($script:CurrentWorkflowMode -eq 'srt_translation') { '打开字幕' } else { '打开视频' })
        $RecoverySummaryText.Foreground = Convert-ToBrush '#778599'
        $outputFiles = Get-JsonProperty $script:CompletedEvent 'outputs' $null
        if ($null -ne $outputFiles) {
            $subtitle = [string](Get-JsonProperty $outputFiles 'chinese_srt' '')
            $SubtitleResultText.Text = $(if ($subtitle) { '字幕 · ' + [IO.Path]::GetFileName($subtitle) } else { '' })
            $SubtitleResultText.ToolTip = $subtitle
            $videoFiles = @('comparison','final_mkv','final_mp4','final_media' | ForEach-Object { $path=[string](Get-JsonProperty $outputFiles $_ ''); if ($path) { $path } })
            $MkvResultText.Text = ($videoFiles | ForEach-Object { '视频 · ' + [IO.Path]::GetFileName($_) }) -join "`n"
            $MkvResultText.ToolTip = $videoFiles -join "`n"
            if (Get-JsonProperty $outputFiles 'comparison' '') {
                $StageText.Text = '左侧原画，右侧超分；原尺寸超分短片也已保存。'
                $OpenResultButton.Content = '打开对照'
            }
        }
        Set-StageIndicators $script:LastActiveStage $true
    } else {
        $ProgressBar.Foreground = Convert-ToBrush '#BA7A14'
        $ProgressText.Foreground = Convert-ToBrush '#96600D'
        $RunStateText.Foreground = Convert-ToBrush '#142333'
        $RecoverySummaryText.Foreground = Convert-ToBrush '#778599'
        if ($Cancelled) { $RunStateText.Text = '已停止，进度已保留'; $StageText.Text = '准备好后，可以从这里继续。'; $RecoverySummaryText.Text = '已完成的部分会直接复用。' }
        Set-StageIndicators $script:LastActiveStage
    }
    Update-ClockPresentation
}
