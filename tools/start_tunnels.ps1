<#
Opens one Cloudflare quick tunnel per shared service and prints the public URLs.

    powershell -ExecutionPolicy Bypass -File tools\start_tunnels.ps1                  # start all
    powershell -ExecutionPolicy Bypass -File tools\start_tunnels.ps1 -Only grafana    # add one
    powershell -ExecutionPolicy Bypass -File tools\start_tunnels.ps1 -Stop            # close all

-Only leaves running tunnels untouched, so the URLs already handed out keep working.

Each tunnel gets its OWN metrics port, which is how this script reads back the generated
hostname (quick tunnels only print it to their console). Do not kill cloudflared processes
by name without checking --url first: several run at once, one per service.

Quick-tunnel hostnames are random and change on every restart, so the URLs printed here
replace any link shared earlier. They are also unauthenticated at the edge: whoever holds
the URL reaches the service directly, so only the service's own login stands in the way.
#>
param([switch]$Stop, [string[]]$Only)

$CF = "C:\Program Files (x86)\cloudflared\cloudflared.exe"

$SERVICES = @(
    @{ name = "sandbox"; port = 8004; metrics = 20301; path = "/web/sandbox" }
    # swagger points at the SANDBOX app (8004), not QA (8003): whoever is handed this link is
    # exploring, and Execute writes real rows. On the sandbox stack that is harmless and the
    # tour's reset button undoes it; on QA those writes land in the database the regression
    # suite asserts against.
    @{ name = "swagger"; port = 8004; metrics = 20302; path = "/docs" }
    @{ name = "grafana"; port = 3000; metrics = 20303; path = "/d/olympus-token-usage/agent-token-usage?orgId=1" }
    @{ name = "jenkins"; port = 8080; metrics = 20304; path = "/job/Olympus-PLRS-Regression/" }
    @{ name = "apollo";  port = 8200; metrics = 20305; path = "/mcp" }
)

$logDir = Join-Path $PSScriptRoot "..\logs\tunnels"
$outFile = Join-Path $PSScriptRoot "..\logs\tunnels\URLS.txt"

if ($Stop) {
    $procs = Get-Process cloudflared -ErrorAction SilentlyContinue
    if ($procs) { $procs | Stop-Process -Force; "stopped $($procs.Count) tunnel(s)" }
    else { "no tunnel running" }
    return
}

if (-not (Test-Path $CF)) { throw "cloudflared not found at $CF" }
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }

$wanted = $SERVICES
if ($Only) {
    $wanted = $SERVICES | Where-Object { $Only -contains $_.name }
    $unknown = $Only | Where-Object { $SERVICES.name -notcontains $_ }
    if ($unknown) { throw "unknown service(s): $($unknown -join ', '). known: $($SERVICES.name -join ', ')" }
} else {
    $existing = Get-Process cloudflared -ErrorAction SilentlyContinue
    if ($existing) {
        "found $($existing.Count) tunnel(s) already running - stopping them so ports and URLs stay in sync"
        $existing | Stop-Process -Force
        Start-Sleep -Seconds 2
    }
}

# --- check each service is listening before spending a tunnel on it ---
# A plain TCP connect, NOT an HTTP request: a service that answers the root with a redirect
# (Grafana) or a 401 is up, but those make Invoke-WebRequest throw and read as "down".
$live = @()
foreach ($s in $wanted) {
    $client = New-Object System.Net.Sockets.TcpClient
    $up = $false
    try { $client.Connect("127.0.0.1", $s.port); $up = $client.Connected } catch { } finally { $client.Close() }
    if ($up) { $live += $s }
    else { Write-Warning "$($s.name): nothing listening on 127.0.0.1:$($s.port) - skipped" }
}
if (-not $live) { throw "no service to tunnel" }

foreach ($s in $live) {
    # Replace THIS service's tunnel if one is already up. Without this, -Only starts a second
    # tunnel for the same service and the old URL keeps working — pointing at whatever the old
    # entry said, which is exactly the confusion a re-point is meant to end. The metrics port is
    # per-service, so whoever holds it is this service's tunnel and nobody else's.
    $holder = Get-NetTCPConnection -State Listen -LocalPort $s.metrics -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty OwningProcess
    if ($holder) {
        Stop-Process -Id $holder -Force -ErrorAction SilentlyContinue
        "replacing the running $($s.name) tunnel (its old URL stops working)"
        Start-Sleep -Seconds 1
    }
    $log = Join-Path $logDir "$($s.name).log"
    Start-Process -FilePath $CF -WindowStyle Minimized -ArgumentList @(
        "tunnel", "--no-autoupdate",
        "--url", "http://localhost:$($s.port)",
        "--metrics", "127.0.0.1:$($s.metrics)",
        "--logfile", $log
    ) | Out-Null
}

"waiting for cloudflare to assign hostnames..."
$results = @()
foreach ($s in $live) {
    $host_name = $null
    foreach ($try in 1..30) {
        try {
            $r = Invoke-RestMethod -Uri "http://127.0.0.1:$($s.metrics)/quicktunnel" -TimeoutSec 3 -ErrorAction Stop
            if ($r.hostname) { $host_name = $r.hostname; break }
        } catch { }
        Start-Sleep -Seconds 1
    }
    if ($host_name) { $results += [pscustomobject]@{ Service = $s.name; Url = "https://$host_name$($s.path)" } }
    else { $results += [pscustomobject]@{ Service = $s.name; Url = "FAILED - see logs\tunnels\$($s.name).log" } }
}

""
$results | Format-Table -AutoSize

# keep URLs of tunnels this run did not touch (-Only), so the file stays the full list
$kept = @()
if ($Only -and (Test-Path $outFile)) {
    foreach ($line in Get-Content $outFile) {
        $name = ($line -split '\s+', 2)[0]
        if ($name -and ($results.Service -notcontains $name)) { $kept += $line }
    }
}
($kept + ($results | ForEach-Object { "$($_.Service.PadRight(8)) $($_.Url)" })) |
    Out-File -FilePath $outFile -Encoding utf8
"saved to $outFile"
"close every tunnel with:  powershell -ExecutionPolicy Bypass -File tools\start_tunnels.ps1 -Stop"
