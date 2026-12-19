# The built-in text is shared with Python. Local copies never change an enqueued request.
Set-StrictMode -Version Latest
$script:ActivePrompt = $null
$script:PromptFields = [ordered]@{style='PromptStyleBox';context='PromptContextBox';translation='PromptTranslationBox';polish='PromptPolishBox'}

function ConvertTo-PromptSnapshot($Value) {
    if ($null -eq $Value) { return $null }
    $snapshot = [ordered]@{}
    foreach ($name in $script:PromptFields.Keys) {
        if ($Value.$name -isnot [string]) { throw '提示词预设缺少文本字段。' }
        $snapshot[$name] = $Value.$name.Replace("`r`n","`n")
    }
    if (-not $snapshot.style.Trim()) { throw '请填写通用风格。' }
    return [pscustomobject]$snapshot
}

function Get-PromptIdentity($Value) {
    if ($null -eq $Value) { return '' }
    return (ConvertTo-PromptSnapshot $Value | ConvertTo-Json -Compress)
}

function Set-ActivePrompt($Value) {
    $profile = [string]$ProfileBox.SelectedItem.Tag
    $legacy = $script:LegacyPrompts.$profile
    if ((Get-PromptIdentity $Value) -ceq (Get-PromptIdentity $legacy)) { $Value = $null }
    $script:ActivePrompt = ConvertTo-PromptSnapshot $Value
    $selected = $(if ($script:ActivePrompt) { $script:ActivePrompt } else { $legacy })
    $current = (Get-PromptIdentity $selected) -ceq (Get-PromptIdentity $script:OfficialPrompts.$profile)
    (Get-Control 'PromptSettingsButton').Content = $(if ($current) { '编辑提示词  ›' } else { '当前提示词  ›' })
}

function Set-PromptEditor($Value) {
    foreach ($name in $script:PromptFields.Keys) {
        (Get-Control $script:PromptFields[$name]).Text = $Value.$name
    }
    (Get-Control 'PromptNameBox').Clear()
}

function Show-PromptEditor {
    $profile = [string]$ProfileBox.SelectedItem.Tag
    $official = $script:OfficialPrompts.$profile
    $selected = $(if ($script:ActivePrompt) { $script:ActivePrompt } else { $script:LegacyPrompts.$profile })
    $script:PromptLibrary = @()
    (Get-Control 'PromptTitle').Text = '翻译提示词  ·  ' + [string]$ProfileBox.SelectedItem.Content
    (Get-Control 'PromptErrorText').Text = $script:PromptWarning
    $choices = @([pscustomobject]@{Label='官方预设';Value=$official})
    if ([IO.File]::Exists($script:PromptLibraryPath)) {
        $saved = [IO.File]::ReadAllText($script:PromptLibraryPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
        foreach ($entry in $saved.entries) {
            $value = ConvertTo-PromptSnapshot $entry.prompt
            $script:PromptLibrary += $entry
            if ($entry.profile -eq $profile) { $choices += [pscustomobject]@{Label=$entry.name;Value=$value} }
        }
    }
    $different = (Get-PromptIdentity $selected) -cne (Get-PromptIdentity $official)
    if ($different) { $choices += [pscustomobject]@{Label='当前任务的提示词';Value=$selected} }
    $box = Get-Control 'PromptPresetBox'
    $box.ItemsSource = $choices
    $box.SelectedIndex = $(if ($different) { $choices.Count-1 } else { 0 })
    Set-PromptEditor $box.SelectedItem.Value
    (Get-Control 'PromptOverlay').Visibility='Visible'
}

function Save-PromptSelection {
    $fields = [ordered]@{}
    foreach ($name in $script:PromptFields.Keys) { $fields[$name] = (Get-Control $script:PromptFields[$name]).Text }
    $value = ConvertTo-PromptSnapshot $fields
    $label = (Get-Control 'PromptNameBox').Text.Trim()
    $profile = [string]$ProfileBox.SelectedItem.Tag
    $identity = Get-PromptIdentity $value
    if ($ApiKeyBox.Password -and ($identity.Contains($ApiKeyBox.Password) -or $label.Contains($ApiKeyBox.Password))) {
        throw '请从提示词中移除 API Key。'
    }
    if ($label) {
        if ($label -in @('官方预设','当前任务的提示词') -or @($script:PromptLibrary | Where-Object { $_.name -eq $label -and $_.profile -eq $profile }).Count) {
            throw '已有同名预设，请为副本取一个新名称。'
        }
        $entry = [ordered]@{name=$label;profile=$profile;prompt=$value}
        $json = @{entries=@($script:PromptLibrary)+@($entry)} | ConvertTo-Json -Depth 5
        $target = $script:PromptLibraryPath
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
        $tmp = $target + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
        [IO.File]::WriteAllText($tmp, $json, [Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($target)) { [IO.File]::Replace($tmp, $target, [NullString]::Value) }
        else { [IO.File]::Move($tmp, $target) }
    }
    Set-ActivePrompt $value
    (Get-Control 'PromptOverlay').Visibility='Collapsed'
}

function Initialize-PromptEditor {
    $dir = $(if ($QueueStateDirectory) { $QueueStateDirectory }
             elseif ($script:QueueEnabled) { $script:QueueStatePath }
             else { Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'TranslationFlow' })
    $script:PromptLibraryPath = Join-Path $dir 'translation-prompts.json'
    # Missing snapshots always mean the frozen v1, including after a preset update.
    $legacy = Join-Path $PSScriptRoot '../translation_flow/translation/prompts.v1.json'
    $script:LegacyPrompts = [IO.File]::ReadAllText($legacy, [Text.Encoding]::UTF8) | ConvertFrom-Json
    $current = Join-Path $ProjectRoot 'src/translation_flow/translation/prompts.json'
    $script:OfficialPrompts = $script:LegacyPrompts
    $script:PromptWarning = ''
    if ([IO.File]::Exists($current)) {
        try {
            $presets = [IO.File]::ReadAllText($current, [Text.Encoding]::UTF8) | ConvertFrom-Json
            foreach ($name in $script:LegacyPrompts.PSObject.Properties.Name) {
                if (-not (ConvertTo-PromptSnapshot $presets.$name)) { throw '提示词缺失' }
            }
            $script:OfficialPrompts = $presets
        } catch {
            $script:PromptWarning = '新版 prompts.json 无法读取，官方预设已恢复为 v1。请核对提示词再开始。'
        }
    }
    Set-ActivePrompt $script:OfficialPrompts.([string]$ProfileBox.SelectedItem.Tag)
    $ProfileBox.Add_SelectionChanged({ Set-ActivePrompt $script:OfficialPrompts.([string]$ProfileBox.SelectedItem.Tag) })
    (Get-Control 'PromptSettingsButton').Add_Click({
        try { Show-PromptEditor } catch { $InputErrorText.Text = '无法打开提示词。' + $_.Exception.Message }
    })
    (Get-Control 'PromptPresetBox').Add_SelectionChanged({
        if ($null -ne $this.SelectedItem) { Set-PromptEditor $this.SelectedItem.Value }
    })
    (Get-Control 'PromptResetButton').Add_Click({
        (Get-Control 'PromptPresetBox').SelectedIndex=0
        Set-PromptEditor (Get-Control 'PromptPresetBox').SelectedItem.Value
    })
    (Get-Control 'PromptCancelButton').Add_Click({ (Get-Control 'PromptOverlay').Visibility='Collapsed' })
    (Get-Control 'PromptApplyButton').Add_Click({
        try { Save-PromptSelection } catch { (Get-Control 'PromptErrorText').Text = $_.Exception.Message }
    })
}
