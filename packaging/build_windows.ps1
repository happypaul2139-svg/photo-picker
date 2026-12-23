$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

python -m pip install --upgrade pip
python -m pip install 'Pillow>=11.3' 'pillow-heif>=0.22' 'geonamescache>=3' 'pyinstaller>=6.10'

New-Item -ItemType Directory -Force -Path releases | Out-Null
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue dist, build

pyinstaller `
  --noconfirm --clean --windowed --onedir `
  --name "ShiguangAlbum" `
  --icon "packaging/icon.ico" `
  --add-data "index.html;." `
  --add-data "iphone.ps1;." `
  --add-data "pan;pan" `
  --hidden-import "pillow_heif" `
  --hidden-import "geonamescache" `
  --hidden-import "tkinter" `
  --hidden-import "tkinter.ttk" `
  --hidden-import "save" `
  --hidden-import "oauth" `
  --hidden-import "prompt" `
  --hidden-import "native_store" `
  --hidden-import "retrieve" `
  --paths "pan" `
  --collect-all "geonamescache" `
  --collect-all "pillow_heif" `
  app.py

$outZip = "releases/ShiguangAlbum-Windows-x64.zip"
Remove-Item -Force -ErrorAction SilentlyContinue $outZip
Compress-Archive -Path "dist/ShiguangAlbum/*" -DestinationPath $outZip -CompressionLevel Optimal
Get-Item $outZip | Select-Object Name, Length
