param(
    [Parameter(Mandatory = $true)][string]$Artist,
    [Parameter(Mandatory = $true)][string]$Title,
    [Parameter(Mandatory = $true)][string]$OutFile
)

Add-Type -AssemblyName System.Drawing

$width = 1200
$height = 1200
$bitmap = New-Object System.Drawing.Bitmap($width, $height)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
$graphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit

$background = [System.Drawing.Color]::FromArgb(26, 33, 51)
$accent = [System.Drawing.Color]::FromArgb(226, 178, 74)
$text = [System.Drawing.Color]::FromArgb(245, 245, 245)
$muted = [System.Drawing.Color]::FromArgb(168, 178, 194)

$graphics.Clear($background)
$brushAccent = New-Object System.Drawing.SolidBrush($accent)
$brushText = New-Object System.Drawing.SolidBrush($text)
$brushMuted = New-Object System.Drawing.SolidBrush($muted)
$penAccent = New-Object System.Drawing.Pen($accent, 10)

$graphics.FillRectangle($brushAccent, 90, 90, 180, 18)
$graphics.DrawRectangle($penAccent, 70, 70, 1060, 1060)

$fontArtist = New-Object System.Drawing.Font("Segoe UI", 40, [System.Drawing.FontStyle]::Bold)
$fontTitle = New-Object System.Drawing.Font("Segoe UI", 62, [System.Drawing.FontStyle]::Bold)
$fontSmall = New-Object System.Drawing.Font("Segoe UI", 24, [System.Drawing.FontStyle]::Regular)

$artistRect = New-Object System.Drawing.RectangleF(110, 170, 980, 120)
$titleRect = New-Object System.Drawing.RectangleF(110, 340, 980, 500)
$smallRect = New-Object System.Drawing.RectangleF(110, 1040, 980, 50)

$sf = New-Object System.Drawing.StringFormat
$sf.Alignment = [System.Drawing.StringAlignment]::Near
$sf.LineAlignment = [System.Drawing.StringAlignment]::Near
$sf.Trimming = [System.Drawing.StringTrimming]::EllipsisWord

$graphics.DrawString($Artist, $fontArtist, $brushMuted, $artistRect, $sf)
$graphics.DrawString($Title, $fontTitle, $brushText, $titleRect, $sf)
$graphics.DrawString("Generated cover", $fontSmall, $brushMuted, $smallRect, $sf)

$directory = Split-Path -Parent $OutFile
if (-not [string]::IsNullOrWhiteSpace($directory) -and -not (Test-Path -LiteralPath $directory)) {
    New-Item -ItemType Directory -Path $directory | Out-Null
}

$bitmap.Save($OutFile, [System.Drawing.Imaging.ImageFormat]::Jpeg)

$graphics.Dispose()
$bitmap.Dispose()
$brushAccent.Dispose()
$brushText.Dispose()
$brushMuted.Dispose()
$penAccent.Dispose()
$fontArtist.Dispose()
$fontTitle.Dispose()
$fontSmall.Dispose()
