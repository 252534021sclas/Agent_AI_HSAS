# Render the MediCore mark at each native platform's resource densities.
Add-Type -AssemblyName System.Drawing
function Write-HsasMark([string]$File, [int]$Width, [int]$Height, [float]$Scale) {
    $bitmap = [Drawing.Bitmap]::new($Width,$Height,[Drawing.Imaging.PixelFormat]::Format24bppRgb)
    $canvas = [Drawing.Graphics]::FromImage($bitmap)
    $canvas.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $canvas.Clear([Drawing.ColorTranslator]::FromHtml('#083556'))
    $canvas.TranslateTransform($Width/2,$Height/2)
    $size = [Math]::Min($Width,$Height) * $Scale / 100
    $canvas.ScaleTransform($size,$size)
    $teal = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#06a99c'))
    $canvas.FillEllipse($teal,-49,-49,98,98)
    $canvas.FillRectangle([Drawing.Brushes]::White,-10,-30,20,60)
    $canvas.FillRectangle([Drawing.Brushes]::White,-30,-10,60,20)
    $bitmap.Save($File,[Drawing.Imaging.ImageFormat]::Png)
    $teal.Dispose()
    $canvas.Dispose()
    $bitmap.Dispose()
}
$res = Join-Path $PSScriptRoot 'android/app/src/main/res'
$density = @{mdpi=1;hdpi=1.5;xhdpi=2;xxhdpi=3;xxxhdpi=4}
foreach($key in $density.Keys) {
    $d=$density[$key]
    foreach($name in @('ic_launcher','ic_launcher_round')){
        Write-HsasMark "$res/mipmap-$key/$name.png" (48*$d) (48*$d) 0.8
    }
    Write-HsasMark "$res/mipmap-$key/ic_launcher_foreground.png" (108*$d) (108*$d) 0.58
    Write-HsasMark "$res/drawable-land-$key/splash.png" (480*$d) (320*$d) 0.28
    Write-HsasMark "$res/drawable-port-$key/splash.png" (320*$d) (480*$d) 0.28
}
Write-HsasMark "$res/drawable/splash.png" 768 768 0.22
$ios=Join-Path $PSScriptRoot 'ios/App/App/Assets.xcassets'
Write-HsasMark "$ios/AppIcon.appiconset/AppIcon-512@2x.png" 1024 1024 0.76
foreach ($suffix in @('','-1','-2')) {
    Write-HsasMark "$ios/Splash.imageset/splash-2732x2732$suffix.png" 2732 2732 0.15
}
