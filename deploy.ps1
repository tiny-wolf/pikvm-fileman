param(
    [Parameter(Mandatory = $true)]
    [string]$PiKvm,
    [string]$User = "root",
    [int]$SshPort = 22
)

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$files = @("server.py", "msd.py", "usbswitch.py", "imageman.py", "netmon.py", "sysmon.py", "provisioner.py", "hidmanager.py", "hidproxy.py", "ui.html", "install.sh", "pikvm-provision.sh")

foreach ($f in $files) {
    if (-not (Test-Path (Join-Path $dir $f))) { throw "缺少文件: $f" }
}
foreach ($cmd in @("ssh", "scp")) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        throw "找不到 $cmd，请安装 Windows OpenSSH 客户端"
    }
}

$target = "$User@$PiKvm"
$sshOpts = @("-p", "$SshPort")
$scpOpts = @("-P", "$SshPort")

function Restore-Remote {
    & ssh @sshOpts $target "if [ -d /root/pikvm-fileman.bak ]; then cp -a /root/pikvm-fileman.bak/. /root/pikvm-fileman/ && systemctl restart pikvm-fileman; fi"
}

Write-Host "1/4 准备目录..."
& ssh @sshOpts $target "mkdir -p /root/pikvm-fileman"
if ($LASTEXITCODE -ne 0) { throw "SSH 连接失败（$target）" }

Write-Host "2/4 备份旧版本..."
& ssh @sshOpts $target "if [ -f /root/pikvm-fileman/server.py ]; then rm -rf /root/pikvm-fileman.bak && cp -a /root/pikvm-fileman /root/pikvm-fileman.bak && rm -f /root/pikvm-fileman.bak/config.json && rm -rf /root/pikvm-fileman.bak/__pycache__; else rm -rf /root/pikvm-fileman.bak; fi"
if ($LASTEXITCODE -ne 0) { throw "远程备份失败" }

Write-Host "3/4 上传文件..."
$sources = $files | ForEach-Object { Join-Path $dir $_ }
& scp @scpOpts @sources "${target}:/root/pikvm-fileman/"
if ($LASTEXITCODE -ne 0) {
    Restore-Remote
    throw "上传失败，已尝试回滚"
}

Write-Host "规范化脚本换行符..."
& ssh @sshOpts $target "find /root/pikvm-fileman -maxdepth 1 -name '*.sh' -exec sed -i 's/\r//' {} +"
if ($LASTEXITCODE -ne 0) {
    Restore-Remote
    throw "脚本换行符规范化失败，已尝试回滚"
}

Write-Host "4/4 安装、重启并做健康检查..."
& ssh @sshOpts $target "bash /root/pikvm-fileman/install.sh --update"
if ($LASTEXITCODE -ne 0) {
    Restore-Remote
    throw "远程更新失败，请查看上方输出"
}

Write-Host ""
Write-Host "完成: http://${PiKvm}:8081/  （页面底部可看到版本号）"