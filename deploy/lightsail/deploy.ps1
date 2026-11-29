<#
Deploys the weather API and the static sites to the AWS Lightsail server that also runs the jobs board.
Run it from the idcweather folder on this PC, after "aws login":

    powershell -ExecutionPolicy Bypass -File deploy\lightsail\deploy.ps1

  https://weather.panoulis.dev   the weather page (web\) and its API (weather_api.py)
  https://run.panoulis.dev       the running site (..\running_hours_web)
  https://bright.panoulis.dev    the DDCBright site (..\ddcbright\docs)
  https://panoulis.dev           the portfolio (..\coming-soon); www.panoulis.dev redirects there

Every address must point to the server's static IP first (A records at Porkbun, and no AAAA records
elsewhere): the script checks and stops otherwise, because Caddy can only get an HTTPS certificate for
an address that reaches it. The jobs board's own setup is left alone (see setup.sh).

Options: -Instance and -Region name the Lightsail instance; -Domain the main address; -RunningSite and
-Homepage and -Ddcbright the other projects' folders; -Anyway deploys even if some addresses don't point to the server
yet (Caddy gets their certificates by itself once they do; their checks are skipped).
#>
param(
    [string]$Instance = 'debian',
    [string]$Region = 'eu-central-1',
    [string]$Domain = 'panoulis.dev',
    [string]$RunningSite = '..\running_hours_web',
    [string]$Homepage = '..\coming-soon',
    [string]$Ddcbright = '..\ddcbright',
    [switch]$Anyway
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $repo
$utf8 = New-Object System.Text.UTF8Encoding $false

function Write-Lf([string]$path, [string]$text) { [IO.File]::WriteAllText($path, ($text -replace "`r`n", "`n"), $utf8) }
function Step([string]$msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }

foreach ($c in 'aws', 'ssh', 'scp', 'curl.exe') {
    if (-not (Get-Command $c -ErrorAction SilentlyContinue)) { throw "$c is not installed or not on PATH" }
}
# Windows' own tar: Git's GNU tar would read "C:\..." as a remote host.
$tarExe = Join-Path $env:SystemRoot 'System32\tar.exe'
if (-not (Test-Path $tarExe)) { throw "$tarExe not found" }
$awsExe = (Get-Command aws -CommandType Application | Select-Object -First 1).Source
$RunningSite = (Resolve-Path $RunningSite).Path
$Homepage = (Resolve-Path $Homepage).Path
$Ddcbright = (Resolve-Path $Ddcbright).Path

function Aws([string[]]$a) {
    $out = & $awsExe @a --region $Region --output json
    if ($LASTEXITCODE) { throw "aws $($a -join ' ') failed" }
    if ($out) { ($out | Out-String) | ConvertFrom-Json }
}

$hosts = @($Domain, "www.$Domain", "weather.$Domain", "run.$Domain", "bright.$Domain")
$tmp = Join-Path $env:TEMP 'panoulis-deploy'
if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
New-Item -ItemType Directory $tmp | Out-Null
try {
    Step 'AWS sign-in'
    $ErrorActionPreference = 'Continue'
    & $awsExe sts get-caller-identity --region $Region --output json 2>$null | Out-Null
    $signedIn = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = 'Stop'
    if (-not $signedIn) { throw 'The AWS CLI is not signed in. Run "aws login", then run this script again.' }

    Step "The Lightsail instance $Instance"
    $state = (Aws @('lightsail', 'get-instance-state', '--instance-name', $Instance)).state.name
    if ($state -ne 'running') { throw "$Instance is $state, not running." }
    $sip = @((Aws @('lightsail', 'get-static-ips')).staticIps) | Where-Object { $_.attachedTo -eq $Instance } | Select-Object -First 1
    if (-not $sip) { throw "$Instance has no static IP." }
    $ip = $sip.ipAddress
    Write-Host "running, static IP $ip"

    Step 'Addresses (A records at Porkbun)'
    # Asks the domain's own nameservers: public resolvers keep old answers for a while, but the
    # certificate authority goes by what these say
    $ns = @(Resolve-DnsName $Domain -Type NS -Server 1.1.1.1 -DnsOnly -ErrorAction Stop | Where-Object { $_.Type -eq 'NS' }).NameHost |
        Select-Object -First 1
    if (-not $ns) { throw "Couldn't find $Domain's nameservers." }
    Write-Host "asking $ns"
    $wrong = @()
    foreach ($h in $hosts) {
        $a = @(Resolve-DnsName $h -Type A -Server $ns -DnsOnly -ErrorAction SilentlyContinue | Where-Object { $_.Type -eq 'A' }).IPAddress
        $aaaa = @(Resolve-DnsName $h -Type AAAA -Server $ns -DnsOnly -ErrorAction SilentlyContinue | Where-Object { $_.Type -eq 'AAAA' }).IPAddress
        if ("$a" -eq $ip -and -not $aaaa) { Write-Host "$h -> $ip"; continue }
        $wrong += $h
        $now = (@($a) + @($aaaa) | Where-Object { $_ }) -join ', '
        Write-Warning "$h points to '$(if ($now) { $now } else { 'nothing' })'; it needs one A record, $ip, and no AAAA record."
    }
    if ($wrong -and -not $Anyway) { throw 'Fix those records at Porkbun, wait a few minutes, and run this again (or add -Anyway).' }

    Step 'SSH access (temporary key from Lightsail)'
    $ad = (Aws @('lightsail', 'get-instance-access-details', '--instance-name', $Instance, '--protocol', 'ssh')).accessDetails
    $key = (Join-Path $tmp 'key') -replace '\\', '/'
    Write-Lf $key $ad.privateKey
    Write-Lf "$key-cert.pub" $ad.certKey
    icacls ($key -replace '/', '\') /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
    if (-not $ad.hostKeys) { throw 'Lightsail has not published the host keys yet: try again in a minute.' }
    $known = (Join-Path $tmp 'known_hosts') -replace '\\', '/'
    Write-Lf $known ((@($ad.hostKeys | ForEach-Object { "$ip $($_.algorithm) $($_.publicKey)" }) -join "`n") + "`n")
    $sshOpts = @('-i', $key, '-o', 'IdentitiesOnly=yes', '-o', "UserKnownHostsFile=$known",
        '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=15', '-o', 'BatchMode=yes')
    $target = "$($ad.username)@$ip"

    Step 'Packing the API and the sites'
    $bundle = Join-Path $tmp 'bundle'
    $api = New-Item -ItemType Directory (Join-Path $bundle 'api')
    Copy-Item 'pyproject.toml', 'weather_api.py', 'weather_model_accuracy.py' $api
    # Only what each page serves: no tests, node_modules or drafts
    $sites = @{
        weather = @{ From = (Join-Path $repo 'web'); Files = @('index.html', 'app.js', 'fonts', 'sentry-11.1.0.min.js') }
        run     = @{ From = $RunningSite; Files = @('index.html', 'app.js', 'rules.js', 'fonts') }
        home    = @{ From = $Homepage; Files = @('index.html', 'privacy.html', 'img', 'fonts') }
        bright  = @{ From = (Join-Path $Ddcbright 'docs'); Files = @('index.html', 'img') }
    }
    foreach ($name in $sites.Keys) {
        $dest = New-Item -ItemType Directory (Join-Path $bundle "sites\$name")
        foreach ($f in $sites[$name].Files) { Copy-Item -Recurse (Join-Path $sites[$name].From $f) $dest }
    }
    Write-Lf (Join-Path $bundle 'setup.sh') ([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'setup.sh')))
    Write-Lf (Join-Path $bundle 'sites.caddy') @"
# Written by idcweather's deploy\lightsail\deploy.ps1
$Domain {
	encode zstd gzip
	root * /srv/sites/home
	file_server
}

www.$Domain {
	redir https://$Domain{uri} permanent
}

# The weather page, with its API on the same address
weather.$Domain {
	encode zstd gzip
	@api path /best-model /hourly-forecast /calendar.ics /docs /openapi.json
	handle @api {
		reverse_proxy 127.0.0.1:8090
	}
	handle {
		root * /srv/sites/weather
		file_server
	}
}

run.$Domain {
	encode zstd gzip
	root * /srv/sites/run
	file_server
}

# DDCBright, with the latest release's details that this server fetches from GitHub (see setup.sh)
bright.$Domain {
	encode zstd gzip
	handle /release.json {
		root * /var/lib/bright-release
		file_server
	}
	handle {
		root * /srv/sites/bright
		file_server
	}
}
"@
    $tgz = Join-Path $tmp 'bundle.tgz'
    & $tarExe -czf $tgz -C $bundle .
    if ($LASTEXITCODE) { throw 'Packing failed.' }

    Step 'Installing on the server'
    Push-Location $tmp
    & scp @sshOpts 'bundle.tgz' "${target}:/tmp/panoulis-bundle.tgz"
    $rc = $LASTEXITCODE
    Pop-Location
    if ($rc) { throw 'Upload failed.' }
    & ssh @sshOpts $target "rm -rf /tmp/panoulis-bundle && mkdir /tmp/panoulis-bundle && tar -xzf /tmp/panoulis-bundle.tgz -C /tmp/panoulis-bundle && sudo bash /tmp/panoulis-bundle/setup.sh; rc=`$?; sudo rm -rf /tmp/panoulis-bundle /tmp/panoulis-bundle.tgz; exit `$rc"
    if ($LASTEXITCODE) { throw 'Setup on the server failed: see the output above.' }

    Step 'Checking the addresses'
    $checks = [ordered]@{
        "https://$Domain/"                                            = '200'
        "https://$Domain/privacy.html"                                = '200'
        "https://www.$Domain/"                                        = '301'
        "https://weather.$Domain/"                                    = '200'
        "https://weather.$Domain/hourly-forecast?lat=37.98&lon=23.73" = '200'
        "https://weather.$Domain/calendar.ics?name=Athens&lat=37.98&lon=23.73&e=20261202T080000Z/20261202T120000Z/10/11/13" = '200'
        "https://run.$Domain/"                                        = '200'
        "https://bright.$Domain/"                                     = '200'
        "https://bright.$Domain/release.json"                         = '200'
        "https://jobs.$Domain/"                                       = '401'  # the jobs board, still behind its login
    }
    $failed = @()
    foreach ($url in $checks.Keys) {
        if ($wrong -contains ([uri]$url).Host) { Write-Host "skipped $url (its address doesn't point here yet)"; continue }
        $code = ''
        # Straight to the server, so this PC's DNS cache can't answer with an old address
        $resolve = "$(([uri]$url).Host):443:$ip"
        for ($n = 0; $n -lt 24; $n++) {  # Caddy may still be getting the certificates
            $code = & curl.exe -s -o NUL -w '%{http_code}' --max-time 60 --resolve $resolve $url
            if ($code -eq $checks[$url]) { break }
            Start-Sleep 5
        }
        if ($code -eq $checks[$url]) { Write-Host "$code $url" } else { Write-Warning "$url answered '$code', expected $($checks[$url])"; $failed += $url }
    }
    if ($failed) { throw 'Some addresses did not answer as expected: see above.' }
    Write-Host "`nDone: https://$Domain, https://weather.$Domain, https://run.$Domain, https://bright.$Domain" -ForegroundColor Green
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
