<# Замер моделей на одной записи: каждая модель на процессоре и на видеокарте, по очереди.

    powershell -ExecutionPolicy Bypass -File rust\bench.ps1 "<запись>" -People 3

Результаты – рядом с папкой записи: «<имя> – замер\<устройство>\<имя>\<модель>\», время – «<имя> – замер\время.csv».
-Idle 15 – начать, когда за компьютером 15 минут никто не работает и он ничем не занят.
Прерванный замер продолжается той же командой: готовое не повторяется. Точность потом считается по выправленной расшифровке. #>
param([Parameter(Mandatory)][string]$Recording, [int]$People = -1, [string]$Lang = "ru",
      [string[]]$Models = @("gigaam-v4-rnnt-cpp", "gigaam-ml-v2", "whisper-small", "whisper-large-v3-turbo", "whisper-medium", "whisper-large-v3"),
      [string[]]$Devices = @("vulkan", "cpu"), [int]$Pause = 60, [int]$Idle)
$ErrorActionPreference = "Stop"
$Models = $Models -split ","; $Devices = $Devices -split "," # из командной строки список приходит одной строкой
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$names = @{ cpu = "процессор"; vulkan = "видеокарта" }
$exe = Join-Path $PSScriptRoot "target\release\soyka-probe.exe"
$rec = Get-Item -LiteralPath $Recording
$near = if ($rec.Directory.Name -eq $rec.BaseName) { $rec.Directory.Parent.FullName } else { $rec.DirectoryName }
$out = Join-Path $near "$($rec.BaseName) – замер"
$csv = Join-Path $out "время.csv"
New-Item -ItemType Directory -Force $out | Out-Null

# своя папка данных: журнал и голоса программы замер не трогает
$env:SOYKA_HOME = Join-Path $out "данные"
New-Item -ItemType Directory -Force $env:SOYKA_HOME | Out-Null
$dir = (Join-Path (Split-Path $PSScriptRoot) "models").Replace("\", "/")
[IO.File]::WriteAllText((Join-Path $env:SOYKA_HOME "settings.json"), "{`"models_dir`": `"$dir`"}")

# пока идёт замер, компьютер не засыпает; настройки питания не меняются
$awake = Add-Type -Name Awake -Namespace Soyka -PassThru -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint f);'
[void]$awake::SetThreadExecutionState([uint32]2147483649)
if ((Get-CimInstance Win32_Battery).BatteryStatus -contains 1) { Write-Host "Ноутбук работает от батареи: подключите питание, иначе время будет неверным" -ForegroundColor Yellow }

if ($Idle) {
    Add-Type -Namespace Soyka -Name Input -MemberDefinition @'
[StructLayout(LayoutKind.Sequential)] struct Last { public uint size; public uint time; }
[DllImport("user32.dll")] static extern bool GetLastInputInfo(ref Last l);
public static double Minutes() { var l = new Last { size = 8 }; GetLastInputInfo(ref l); return unchecked((uint)Environment.TickCount - l.time) / 60000.0; }
'@
    Write-Host "Замер начнётся, когда за компьютером $Idle мин никто не работает. Окно не закрывайте, начать сразу – клавиша Enter"
    $quiet = 0 # подряд проверок, когда процессор свободен
    while ($quiet -lt 3) {
        if ([Console]::KeyAvailable -and [Console]::ReadKey($true).Key -eq "Enter") { break }
        $free = [Soyka.Input]::Minutes() -ge $Idle -and (Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average -lt 20
        $quiet = if ($free) { $quiet + 1 } else { 0 }
        Start-Sleep 2
    }
}

# готовым считается прогон этой же записи с теми же настройками
$same = [ordered]@{ people = "$People"; lang = $Lang; size = "$($rec.Length)"; changed = $rec.LastWriteTimeUtc.ToString("s") }
$done = if (Test-Path -LiteralPath $csv) { Import-Csv -LiteralPath $csv -Encoding UTF8 } else { @() }
$n = 0; $all = $Models.Count * $Devices.Count; $failed = @()
foreach ($m in $Models) { foreach ($d in $Devices) {
    $n++
    Write-Host "`n[$n из $all] $m, $($names[$d]) – $(Get-Date -Format HH:mm)" -ForegroundColor Cyan
    if ($done | Where-Object { $x = $_; $x.model -eq $m -and $x.device -eq $d -and -not ($same.Keys | Where-Object { $x.$_ -ne $same[$_] }) }) { Write-Host "  уже есть"; continue }
    $own = Join-Path $out "$($names[$d])\$($rec.BaseName)"
    New-Item -ItemType Directory -Force $own | Out-Null
    $copy = Join-Path $own $rec.Name
    $old = Get-Item -LiteralPath $copy -ErrorAction SilentlyContinue
    if (-not $old -or $old.Length -ne $rec.Length -or $old.LastWriteTimeUtc -ne $rec.LastWriteTimeUtc) { Copy-Item -LiteralPath $rec.FullName $copy -Force }
    $last = ""
    & $exe $copy --model $m --lang $Lang --speakers --clusters $People --device $d --force | ForEach-Object { Write-Host $_; $last = $_ }
    if ($LASTEXITCODE -eq 0 -and $last -match "Текст за ([\d.]+) с, спикеры за ([\d.]+) с") {
        $row = [pscustomobject]([ordered]@{ model = $m; device = $d; text_sec = $Matches[1]; speakers_sec = $Matches[2]; date = Get-Date -Format s } + $same)
        try { $row | Export-Csv -LiteralPath $csv -Append -NoTypeInformation -Encoding UTF8 }
        catch { # файл открыт в Excel: замер из-за этого не останавливается
            $spare = Join-Path $out "время, $m, $d.csv"
            $row | Export-Csv -LiteralPath $spare -NoTypeInformation -Encoding UTF8
            Write-Host "  $csv занят, время – в $spare" -ForegroundColor Yellow
        }
        if ($n -lt $all) { Start-Sleep $Pause } # остыть: горячий процессор считает медленнее
    } else { $failed += "$m, $($names[$d])" }
} }
Write-Host "`nГотово. Время: $csv" -ForegroundColor Green
if ($failed) { Write-Host ("Не получилось: " + ($failed -join "; ")) -ForegroundColor Red; exit 1 }
