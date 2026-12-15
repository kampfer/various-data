﻿#!/usr/bin/env pwsh
<#
.SYNOPSIS
    从远程服务器备份业务数据库到本地 backup/ 目录。

.DESCRIPTION
    在服务端用 SQLite 备份 API 生成一致性快照，压缩后通过 psftp 断点续传下载，并用 SHA256 校验。
    只读远程业务库，不修改、不删除远程数据库；校验通过后清理远程 /tmp 下的临时快照。

    运行时会提示输入 SSH 密码（输入不回显）。首次连接时 plink 会询问是否缓存主机密钥，
    输入 y 即可。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\backup_remote_db.ps1

.EXAMPLE
    .\deploy\backup_remote_db.ps1 -HostName 192.168.1.10 -User android -Port 2222
#>
[CmdletBinding()]
param(
    [string]$HostName = "192.168.1.10",
    [string]$User = "android",
    [int]$Port = 2222,
    [string]$RemoteDir = "/srv/various-data-scheduler",
    [string]$RemoteDb = "data/various_data.db",
    [string]$LocalDir = "",
    [switch]$KeepRemoteSnapshot
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
if (-not $LocalDir) {
    $LocalDir = Join-Path $Root "backup"
}
if (-not (Test-Path $LocalDir)) {
    New-Item -ItemType Directory -Path $LocalDir | Out-Null
}

$Plink = (Get-Command plink.exe -ErrorAction SilentlyContinue).Source
$Pscp = (Get-Command pscp.exe -ErrorAction SilentlyContinue).Source
$Psftp = (Get-Command psftp.exe -ErrorAction SilentlyContinue).Source
if (-not $Plink -or -not $Pscp -or -not $Psftp) {
    throw "未找到 plink/pscp/psftp，请安装 PuTTY 并加入 PATH"
}

$Target = "$User@$HostName"
$RemoteSnapshot = "/tmp/vdb-snapshot.db.gz"

Write-Host "远程: $Target`:$Port  目录: $RemoteDir  数据库: $RemoteDb"
$secure = Read-Host "请输入 $Target 的 SSH 密码" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $Password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $Password) {
    throw "密码为空"
}

$PlinkArgs = @("-ssh", "-P", "$Port", "-pw", $Password, "-batch", "-no-antispoof", $Target)
$PscpArgs = @("-P", "$Port", "-pw", $Password, "-batch")

Write-Host "==> [0/4] 验证 SSH 连接（首次连接请在提示时输入 y 缓存主机密钥）"
& $Plink @PlinkArgs "echo connected"
if ($LASTEXITCODE -ne 0) {
    throw "SSH 连接失败（退出码 $LASTEXITCODE）。若提示主机密钥未知，请先在终端执行一次 plink 并输入 y。"
}

function Invoke-Remote {
    param([string]$Command)
    $output = & $Plink @PlinkArgs $Command 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "远程命令失败（退出码 $LASTEXITCODE）：`n$($output -join "`n")"
    }
    return ($output | Out-String).Trim()
}

function Invoke-ResumableDownload {
    param(
        [string]$RemotePath,
        [string]$LocalPath,
        [int64]$ExpectedSize = 0,
        [int]$MaxAttempts = 10
    )

    $partial = Join-Path ([IO.Path]::GetTempPath()) "vdb-snapshot.db.gz"
    $partialDir = (Split-Path $partial).Replace('\', '/')
    $batchFile = Join-Path ([IO.Path]::GetTempPath()) "vdb-psftp.txt"
    if (Test-Path $partial) {
        Remove-Item $partial -Force
    }

    try {
        for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
            $before = if (Test-Path $partial) { (Get-Item $partial).Length } else { 0 }
            Write-Host "  尝试 $attempt/$MaxAttempts，已下载 $([math]::Round($before / 1MB, 1)) MB"

            # psftp 的命令语法把反斜杠当作转义符，这里统一使用正斜杠和相对文件名。
            $command = if ($before -eq 0) { "get" } else { "reget" }
            @"
lcd "$partialDir"
$command "$RemotePath" "vdb-snapshot.db.gz"
bye
"@ | Set-Content -Path $batchFile -Encoding Ascii

            & $Psftp -P $Port -pw $Password -batch -b $batchFile $Target
            $completed = ($LASTEXITCODE -eq 0)
            $after = if (Test-Path $partial) { (Get-Item $partial).Length } else { 0 }
            if ($completed -and ($ExpectedSize -le 0 -or $after -eq $ExpectedSize)) {
                Move-Item -Force $partial $LocalPath
                return
            }
            if ($after -le $before) {
                Write-Host "  连接中断且没有进展，3 秒后重试"
                Start-Sleep -Seconds 3
            }
        }
        throw "下载在 $MaxAttempts 次尝试后仍未完成"
    }
    finally {
        Remove-Item $batchFile -ErrorAction SilentlyContinue
    }
}

Write-Host "==> [1/4] 定位远程数据库"
$preflight = Invoke-Remote "cd $RemoteDir && ls -l $RemoteDb"
Write-Host $preflight

Write-Host "==> [2/4] 上传快照脚本并在服务端执行"
$pythonCode = @'
import gzip
import hashlib
import os
import shutil
import sqlite3

src_path = "__REMOTE_DB__"
snap_path = "/tmp/vdb-snapshot.db"
gz_path = snap_path + ".gz"
for path in (snap_path, gz_path):
    if os.path.exists(path):
        os.remove(path)

src = sqlite3.connect(src_path)
dst = sqlite3.connect(snap_path)
src.backup(dst)
print("quick_check", dst.execute("PRAGMA quick_check").fetchone()[0])
dst.close()
src.close()

with open(snap_path, "rb") as source, gzip.open(gz_path, "wb", compresslevel=1) as target:
    shutil.copyfileobj(source, target, 1024 * 1024)
print("size", os.path.getsize(gz_path))
os.remove(snap_path)

digest = hashlib.sha256()
with open(gz_path, "rb") as source:
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
print(digest.hexdigest(), gz_path)
'@
$pythonCode = $pythonCode.Replace("__REMOTE_DB__", $RemoteDb)
$tempScript = Join-Path ([IO.Path]::GetTempPath()) "vdb_snapshot.py"
$remoteScriptPath = "/tmp/vdb_snapshot.py"
[IO.File]::WriteAllText($tempScript, $pythonCode, (New-Object Text.UTF8Encoding($false)))

try {
    & $Pscp @PscpArgs $tempScript "${Target}:$remoteScriptPath" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "上传快照脚本失败（退出码 $LASTEXITCODE）"
    }
}
finally {
    Remove-Item $tempScript -ErrorAction SilentlyContinue
}

$remoteCommand = "cd $RemoteDir && if [ -x src/backend/.venv/bin/python ]; then src/backend/.venv/bin/python $remoteScriptPath; else python3 $remoteScriptPath; fi"
$snapshotOutput = & $Plink @PlinkArgs $remoteCommand 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "远程快照失败（退出码 $LASTEXITCODE）：`n$($snapshotOutput -join "`n")"
}
Write-Host ($snapshotOutput | Out-String).Trim()

$shaLine = $snapshotOutput | Where-Object { $_ -match '^[0-9a-fA-F]{64}\s' } | Select-Object -First 1
if (-not $shaLine) {
    throw "未能从远程输出中解析 SHA256"
}
$remoteHash = ($shaLine -split '\s+')[0].ToLower()

$sizeLine = $snapshotOutput | Where-Object { $_ -match '^size \d+' } | Select-Object -First 1
$remoteSize = if ($sizeLine) { [int64]($sizeLine -replace '^size\s+', '') } else { 0 }

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$dbName = [IO.Path]::GetFileNameWithoutExtension($RemoteDb)
$localFile = Join-Path $LocalDir "$dbName-remote-$stamp.db.gz"

Write-Host "==> [3/4] 单会话续传下载到 $localFile"
Invoke-ResumableDownload -RemotePath $RemoteSnapshot -LocalPath $localFile -ExpectedSize $remoteSize

if ($remoteSize -gt 0 -and (Get-Item $localFile).Length -ne $remoteSize) {
    throw "下载后文件大小与远程不一致"
}

Write-Host "==> [4/4] 校验 SHA256"
$localHash = (Get-FileHash $localFile -Algorithm SHA256).Hash.ToLower()
Write-Host "  远程: $remoteHash"
Write-Host "  本地: $localHash"
if ($localHash -ne $remoteHash) {
    throw "SHA256 不一致，文件可能损坏：$localFile"
}
Write-Host "  校验通过"

if (-not $KeepRemoteSnapshot) {
    Invoke-Remote "rm -f $RemoteSnapshot $remoteScriptPath" | Out-Null
    Write-Host "  已清理远程临时文件"
}

$sizeMb = [math]::Round((Get-Item $localFile).Length / 1MB, 1)
Write-Host ""
Write-Host "备份完成: $localFile ($sizeMb MB)"
Write-Host "恢复方法: 解压后替换目标机 data/$([IO.Path]::GetFileName($RemoteDb))，先停服务并备份原库。"
