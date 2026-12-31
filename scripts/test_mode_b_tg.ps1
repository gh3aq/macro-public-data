# Safe local Mode B Telegram draft test helper
# Prompts for TG_BOT_TOKEN and TG_CHAT_ID in memory only and clears them after running.
$ErrorActionPreference = "Stop"

$secToken = Read-Host -Prompt "Enter TG_BOT_TOKEN (hidden)" -AsSecureString
$bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secToken)
try {
    $env:TG_BOT_TOKEN = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

$env:TG_CHAT_ID = (Read-Host -Prompt "Enter TG_CHAT_ID").Trim()

try {
    $scriptPath = Join-Path $PSScriptRoot "gen_daily_brief.py"
    Write-Host "`nSending Mode B test drafts to Telegram..." -ForegroundColor Cyan
    python $scriptPath --send-tg
    Write-Host "`nDone! Check your @moneycommingBot private chat." -ForegroundColor Green
} finally {
    Remove-Item Env:TG_BOT_TOKEN -ErrorAction SilentlyContinue
    Remove-Item Env:TG_CHAT_ID -ErrorAction SilentlyContinue
}
