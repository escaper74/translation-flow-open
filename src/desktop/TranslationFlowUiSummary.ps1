Set-StrictMode -Version Latest

function Get-UiObjectProperty($Value, [string]$Name, $Default = $null) {
    if ($null -eq $Value) { return $Default }
    $property = $Value.PSObject.Properties[$Name]
    if ($null -eq $property) { return $Default }
    return $property.Value
}

function ConvertTo-UiEventTime($Event) {
    $raw = [string](Get-UiObjectProperty $Event "timestamp_utc" "")
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    try {
        return [DateTimeOffset]::Parse(
            $raw,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind
        )
    }
    catch { return $null }
}

function Get-UiSegmentProgressText($Progress) {
    if ((Get-UiObjectProperty $Progress 'unit' '') -ne 'segments') { return '' }
    $done = Get-UiObjectProperty $Progress 'completed_units' $null
    $total = Get-UiObjectProperty $Progress 'total_units' $null
    if ($null -eq $done -or $null -eq $total -or $total -le 0 -or $done -lt 0 -or $done -gt $total) { return '' }
    return "$done / $total 段"
}

function Get-UiSubtitleProgressState($Event) {
    $stage = [string](Get-UiObjectProperty $Event 'stage' '')
    $eventName = [string](Get-UiObjectProperty $Event 'event' '')
    if ($stage -notmatch '^(translation_flow|asr_a|asr_c|asr_fusion|source_review|context|translate_initial|translation|polish|kana_repair|subtitle_validation|packaging|mkv_packaging|technical_validation)$' -or
        $eventName -notin @('stage_started','stage_progress','stage_completed','stage_failed')) { return $null }
    $phase = 'running'
    if ($stage -eq 'translation_flow' -and $eventName -eq 'stage_completed') { $phase = 'completed' }
    elseif ($eventName -eq 'stage_failed') { $phase = 'failed' }
    $result = [ordered]@{stage=$stage;phase=$phase}
    if ((Get-UiObjectProperty $Event 'unit' '') -in @('cues','seconds')) {
        $result['unit']=$Event.unit
        $result['completed_units']=$Event.completed_units
        $result['total_units']=$Event.total_units
    }
    return [pscustomobject]$result
}

function Get-UiSubtitleCount($Subtitle) {
    if ((Get-UiObjectProperty $Subtitle 'unit' '') -ne 'cues' -or $Subtitle.total_units -le 0) { return '' }
    return "$($Subtitle.completed_units) / $($Subtitle.total_units) 条"
}

function Get-UiRetryText($Waits, [DateTimeOffset]$Now = [DateTimeOffset]::UtcNow) {
    $lines = foreach ($wait in $Waits) {
        $at = ConvertTo-UiEventTime $wait
        if ($null -eq $at) { continue }
        $seconds = [Math]::Ceiling(($at.AddSeconds([double]$wait.delay_seconds) - $Now).TotalSeconds)
        if ($seconds -le 0) { continue }
        $reason = switch ($wait.reason) {
            'gpu_memory' { '显存不足，保留原画质设置' }
            'picture_process' { '画面程序意外退出' }
            'mux_process' { '封装程序意外退出，继续使用已完成的字幕和画面' }
            'file_busy' { '文件暂时被占用' }
            'rate_limit' { '翻译服务限流' }
            'network' { '连接暂时中断' }
            default { '翻译服务暂未返回有效结果' }
        }
        $step = [string](Get-UiObjectProperty $wait 'step' '')
        if ($step) { $reason = "$step $reason" }
        "$reason，$seconds 秒后自动重试（第 $($wait.attempt) 次）"
    }
    return (@($lines | Select-Object -Unique) -join [Environment]::NewLine)
}

function Get-UiQueueFailureDetail($Row, [string]$Fallback = '') {
    $message = [string](Get-UiObjectProperty $Row 'detail' '')
    if (-not $message) { $message = [string](Get-UiObjectProperty $Row 'first_failure' '') }
    if (-not $message) { $message = $Fallback }
    if (-not $message) { $message = [string](Get-UiObjectProperty $Row 'message' '') }
    if (-not $message) { $message = '具体原因尚未查明，已保留任务记录。' }
    $work = Get-UiObjectProperty $Row 'work_progress' $null
    $picture = Get-UiSegmentProgressText (Get-UiObjectProperty $work 'picture_workflow' $null)
    $subtitle = Get-UiSubtitleCount (Get-UiObjectProperty $work 'translation_flow' $null)
    $reference = [string](Get-UiObjectProperty $Row 'failure_id' '')
    if ($picture) { $message += "`n画面已保存 $picture。" }
    if ($subtitle) { $message += "`n字幕进度 $subtitle。" }
    if ($reference) { $message += "`n错误编号 $reference" }
    return $message
}

function Get-UiLaneNotice($Lane, [string]$Label, [DateTimeOffset]$Now) {
    $phase = Get-UiObjectProperty $Lane 'phase' ''
    if ($phase -eq 'failed') {
        $reason = [string](Get-UiObjectProperty $Lane 'failure' '')
        if ($reason.Length -gt 150) { $reason = $reason.Substring(0,147) + '…' }
        $count = Get-UiSegmentProgressText $Lane
        if (-not $count) { $count = Get-UiSubtitleCount $Lane }
        $saved = $(if ($count) { "已保存 $count。" } else { '已保留进度。' })
        return "$Label 未完成。$saved$reason"
    }
    if ($phase -notin @('running','preparing','segments','assembling','frames')) { return '' }
    $stamp = Get-UiObjectProperty $Lane 'last_progress_utc' ''
    if (-not $stamp) { return '' }
    $time = ConvertTo-UiEventTime ([pscustomobject]@{timestamp_utc=$stamp})
    if ($null -ne $time -and ($Now - $time).TotalSeconds -gt 120) {
        return "$Label 上次进度更新于 $($time.ToLocalTime().ToString('HH:mm:ss'))，正在等待新的处理进度。"
    }
    return ''
}

function Get-UiWorkPresentation([string]$Stage, $Work) {
    # Status and counter always describe the same work. The parallel subtitle
    # status is separate and survives subsequent picture events.
    $asr = Get-UiObjectProperty $Work 'asr_a' $null
    $segments = Get-UiSegmentProgressText $asr
    if ($Stage -in @('asr_a','whisper_a') -and $segments -and (Get-UiObjectProperty $asr 'phase' '') -ne 'completed') {
        $phase = Get-UiObjectProperty $asr 'phase' ''
        $status = switch ($phase) { 'preparing' {'准备识别'} 'extracting' {'提取音频'} 'assembling' {'整理字幕'} default {'识别字幕'} }
        return [pscustomobject]@{Status=$status;Caption='字幕识别';Text="已识别 $segments";
            Value=(100 * $asr.completed_units / $asr.total_units);Indeterminate=($phase -eq 'assembling');Secondary=''}
    }
    $subtitle = Get-UiObjectProperty $Work 'translation_flow' $null
    if ($Stage -eq 'asr_c' -and (Get-UiObjectProperty $subtitle 'unit' '') -eq 'seconds' -and $subtitle.total_units -gt 0) {
        $done = [TimeSpan]::FromSeconds($subtitle.completed_units)
        $total = [TimeSpan]::FromSeconds($subtitle.total_units)
        return [pscustomobject]@{Status='辅助识别';Caption='对白时间位置';Text="$done / $total";
            Value=(100 * $subtitle.completed_units / $subtitle.total_units);Indeterminate=$false;Secondary=''}
    }
    $secondary = ''
    if ($null -ne $subtitle) {
        $secondary = switch (Get-UiObjectProperty $subtitle 'phase' '') {
            'completed' {'字幕已完成'} 'failed' {'字幕处理失败'}
            default { Get-StageLabel ([string](Get-UiObjectProperty $subtitle 'stage' 'translation_flow')) }
        }
    }
    $sr = Get-SuperResolutionProgressText $Work
    if ($sr) { return [pscustomobject]@{Status='画面超分';Caption='超分进度';Text=$sr;Value=0;Indeterminate=$true;Secondary=$secondary} }
    $picture = Get-UiObjectProperty $Work 'picture_workflow' $null
    $segments = Get-UiSegmentProgressText $picture
    if ($segments -and (Get-UiObjectProperty $picture 'phase' '') -notin @('completed','failed')) {
        $assembling = (Get-UiObjectProperty $picture 'phase' '') -eq 'assembling'
        $status = $(if ($assembling) { '拼接与检查' } else { '处理画面' })
        $text = "画面 $segments" + $(if ($assembling) { ' · 拼接中' } else { '' })
        return [pscustomobject]@{Status=$status;Caption='画面进度';Text=$text;
            Value=(100 * $picture.completed_units / $picture.total_units);Indeterminate=$assembling;Secondary=$secondary}
    }
    $count = Get-UiSubtitleCount $subtitle
    if ($count -and $subtitle.phase -eq 'running' -and $Stage -in @('translate_initial','polish','picture_workflow','super_resolution')) {
        $other = switch (Get-UiObjectProperty $picture 'phase' '') {
            'failed' {'画面处理失败'} 'completed' {'画面已完成'} default {''}
        }
        return [pscustomobject]@{Status=$secondary;Caption='字幕进度';Text=$count;
            Value=(100 * $subtitle.completed_units / $subtitle.total_units);Indeterminate=$false;Secondary=$other}
    }
    return $null
}

function Format-UiDuration([double]$Seconds) {
    if ([double]::IsNaN($Seconds) -or [double]::IsInfinity($Seconds) -or $Seconds -lt 0) {
        return "未知"
    }
    if ($Seconds -lt 1) { return "<1 秒" }
    $span = [TimeSpan]::FromSeconds([Math]::Round($Seconds))
    if ($span.TotalHours -ge 1) {
        return ("{0} 小时 {1} 分 {2} 秒" -f [Math]::Floor($span.TotalHours), $span.Minutes, $span.Seconds)
    }
    if ($span.TotalMinutes -ge 1) {
        return ("{0} 分 {1} 秒" -f [Math]::Floor($span.TotalMinutes), $span.Seconds)
    }
    return ("{0} 秒" -f $span.Seconds)
}

function Get-UiReuseItems($CompletedEvent, [hashtable]$ObservedResumes) {
    $items = New-Object System.Collections.ArrayList
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    $stages = Get-UiObjectProperty $CompletedEvent "stages" $null
    if ($null -ne $stages) {
        foreach ($property in $stages.PSObject.Properties) {
            $name = [string]$property.Name
            $requested = Get-UiObjectProperty $property.Value "requested" $null
            if ($requested -eq $false) { continue }
            $reused = (Get-UiObjectProperty $property.Value "reused" $false) -eq $true
            [void]$items.Add([pscustomobject]@{ stage = $name; reused = $reused })
            [void]$seen.Add($name)
        }
    }
    if ($null -ne $ObservedResumes) {
        foreach ($name in $ObservedResumes.Keys) {
            if ($ObservedResumes[$name] -eq $true -and -not $seen.Contains([string]$name)) {
                [void]$items.Add([pscustomobject]@{ stage = [string]$name; reused = $true })
                [void]$seen.Add([string]$name)
            }
        }
    }
    return @($items)
}

function Get-UiFailureGuidance(
    [string]$ErrorText,
    [string]$Stage,
    [string]$StageLabel
) {
    $title = "这一步没能完成"
    $summary = "已有进度会保留。"
    $nextStep = "查看详情，确认原因后可以继续原任务。"
    if ($ErrorText -match '可能已计费') {
        $title = '请求超时，请先核对用量'
        $summary = '翻译服务可能已计费，本批没有自动重发。'
        $nextStep = '请查看服务商的用量记录。继续时会重发未保存的批次，可能再次计费。'
    }
    elseif ($ErrorText -match '(?i)(Jasna|ffmpeg|ffprobe).*?(版本检查超时|--?version.*timed out)') {
        $title = '画面工具启动超时'
        $summary = '画面工具未能返回版本号。已保存的字幕和画面进度会保留。'
        $nextStep = "请检查本地 $($Matches[1]) 能否启动，再继续原任务。"
    }
    elseif ($ErrorText -match '(?i)(no space left|disk full|not enough space|err(no|or) (28|112)\b|磁盘空间不足|磁盘已满|修复磁盘)') {
        $title = '无法保存进度，请检查磁盘'
        $summary = '已保存的文件保留。未写入的批次可能需要重新处理。'
        $nextStep = '请给保存目录腾出空间，确认可以写入后继续。'
    }
    elseif ($ErrorText -match '(?i)(permission denied|access is denied|WinError (5|32)\b|拒绝访问|文件正由另一进程使用)') {
        $title = '无法读写任务文件'
        $summary = '目录权限不足或文件正被占用。'
        $nextStep = '关闭占用文件的软件，检查保存目录权限后继续。'
    }
    elseif ($ErrorText -match '(第 \d+ 段|当前画面段|切段|拼接|原画封装|最终封装)已自动重试 1 次') {
        $title = "$($Matches[1])未完成"
        $summary = '已自动重试 1 次。已验证的成果会保留。'
        $nextStep = '请查看本次退出原因。处理后继续原任务，只补未完成的部分。'
    }
    elseif ($ErrorText -match '(Whisper [AC]) 识别程序退出码') {
        $title = "$($Matches[1]) 识别中断"
        $summary = $ErrorText
        $nextStep = '查看识别工具的退出码后继续原任务。已完成的识别结果会先核对再复用。'
    }
    elseif ($ErrorText -match '后台进程异常退出') {
        $title = '任务后台意外退出'
        $summary = $ErrorText
        $nextStep = '请查看退出码和最后的任务记录。确认后可以从已保存的进度继续。'
    }
    elseif ($ErrorText -match "(?i)(Codex.*(登录|login|认证)|api_login_not_allowed|login_required)") {
        $title = "需要重新登录 Codex"
        $summary = "已完成的部分已经保存。"
        $nextStep = "在终端运行 codex login，登录 ChatGPT 后刷新状态，再继续任务。"
    }
    elseif ($ErrorText -match "(?i)(quota|额度|余额|insufficient.*balance|billing|credit|HTTP 402)") {
        $title = "翻译服务的额度暂时不够"
        $summary = "已完成的部分已经保存。"
        $nextStep = "等待账户额度恢复后，再继续任务。"
    }
    elseif ($ErrorText -match "(?i)(job_cancelled|取消|已停止)") {
        $title = "已停止，进度已保留"
        $summary = "已完成的部分会直接复用。"
        $nextStep = "准备好后，可以按原请求继续，只补未完成部分。"
    }
    elseif ($ErrorText -match '(?i)(account or model access denied|HTTP 403|模型权限)') {
        $title = '请检查模型使用权限'
        $summary = '当前账户无法使用所选模型。'
        $nextStep = '开通权限后继续原任务。若要更换服务或模型，请新建任务。'
    }
    elseif ($ErrorText -match "(?i)(API Key|api.key|HTTP\s*401\b|authentication|unauthorized|没有可复用的正式翻译结果)") {
        $title = "请检查 API Key"
        $summary = "本次 API Key 缺失或无法使用。"
        $nextStep = "填写所选服务对应的 Key，再继续任务。已有进度会保留。"
    }
    elseif ($ErrorText -match "(?i)(需要转码或改用 MKV|codec.*not.*support|not supported.*container)") {
        $title = "这个视频不能直接转成所选格式"
        $summary = "原视频和已有结果都还在。"
        $nextStep = "改选 MKV 后再试；如果需要其他格式，要先转换视频编码。"
    }
    elseif ($ErrorText -match "(?i)(源片.*不匹配|different source|谱系.*不匹配|checkpoint.*match|manifest.*不匹配|源文或翻译配置.*不一致)") {
        $title = "文件或设置与原任务不一致"
        $summary = "这次选择与原任务的检查点不一致，暂时不能接着做。"
        $nextStep = "核对文件、翻译服务和保存目录，再继续原任务。"
    }
    elseif ($ErrorText -match "(?i)(拒绝覆盖|already exists|FileExistsError|非空且没有 manifest|部分终态)") {
        $title = "保存位置已有同名结果"
        $summary = "已有文件没有被覆盖。"
        $nextStep = "继续原任务，或为新任务选择另一个保存目录。"
    }
    elseif ($ErrorText -match "(?i)(timeout|timed.out|connection|connect|network|URLError|网络|连接|超时|HTTP\s*50[234]\b)") {
        $title = "暂时连不上翻译服务"
        $summary = "已完成的部分已经保存。"
        $nextStep = "检查网络后，可以接着翻译。如果网络正常，稍后再试。"
    }
    elseif ($ErrorText -match "(?i)(HTTP\s*429\b|rate.limit|限流|too many requests)") {
        $title = "翻译服务现在有点忙"
        $summary = "已完成的部分已经保存。"
        $nextStep = "等一会儿，再继续翻译。"
    }
    elseif ($ErrorText -match "(?i)(Python|找不到|不存在|No such file|not found)") {
        $title = "有个文件或工具没找到"
        $summary = "这一步暂时无法继续。"
        $nextStep = "在详情里查看缺少什么，再检查文件位置或本地工具设置。"
    }
    elseif ($ErrorText -match "(?i)(FFmpeg|FFprobe|mux|decode|编码|封装)") {
        $title = "视频导出没有完成"
        $summary = "已经完成的字幕和进度会保留。"
        $nextStep = "查看详情中的原因，修好后可以继续导出。"
    }
    elseif ($ErrorText -match "(?i)(validation|technical check|字幕.*结构|non-positive-duration|job_completed|JSONL|协议)") {
        $title = "结果还需要检查"
        $summary = "目前无法确认这次任务已经完成。"
        $nextStep = "先保留文件，在详情里查看原因后继续处理。"
    }
    return [pscustomobject]@{
        stage = $Stage
        stage_label = $StageLabel
        title = $title
        summary = $summary
        next_step = $nextStep
    }
}
