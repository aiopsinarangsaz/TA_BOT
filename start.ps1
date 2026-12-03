<#
  Set up and start the academy bot on Windows with one command.

  From the repository folder:
      powershell -ExecutionPolicy Bypass -File .\start.ps1

  Options:
      -Setup     ask the settings questions again (token, admin id, proxy, language model)
      -Update    git pull before starting
      -NoStart   prepare everything, do not start the bot
      -Test      also run the automated tests
      -Demo      run on a separate demo academy (data\demo); real data is not touched. /demo switches roles

  If an old_bot folder (the previous bot's data folder) sits next to this script, its groups/channels and
  the Telegram ids of staff who used it are brought over.

  The first run creates .venv, installs the packages, asks for the settings and writes .env,
  creates the database, checks the connection to Telegram and starts the bot.
  Later runs only check and start.
#>
param([switch]$Setup, [switch]$Update, [switch]$NoStart, [switch]$Test, [switch]$Demo)

$ErrorActionPreference = "Continue"
Set-Location -LiteralPath $PSScriptRoot
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
if ($Demo) {
    $env:DATA_DIR = Join-Path $PSScriptRoot "data\demo"
    $env:DEMO_MODE = "1"
}

function Step([string]$text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
function Ok([string]$text) { Write-Host "    $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "    $text" -ForegroundColor Yellow }
function Fail([string]$text) { Write-Host ""; Write-Host "XX  $text" -ForegroundColor Red; exit 1 }

function Find-Python {
    $candidates = @(
        @("py", "-3.12"), @("py", "-3.11"), @("py", "-3.13"), @("py", "-3.10"), @("py", "-3"),
        @("python"), @("python3")
    )
    foreach ($c in $candidates) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $rest = @()
        if ($c.Count -gt 1) { $rest = $c[1..($c.Count - 1)] }
        $v = & $c[0] @rest -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $v) { continue }
        $parts = "$v".Trim().Split(".")
        if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10) { return ,$c }
    }
    return $null
}

function Read-EnvFile([string]$path) {
    $map = @{}
    if (Test-Path -LiteralPath $path) {
        foreach ($line in Get-Content -LiteralPath $path -Encoding UTF8) {
            $t = $line.Trim().TrimStart([char]0xFEFF)
            if ($t -eq "" -or $t.StartsWith("#")) { continue }
            $i = $t.IndexOf("=")
            if ($i -lt 1) { continue }
            $k = $t.Substring(0, $i).Trim()
            $v = $t.Substring($i + 1).Trim()
            if ($v.Length -ge 2 -and (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'")))) {
                $v = $v.Substring(1, $v.Length - 2)
            }
            $map[$k] = $v
        }
    }
    return $map
}

function Write-EnvFile([string]$path, $values) {
    $out = New-Object System.Collections.Generic.List[string]
    $written = @{}
    foreach ($line in Get-Content -LiteralPath (Join-Path $PSScriptRoot ".env.example") -Encoding UTF8) {
        $i = $line.IndexOf("=")
        if (-not $line.TrimStart().StartsWith("#") -and $i -gt 0) {
            $k = $line.Substring(0, $i).Trim()
            if ($values.ContainsKey($k)) {
                $out.Add("$k=$($values[$k])")
                $written[$k] = $true
                continue
            }
        }
        $out.Add($line)
    }
    foreach ($k in $values.Keys) {
        if (-not $written.ContainsKey($k)) { $out.Add("$k=$($values[$k])") }
    }
    $text = ($out -join "`r`n") + "`r`n"
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
}

function Ask([string]$question, [string]$current) {
    $answer = Read-Host "    $question [$current]"
    if ($answer) { return $answer.Trim() }
    return $current
}

# ---------------------------------------------------------------- 1. code
if ($Update) {
    Step "Getting the latest code (git pull)"
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { Fail "git pull failed. Read the message above (git status shows local changes)." }
}

# ---------------------------------------------------------------- 2. Python environment
$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPy)) {
    Step "Creating the Python environment (.venv)"
    $py = Find-Python
    if (-not $py) {
        Fail "Python 3.10 or newer was not found. Install Python 3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), open a new PowerShell window and run this again."
    }
    $rest = @()
    if ($py.Count -gt 1) { $rest = $py[1..($py.Count - 1)] }
    & $py[0] @rest -m venv .venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPy)) { Fail "Could not create .venv (see the message above)." }
    Ok "Created .venv"
}

# ---------------------------------------------------------------- 3. settings (.env)
$envFile = Join-Path $PSScriptRoot ".env"
$cfg = Read-EnvFile $envFile
if ($Setup -or -not $cfg["BOT_TOKEN"]) {
    Step "Settings (saved in .env; press Enter to keep the value in [brackets])"

    $old = Read-Host "    Folder of the OLD bot (or its .env file) to copy the token, admin ids and Groq keys from. Enter = skip"
    if ($old) {
        $old = $old.Trim().Trim('"')
        if (Test-Path -LiteralPath $old -PathType Container) { $old = Join-Path $old ".env" }
        if (Test-Path -LiteralPath $old -PathType Leaf) {
            $o = Read-EnvFile $old
            $copied = @()
            foreach ($k in @("BOT_TOKEN", "ADMIN_IDS", "GROQ_API_KEYS", "GROQ_API_KEY", "TEXT_MODELS", "VISION_MODELS", "AUDIO_MODELS", "TIMEZONE")) {
                if ($o[$k]) { $cfg[$k] = $o[$k]; $copied += $k }
            }
            Ok ("Copied from the old bot: " + ($copied -join ", "))
        } else {
            Warn "Not found: $old"
        }
    }

    $token = $cfg["BOT_TOKEN"]
    while ($true) {
        $prompt = "    Telegram bot token from @BotFather (hidden while typing)"
        if ($token) { $prompt += ". Enter = keep the current one" }
        $secure = Read-Host $prompt -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        $typed = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        if ($typed) { $token = $typed.Trim() }
        if ($token -match '^\d{5,}:[A-Za-z0-9_-]{30,}$') { break }
        Warn "That is not a bot token. It looks like 123456789:AAH... (copy it from @BotFather)."
        $token = $null
    }
    $cfg["BOT_TOKEN"] = $token

    Write-Host "    Your numeric Telegram id makes you admin on your first /start (get it from @userinfobot)."
    Write-Host "    Leave it empty to get a one-time admin link instead."
    $cfg["ADMIN_IDS"] = (Ask "Admin Telegram id(s), comma separated" $cfg["ADMIN_IDS"]) -replace '\s', ''

    $proxy = $cfg["TELEGRAM_PROXY"]
    if (-not $cfg.ContainsKey("TELEGRAM_PROXY")) { $proxy = "http://127.0.0.1:10809" }
    $proxy = Ask "Proxy for Telegram, e.g. http://127.0.0.1:10809 or socks5://127.0.0.1:10808 (none = direct)" $proxy
    if ($proxy -eq "none") { $proxy = "" }
    $cfg["TELEGRAM_PROXY"] = $proxy

    $hasModel = $cfg["LLM_PROVIDERS"] -or $cfg["GROQ_API_KEYS"] -or $cfg["GROQ_API_KEY"]
    $change = "y"
    if ($hasModel) { $change = Read-Host "    A language model is already set. Change it? (y/N)" }
    if ($change -match '^[yY]') {
        Write-Host "    Language model (optional: without it the bot works, messages are just not rewritten):"
        Write-Host "      1 = Groq API keys   2 = another OpenAI-compatible service   Enter = none"
        $choice = Read-Host "    Choose"
        if ($choice -eq "1") {
            $keys = Read-Host "    Groq API keys, comma separated"
            if ($keys) {
                $cfg["GROQ_API_KEYS"] = $keys.Trim()
                $cfg["LLM_PROVIDERS"] = ""
            }
        } elseif ($choice -eq "2") {
            $url = Read-Host "    Base URL (for example https://api.example.com/v1)"
            $key = Read-Host "    API key"
            $model = Read-Host "    Model name"
            if ($url -and $model) {
                $p = [ordered]@{ name = "main"; base_url = $url.Trim(); api_key = $key.Trim(); model = $model.Trim(); roles = @("fast", "strong") }
                $cfg["LLM_PROVIDERS"] = ConvertTo-Json -InputObject @($p) -Compress
                $cfg["GROQ_API_KEYS"] = ""
                $cfg["GROQ_API_KEY"] = ""
            }
        } elseif (-not $hasModel) {
            $cfg["LLM_PROVIDERS"] = ""
        }
    }
    if ($cfg["LLM_PROVIDERS"] -or $cfg["GROQ_API_KEYS"] -or $cfg["GROQ_API_KEY"]) {
        $lp = $cfg["LLM_PROXY"]
        if (-not $lp) { $lp = $cfg["TELEGRAM_PROXY"] }
        $lp = Ask "Proxy for the language model (Groq refuses Iranian IPs; none = direct)" $lp
        if ($lp -eq "none") { $lp = "" }
        $cfg["LLM_PROXY"] = $lp
    }

    Write-EnvFile $envFile $cfg
    Ok "Saved .env (it holds the token and keys)"
}

# ---------------------------------------------------------------- 4. packages
Step "Packages"
$reqHash = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $PSScriptRoot "requirements.txt")).Hash
$mark = Join-Path $PSScriptRoot ".venv\requirements.sha256"
$prev = ""
if (Test-Path -LiteralPath $mark) { $prev = (Get-Content -LiteralPath $mark -Raw).Trim() }
if ($prev -ne $reqHash) {
    & $venvPy -m pip install --disable-pip-version-check --timeout 60 -r requirements.txt
    if ($LASTEXITCODE -ne 0 -and $cfg["TELEGRAM_PROXY"] -like "http*") {
        Warn "Trying again through the proxy $($cfg['TELEGRAM_PROXY'])"
        & $venvPy -m pip install --disable-pip-version-check --timeout 60 --proxy $cfg["TELEGRAM_PROXY"] -r requirements.txt
    }
    if ($LASTEXITCODE -ne 0) { Fail "Installing packages failed (see the message above)." }
    Set-Content -LiteralPath $mark -Value $reqHash -Encoding ASCII
    Ok "Installed"
} else {
    Ok "Already installed"
}

if ($Test) {
    Step "Automated tests"
    & $venvPy -m pip install --disable-pip-version-check -q -r requirements-dev.txt
    & $venvPy -m pytest -q
    if ($LASTEXITCODE -ne 0) { Fail "Some tests failed (see above)." }
    Ok "All tests passed"
}

# ---------------------------------------------------------------- 5. database
Step "Database"
& $venvPy manage.py init
if ($LASTEXITCODE -ne 0) { Fail "Could not create the database (see the message above)." }
if ($Demo) {
    & $venvPy manage.py demo
    if ($LASTEXITCODE -ne 0) { Fail "Could not fill the demo academy (see the message above)." }
} elseif (Test-Path -LiteralPath (Join-Path $PSScriptRoot "old_bot") -PathType Container) {
    & $venvPy manage.py import-old old_bot
}

# ---------------------------------------------------------------- 6. Telegram
Step "Connection to Telegram"
$out = & $venvPy manage.py check-telegram
$out | ForEach-Object { Write-Host "    $_" }
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "    Check these, then run this command again:" -ForegroundColor Yellow
    Write-Host "      - the proxy program (v2rayN or similar) is running and the proxy address is right"
    Write-Host "      - the token is right (a new token from @BotFather invalidates the old one)"
    Write-Host "    To change the token or proxy:  powershell -ExecutionPolicy Bypass -File .\start.ps1 -Setup"
    Fail "Telegram is not reachable."
}
$botName = ""
$found = ""
foreach ($l in $out) {
    if ("$l" -match 'telegram: ok @(\S+)') { $botName = $Matches[1] }
    if ("$l" -match 'proxy=(\S+)') { $found = $Matches[1] }
}
if ($found) {
    $cfg = Read-EnvFile $envFile
    $value = $found
    if ($found -eq "none") { $value = "" }
    if ($cfg["LLM_PROXY"] -eq $cfg["TELEGRAM_PROXY"]) { $cfg["LLM_PROXY"] = $value }
    $cfg["TELEGRAM_PROXY"] = $value
    Write-EnvFile $envFile $cfg
    if ($value) { Ok "The proxy works at $value; saved it in .env" } else { Ok "Telegram works without a proxy (VPN); saved that in .env" }
}
$env:BOT_USERNAME = $botName

# ---------------------------------------------------------------- 7. language model (optional)
if ($cfg["LLM_PROVIDERS"] -or $cfg["GROQ_API_KEYS"] -or $cfg["GROQ_API_KEY"]) {
    Step "Language model"
    $out = & $venvPy manage.py check-llm
    $out | ForEach-Object { Write-Host "    $_" }
    $route = ""
    foreach ($l in $out) { if ("$l" -match 'llm: ok via proxy=(\S+)') { $route = $Matches[1] } }
    if ($route) {
        $cfg = Read-EnvFile $envFile
        if ($route -eq "none") { $cfg["LLM_PROXY"] = "" } else { $cfg["LLM_PROXY"] = $route }
        Write-EnvFile $envFile $cfg
        Ok "The model answers via $route; saved it in .env"
    } elseif ("$out" -match "FAILED") {
        Warn "The model did not answer from this network. The bot still runs, with simpler texts."
        Warn "Groq refuses Iranian and some VPN addresses: change the VPN location, or run v2rayN too, then start again."
    }
}

# ---------------------------------------------------------------- 8. admin
Step "Admin account"
$out = & $venvPy manage.py admin-invite
foreach ($l in $out) {
    if ("$l" -match '^admin invite: (.*)$') {
        Write-Host "    Open this in Telegram to become the admin (works once):" -ForegroundColor Green
        Write-Host "    $($Matches[1])" -ForegroundColor Green
    } elseif ("$l" -match 'admin: ready') {
        Ok "The admin is set (ADMIN_IDS or an admin who already signed in)."
    } else {
        Write-Host "    $l"
    }
}

if ($NoStart) { Ok "Ready. Start the bot with: powershell -ExecutionPolicy Bypass -File .\start.ps1"; exit 0 }

# ---------------------------------------------------------------- 9. start
Step "Starting the bot"
Warn "If the old bot is running with the same token, stop it first: only one program can read a bot's messages."
Ok "Open Telegram, go to @$botName and send /start"
if ($Demo) { Ok "Demo academy: send /demo to act as a teacher, mentor, head mentor or deputy" }
Write-Host "    Keep this window open while the bot works. Ctrl+C stops it."
Write-Host ""
& $venvPy main.py
