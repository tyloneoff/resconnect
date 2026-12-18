param(
    [string]$OutputDirectory = $PSScriptRoot
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$sizes = 16, 32, 48, 64, 128, 180, 192, 512
$background = [System.Drawing.ColorTranslator]::FromHtml('#090b0d')
$accent = [System.Drawing.ColorTranslator]::FromHtml('#c9ff37')

foreach ($size in $sizes) {
    $bitmap = [System.Drawing.Bitmap]::new($size, $size)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.Clear([System.Drawing.Color]::Transparent)

    $scale = $size / 256.0
    $radius = 56 * $scale
    $diameter = $radius * 2
    $rect = [System.Drawing.RectangleF]::new(0, 0, $size, $size)
    $path = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $path.AddArc($rect.Left, $rect.Top, $diameter, $diameter, 180, 90)
    $path.AddArc($rect.Right - $diameter, $rect.Top, $diameter, $diameter, 270, 90)
    $path.AddArc($rect.Right - $diameter, $rect.Bottom - $diameter, $diameter, $diameter, 0, 90)
    $path.AddArc($rect.Left, $rect.Bottom - $diameter, $diameter, $diameter, 90, 90)
    $path.CloseFigure()
    $graphics.FillPath([System.Drawing.SolidBrush]::new($background), $path)

    $pen = [System.Drawing.Pen]::new($accent, 24 * $scale)
    $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
    $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round

    $arc1 = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $arc1.AddBezier(43 * $scale, 69 * $scale, 107 * $scale, 69 * $scale, 160 * $scale, 122 * $scale, 160 * $scale, 186 * $scale)
    $graphics.DrawPath($pen, $arc1)
    $arc2 = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $arc2.AddBezier(43 * $scale, 123 * $scale, 77 * $scale, 123 * $scale, 106 * $scale, 152 * $scale, 106 * $scale, 186 * $scale)
    $graphics.DrawPath($pen, $arc2)
    $arc3 = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $arc3.AddBezier(96 * $scale, 43 * $scale, 160 * $scale, 43 * $scale, 213 * $scale, 96 * $scale, 213 * $scale, 160 * $scale)
    $graphics.DrawPath($pen, $arc3)

    $target = Join-Path $OutputDirectory "favicon-${size}x${size}.png"
    $bitmap.Save($target, [System.Drawing.Imaging.ImageFormat]::Png)

    $arc1.Dispose()
    $arc2.Dispose()
    $arc3.Dispose()
    $pen.Dispose()
    $path.Dispose()
    $graphics.Dispose()
    $bitmap.Dispose()
}
