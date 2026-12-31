# UVLE: reads text from local images with the OCR engine built into Windows (Windows.Media.Ocr). Offline: no network,
# no download, no registry change. Input: a UTF-8 list of image paths. Output: one JSON object per image.
param([Parameter(Mandatory=$true)][string]$ListFile, [Parameter(Mandatory=$true)][string]$OutFile,
      [Parameter(Mandatory=$true)][string]$Lang)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
[void][Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Operation($op, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $task.Wait()
    $task.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language $Lang))
if ($null -eq $engine) { [Console]::Error.WriteLine("no OCR language pack for $Lang"); exit 3 }
$utf8 = New-Object Text.UTF8Encoding $false
$out = New-Object IO.StreamWriter($OutFile, $false, $utf8)
try {
    foreach ($path in [IO.File]::ReadAllLines($ListFile, $utf8)) {
        $file = [IO.File]::OpenRead($path)
        try {
            $ras = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($file)
            $decoder = Wait-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Wait-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $result = Wait-Operation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $lines = New-Object Collections.ArrayList
            foreach ($line in $result.Lines) {
                $x0 = 1e9; $y0 = 1e9; $x1 = 0; $y1 = 0
                foreach ($w in $line.Words) {
                    $r = $w.BoundingRect
                    $x0 = [Math]::Min($x0, $r.X); $y0 = [Math]::Min($y0, $r.Y)
                    $x1 = [Math]::Max($x1, $r.X + $r.Width); $y1 = [Math]::Max($y1, $r.Y + $r.Height)
                }
                [void]$lines.Add(@{ text = $line.Text; box = @([int]$x0, [int]$y0, [int]($x1 - $x0), [int]($y1 - $y0)) })
            }
            $out.WriteLine((ConvertTo-Json -Compress -Depth 5 @{ lines = $lines.ToArray() }))
            $bitmap.Dispose()
        } finally { $file.Dispose() }
    }
} finally { $out.Dispose() }
