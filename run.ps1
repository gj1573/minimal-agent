# Real-model launcher for PowerShell (same temp env mapping as run.sh / README section 2).
# No key is written to code or disk: only the system env var name DEEPSEEK_API_KEY
# is referenced, its value is never printed or logged. .env is NOT auto-loaded.
#
# Usage (PowerShell):
#   .\run.ps1                        interactive REPL
#   .\run.ps1 "calc 12 x 7"          one-shot question
#   .\run.ps1 --trace "1 / 0"        pass through any CLI args
$ErrorActionPreference = "Stop"
if (-not $env:DEEPSEEK_API_KEY) {
    [Console]::Error.WriteLine("DEEPSEEK_API_KEY is not set; configure it in Windows user/system environment variables first")
    exit 2
}

$names = @("AGENT_API_BASE", "AGENT_API_KEY", "AGENT_MODEL", "AGENT_TIMEOUT")
$saved = @{}
foreach ($name in $names) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
try {
    $env:AGENT_API_BASE = "https://api.deepseek.com"
    $env:AGENT_API_KEY  = $env:DEEPSEEK_API_KEY
    $env:AGENT_MODEL    = "deepseek-flash"
    $env:AGENT_TIMEOUT  = "60"
    & python -B "$PSScriptRoot/cli.py" @args
    $code = $LASTEXITCODE
} finally {
    # Restore the caller's environment so the key does not linger in the session.
    foreach ($name in $names) {
        if ($null -eq $saved[$name]) {
            Remove-Item "Env:$name" -ErrorAction SilentlyContinue
        } else {
            [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process")
        }
    }
}
exit $code
