$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$chipViewDist = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'dist'))
$chipViewExe = Join-Path $chipViewDist 'ChipView.exe'

# 关闭本项目发布目录中的运行实例，再覆盖同一路径。
$chipViewRunning = @(Get-CimInstance Win32_Process -Filter "Name='ChipView.exe'" | Where-Object {
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith($chipViewDist + '\', [StringComparison]::OrdinalIgnoreCase)
})
foreach ($chipViewProcess in $chipViewRunning) {
    Stop-Process -Id $chipViewProcess.ProcessId -Force -ErrorAction SilentlyContinue
}
if ($chipViewRunning.Count) {
    Wait-Process -Id $chipViewRunning.ProcessId -Timeout 10 -ErrorAction SilentlyContinue
    Write-Host ('Closed ChipView processes: ' + $chipViewRunning.Count)
}

& python -m PyInstaller --clean --noconfirm --distpath $chipViewDist (Join-Path $PSScriptRoot 'ChipView.spec')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 通知资源管理器重新读取同一路径EXE的图标。
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ChipViewShellRefresh {
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    public struct FileInfo {
        public IntPtr icon;
        public int iconIndex;
        public uint attributes;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=260)] public string displayName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=80)] public string typeName;
    }
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr SHGetFileInfo(string path, uint attributes, out FileInfo info, uint size, uint flags);
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    public static extern void SHUpdateImage(string path, int iconIndex, uint flags, int imageIndex);
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    public static extern void SHChangeNotify(uint eventId, uint flags, string item1, IntPtr item2);
    [DllImport("shell32.dll", EntryPoint="SHChangeNotify")]
    public static extern void ResetIconAssociations(uint eventId, uint flags, IntPtr item1, IntPtr item2);
}
'@
$chipViewFileInfo = New-Object ChipViewShellRefresh+FileInfo
$chipViewImageList = [ChipViewShellRefresh]::SHGetFileInfo($chipViewExe, 0, [ref]$chipViewFileInfo,
    [uint32][Runtime.InteropServices.Marshal]::SizeOf($chipViewFileInfo), 0x4001)
if ($chipViewImageList -ne [IntPtr]::Zero) {
    [ChipViewShellRefresh]::SHUpdateImage($chipViewExe, 0, 0, $chipViewFileInfo.iconIndex)
}
[ChipViewShellRefresh]::ResetIconAssociations(0x08000000, 0x1000, [IntPtr]::Zero, [IntPtr]::Zero)
[ChipViewShellRefresh]::SHChangeNotify(0x2000, 0x1005, $chipViewExe, [IntPtr]::Zero)
[ChipViewShellRefresh]::SHChangeNotify(0x1000, 0x1005, $chipViewDist, [IntPtr]::Zero)
$chipViewIconRefresh = Join-Path $env:WINDIR 'System32\ie4uinit.exe'
if (Test-Path -LiteralPath $chipViewIconRefresh) { & $chipViewIconRefresh -show }

# 构建成功后清理旧发布位置，只保留标准路径的一个程序。
foreach ($chipViewOld in Get-ChildItem -LiteralPath $chipViewDist -Filter 'ChipView.exe' -File -Recurse) {
    if ($chipViewOld.FullName -ne $chipViewExe -and
        $chipViewOld.FullName.StartsWith($chipViewDist + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Remove-Item -LiteralPath $chipViewOld.FullName
    }
}
$chipViewOldDir = Join-Path $chipViewDist 'update'
if ((Test-Path -LiteralPath $chipViewOldDir -PathType Container) -and
    @(Get-ChildItem -LiteralPath $chipViewOldDir -Force).Count -eq 0) {
    Remove-Item -LiteralPath $chipViewOldDir
}
Write-Host ('Built: ' + $chipViewExe)
