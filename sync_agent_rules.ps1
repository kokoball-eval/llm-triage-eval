# 개인 메모 CLAUDE.local.md 와 Antigravity 규칙 파일을 NTFS 하드 링크로 묶는다.
# 사용: .\sync_agent_rules.ps1        링크가 없거나 끊겼으면 다시 묶음
#       .\sync_agent_rules.ps1 -Check 점검만(문제가 있으면 exit 1)
# Claude Code의 편집은 파일을 새로 써서 링크를 끊는다. 이때 Antigravity 쪽은 옛 내용으로 남으므로 CLAUDE.local.md 기준으로 다시 묶는다.
# 다만 Antigravity 쪽이 더 최근에 바뀌었으면(그쪽에서 고친 내용) 덮어쓰지 않고 멈춘다.
param([switch]$Check)
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$source = Join-Path $root "CLAUDE.local.md"
$target = Join-Path $root ".agents\rules\개인_작업.local.md"

if (-not (Test-Path -LiteralPath $source)) { throw "원본이 없습니다: $source" }
$linked = (Test-Path -LiteralPath $target) -and ((fsutil hardlink list $source) -match [regex]::Escape(".agents\rules\개인_작업.local.md"))
if ($linked) { Write-Output "OK: 하드 링크 연결됨"; exit 0 }
if ($Check) { Write-Error "하드 링크가 없거나 끊겼습니다: $target"; exit 1 }

if (Test-Path -LiteralPath $target) {
    $differs = (Get-FileHash -LiteralPath $target).Hash -ne (Get-FileHash -LiteralPath $source).Hash
    if ($differs -and (Get-Item -LiteralPath $target).LastWriteTime -gt (Get-Item -LiteralPath $source).LastWriteTime) {
        throw "Antigravity 쪽 파일이 더 최근에 바뀌었습니다. 남길 내용을 CLAUDE.local.md 에 합친 뒤 $target 을 지우고 다시 실행하세요."
    }
    Remove-Item -LiteralPath $target -Force
}
New-Item -ItemType Directory -Force (Split-Path $target) | Out-Null
New-Item -ItemType HardLink -Path $target -Target $source | Out-Null
Write-Output "OK: 다시 묶음"
