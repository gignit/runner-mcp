"""Shared PowerShell framing for local and SSH commands."""

# Windows PowerShell's legacy console encoding loses characters before they
# reach the capture pipes. Module auto-loading also emits progress XML there.
INIT = (
    "$ProgressPreference='SilentlyContinue'\n"
    "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)\n"
)
# -Command normally collapses every native nonzero status to 1.
EXIT = "\nif (!$?) { if ($LASTEXITCODE) {exit $LASTEXITCODE}; exit 1 }"
