$ErrorActionPreference = 'Stop'
$utf = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding=$utf
[Console]::OutputEncoding=$utf
function Send-Result($obj) {
    [Console]::WriteLine((ConvertTo-Json -InputObject $obj -Compress -Depth 5))
    [Console]::Out.Flush()
}
$shell = New-Object -ComObject Shell.Application
$phones = @($shell.NameSpace(17).Items() | Where-Object { $_.Name -match 'iPhone|iPad' })
if ($phones.Count -ne 1) {
    if ($phones.Count -eq 0) {Send-Result @{error='missing'}} else {Send-Result @{error='multiple'}}
    exit 1
}
$items = [Collections.Generic.List[object]]::new()
$rows = [Collections.Generic.List[object]]::new()
function Read-AlbumFolder($folder,$prefix,$depth) {
    if ($depth -gt 7) {return}
    foreach ($item in $folder.Items()) {
        if ($item.IsFolder) {
            Read-AlbumFolder $item.GetFolder ($prefix+'/'+$item.Name) ($depth+1)
        } elseif ($item.Name -match '\.(heic|heif|jpe?g|png|gif|bmp|webp|tiff?)$') {
            $date=$item.ExtendedProperty('System.Photo.DateTaken')
            if (!$date) {$date=$item.ModifyDate}
            $stamp=([DateTimeOffset]$date).ToUnixTimeSeconds()
            $rows.Add(@{index=$items.Count;name=$item.Name;folder=$prefix;size=[long]$item.Size;date=$stamp})
            $items.Add($item)
        }
    }
}
Read-AlbumFolder ($phones[0].GetFolder) '' 0
if (!$rows.Count) {Send-Result @{error='trust'};exit 1}
Send-Result @{device=$phones[0].Path;items=$rows.ToArray()}
while ($null -ne ($line=[Console]::ReadLine())) {
    try {
        $req=ConvertFrom-Json -InputObject $line
        if ($req.op -eq 'meta') {Send-Result @{meta=@{}}; continue}
        $file=$items[[int]$req.index]
        $target=$shell.NameSpace([string]$req.dir)
        $target.CopyHere($file,1556)
        $path=Join-Path $req.dir $file.Name
        $limit=[DateTime]::UtcNow.AddSeconds(110)
        while (!(Test-Path -LiteralPath $path) -or (Get-Item -LiteralPath $path).Length -ne $file.Size) {
            if ([DateTime]::UtcNow -gt $limit) {throw 'timeout'}
            Start-Sleep -Milliseconds 150
        }
        Send-Result @{file=$file.Name}
    } catch {Send-Result @{error='read'}}
}
