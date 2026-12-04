# Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.
# NUMA+Affinity Benchmark Suite — One-click runner
# Usage: powershell -ExecutionPolicy Bypass -File run_all_benchmarks.ps1 -Hardware R9-9950X-16C32T [-Version v0.6.5.0] [-SkipBuild] [-Force]

param(
    # Result folder name (e.g. i7-14700-20C28T, R9-9950X-16C32T). Required so another machine's data is never overwritten.
    [Parameter(Mandatory = $true)]
    [string]$Hardware,
    # Default: v{VERSION}.0
    [string]$Version = "",
    # Skip the release build and use the existing binaries
    [switch]$SkipBuild,
    # Overwrite existing result JSON files
    [switch]$Force
)

$ErrorActionPreference = "Stop"

# --- Paths ---
$Root = (git rev-parse --show-toplevel).Trim()
$Agent = "$env:LOCALAPPDATA\apex-agent\apex-agent.exe"
$BinDir = "$Root\apex_core\bin\release"
if (-not $Version) {
    $Version = "v$((Get-Content "$Root\VERSION" -Raw).Trim()).0"
}
$OutDir = "$Root\docs\apex_core\benchmark\$Version\$Hardware\data"

if (-not (Test-Path $Agent)) {
    Write-Host "[ERROR] apex-agent.exe not found at $Agent" -ForegroundColor Red
    exit 1
}

if ((Test-Path "$OutDir\*.json") -and -not $Force) {
    Write-Host "[ERROR] $OutDir already has results. Use -Force to overwrite." -ForegroundColor Red
    exit 1
}

# --- Release Build ---
if (-not $SkipBuild) {
    Write-Host "`n=== Release Build ===" -ForegroundColor Cyan
    & $Agent queue build release
    if ($LASTEXITCODE -ne 0) { Write-Host "[ERROR] Build failed" -ForegroundColor Red; exit 1 }
}

# --- Output Directory ---
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Write-Host "`nOutput: $OutDir`n" -ForegroundColor Green

# --- Benchmark Lists ---
$Micro = @(
    "mpsc_queue", "spsc_queue", "allocators", "ring_buffer",
    "frame_codec", "dispatcher", "timing_wheel", "serialization",
    "session_lifecycle", "intrusive_vs_shared"
)

$IntegrationOff = @(
    "architecture_comparison", "scaling_diagnostics", "cross_core_latency",
    "cross_core_message_passing", "frame_pipeline", "session_throughput"
)

$IntegrationOn = @(
    "architecture_comparison", "scaling_diagnostics", "cross_core_latency",
    "cross_core_message_passing", "frame_pipeline", "session_throughput"
)

# Scaling benchmarks time until the last worker finishes, so one slow worker moves the result.
# Run them 5 times; the reports use the median. No --benchmark_enable_random_interleaving: it prints
# nothing until every repetition is done, and the queue watchdog kills a run after 2 minutes of silence.
# (ASCII only: Windows PowerShell 5.1 reads this BOM-less file in the ANSI code page.)
$Repeated = @("architecture_comparison", "scaling_diagnostics")
$RepeatArgs = @("--benchmark_repetitions=5")

$Total = $Micro.Count + $IntegrationOff.Count + $IntegrationOn.Count
$Current = 0
$Failed = @()

function Invoke-Benchmark {
    param([string]$Name, [string]$OutFile, [string[]]$ExtraArgs = @())
    $script:Current++
    $Exe = "$BinDir\bench_$Name.exe"
    $AgentArgs = @("queue", "benchmark", $Exe) + $ExtraArgs + @(
        "--benchmark_format=json",
        "--benchmark_out=$OutFile"
    )
    $Label = if ($ExtraArgs -contains '--affinity=on') { ' (affinity ON)' } else { '' }
    Write-Host "[$script:Current/$Total] $Name$Label" -ForegroundColor Yellow
    & $Agent @AgentArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  [WARN] $Name failed (exit $LASTEXITCODE)" -ForegroundColor Red
        $script:Failed += "$Name$Label"
    } else {
        Write-Host "  [OK]" -ForegroundColor Green
    }
}

# --- Micro Benchmarks ---
Write-Host "=== Micro Benchmarks ($($Micro.Count)) ===" -ForegroundColor Cyan
foreach ($name in $Micro) {
    Invoke-Benchmark -Name $name -OutFile "$OutDir\$name.json"
}

# --- Integration OFF ---
Write-Host "`n=== Integration Benchmarks - Affinity OFF ($($IntegrationOff.Count)) ===" -ForegroundColor Cyan
foreach ($name in $IntegrationOff) {
    $Extra = @()
    if ($Repeated -contains $name) { $Extra += $RepeatArgs }
    Invoke-Benchmark -Name $name -OutFile "$OutDir\$name.json" -ExtraArgs $Extra
}

# --- Integration ON ---
Write-Host "`n=== Integration Benchmarks - Affinity ON ($($IntegrationOn.Count)) ===" -ForegroundColor Cyan
foreach ($name in $IntegrationOn) {
    $Extra = @("--affinity=on")
    if ($Repeated -contains $name) { $Extra += $RepeatArgs }
    Invoke-Benchmark -Name $name -OutFile "$OutDir\${name}_affinity.json" -ExtraArgs $Extra
}

# --- Summary ---
$Files = Get-ChildItem -Path $OutDir -Filter "*.json" | Measure-Object
Write-Host "`n=== Complete ===" -ForegroundColor Green
Write-Host "Generated $($Files.Count) files in $OutDir"
if ($Failed.Count -gt 0) {
    Write-Host "Failed: $($Failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "Next: write metadata.json, then commit the data folder."
