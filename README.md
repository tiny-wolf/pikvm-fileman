# PiKVM File Manager / PiKVM 虚拟 U 盘文件管理

[中文](#中文) | [English](#english)

PiKVM File Manager is a standalone web suite for PiKVM that lets you manage the virtual USB drive at file level, preview and control the target desktop, switch the main USB, create FAT32 images, monitor network/system stats, and run storage/identity provisioning tools — without modifying KVMD, nginx or `override.yaml`.

PiKVM 虚拟 U 盘文件管理器是一套运行在 PiKVM 上的独立 Web 套件：支持虚拟 U 盘文件级读写、目标机桌面预览与 HID 操作、主 USB 开关、创建 FAT32 镜像、网络/系统监控，以及存储扩容与设备身份重置工具；不修改 KVMD、nginx 或 `override.yaml`。

![Main UI (Chinese, dark)](docs/screenshots/main-dark-zh.png)

---

## 功能截图 / Screenshots

| 中文深色主界面 / Chinese dark UI | 英文浅色界面 / English light UI |
|---|---|
| ![main dark zh](docs/screenshots/main-dark-zh.png) | ![main light en](docs/screenshots/main-light-en.png) |
| 文件列表、分页、网络/系统状态栏、系统工具 / File list, pagination, network & system bars, system tools | 日间/夜间主题与中英文切换 / Day/night theme and Chinese/English switching |

| 桌面预览 + HID 操作 / Live desktop + HID | 新建 FAT32 镜像 / New FAT32 image |
|---|---|
| ![preview and HID](docs/screenshots/preview-hid-zh.png) | ![new image dialog](docs/screenshots/new-image-zh.png) |
| 实时画面（MJPEG 或 1 帧/秒快照）、可调大小、全屏、键盘/鼠标操作 / Live view (MJPEG or 1 fps snapshot), resizable, fullscreen, keyboard & mouse control | 自定义文件名与大小（64–32768 MB），自动选中新建镜像 / Custom name and size (64–32768 MB), auto-select the new image |

> 说明：截图中的文件为临时演示数据；桌面预览截图中的目标机画面已打码。
> Notes: files in the screenshots are temporary demo data; the target screen in the preview screenshot has been blurred.

---

## 中文

### 简介

PiKVM File Manager 以独立 systemd 服务运行在 PiKVM 上（默认端口 `8081`），通过调用 KVMD 已有的工具（`kvmd-otgmsd`、`kvmd-helper-otgmsd-remount`、KVMD/ustreamer 本地 socket）实现文件级管理；不修改 KVMD 配置、不修改 nginx、不写 `override.yaml`，卸载后即可完全还原。

### 功能特性

- **虚拟 U 盘文件管理**
  - 开始编辑时先把虚拟盘从目标机断开，再 loop 挂载 FAT32 镜像（`iocharset=utf8`，支持中文文件名）
  - 浏览、进入目录、上传、下载、删除文件/空目录、新建文件夹、分页（20–500/页或全部）
  - 显示总空间、剩余空间、文件大小与修改时间
  - 完成编辑后自动重新连接到目标机，并强制检查 `rw` 可写标志
- **FAT32 镜像管理**
  - 新建镜像：MBR 分区 + FAT32，支持自定义文件名和 64–32768 MB 大小
  - 列出已有镜像、显示剩余空间；新建后自动设为当前镜像
- **桌面预览与 HID 操作**
  - 支持 MJPEG 实时流或 1 帧/秒快照模式，可调显示大小、支持全屏
  - 点击“操作画面”后可发送键盘、鼠标移动/按键/滚轮事件，按 `Esc` 退出
  - HID 通过轻量代理进程 `hidproxy.py` 转发到 KVMD 本地 socket；自动探测 `kvmd-localhid` → `kvmd-vnc` / `kvmd-ipmi` / `kvmd-oled` → `root`，兼容 2025/2026 两代 KVMD 权限模型
- **主 USB 开关**
  - 直接通过 UDC unbind/bind 关闭或恢复整个主 USB（键盘、鼠标、U 盘一起断开）
  - 关闭前保存设备状态，重新打开时恢复
- **系统工具**
  - 查看卡片容量、MSD 分区、未分配空间、是否已扩容、证书状态
  - 扩容存储：把 MSD 分区扩到整卡并 `resize2fs`；已扩容时 UI、API 和脚本三层都会拒绝，不会重复扩容
  - 重置设备身份：重新生成 machine-id、SSH host key、KVMD 证书（需在 qKVM 重新信任新证书）
- **状态栏与界面**
  - 顶部实时显示网络协商速率/实时速率/累计流量、CPU 使用率与温度、内存使用率、时间
  - 支持日间/夜间主题、简体中文/English 切换
  - 页面内修改访问密码（会处理 PiKVM 只读 root：自动 `rw`/`ro`）
- **部署与维护**
  - 一条命令 Windows 部署脚本 `deploy.ps1`（上传、去 CRLF、`install.sh --update`、失败自动回滚）
  - `install.sh` 首次安装生成随机密码并创建 systemd 服务；`--update` 先备份、失败回滚
  - 版本号显示在页面底部

### 环境要求

- PiKVM（KVMD）系统，root SSH 可用
- `python3`、`kvmd-otgmsd`、`kvmd-helper-otgmsd-remount`、`losetup`、`mount`（KVMD 默认自带）
- 预览功能需要 ustreamer（KVMD streamer socket `/run/kvmd/ustreamer.sock`）
- 已验证环境：
  - PiKVM 2025 镜像：`kvmd-platform-v2-hdmi-rpi4 4.121-1`，内核 `6.12.56-1-rpi`（DIY V2 / CM4）
  - 2026 镜像：同名功能和 HID 探测逻辑均已适配

### 安装

**方式一：在 PiKVM 上直接安装**

```bash
# 把整个 pikvm-fileman 目录放到 /root/pikvm-fileman
cd /root/pikvm-fileman
bash install.sh
```

安装完成后终端会打印访问地址、用户名 `admin` 和随机生成的密码；服务名 `pikvm-fileman`，监听 `0.0.0.0:8081`。

**方式二：从 Windows 一条命令部署/更新**

```powershell
cd pikvm-fileman
.\deploy.ps1 -PiKvm 10.10.10.105
```

脚本会通过 `scp` 上传所有文件、去掉 `.sh` 的 CR、执行 `install.sh --update`，失败时自动回滚到 `/root/pikvm-fileman.bak`。

访问：`http://<PiKVM-IP>:8081/`（用户名 `admin`，密码为安装时打印的密码，可在页面“修改密码”中更换）。

### 更新与卸载

```bash
# 在设备上更新（带备份和失败回滚）
bash /root/pikvm-fileman/install.sh --update

# 卸载服务（保留 /root/pikvm-fileman 下的文件）
bash /root/pikvm-fileman/install.sh --uninstall
```

Windows 下直接再次执行 `.\deploy.ps1 -PiKvm <IP>` 即可更新。

### 配置 `config.json`

首次安装自动生成于 `/root/pikvm-fileman/config.json`，权限 `600`：

| 键 | 默认值 | 说明 |
|---|---|---|
| `password` | 随机生成 | Web 登录密码 |
| `image` | `/var/lib/kvmd/msd/flash.img`（部署后可改为 `USB.img`） | 当前虚拟盘镜像 |
| `image_dir` | `/var/lib/kvmd/msd` | 镜像目录 |
| `mountpoint` | `/run/pikvm-fileman/mnt` | 编辑时 loop 挂载点 |
| `index` | `0` | MSD LUN 编号 |
| `target_rw` | `rw` | 重新连接目标机时的读写模式 |
| `usb_init_delay` | `3.0` | USB 重新初始化等待秒数 |
| `ustreamer_socket` | `/run/kvmd/ustreamer.sock` | ustreamer Unix socket |
| `kvmd_socket` | `/run/kvmd/kvmd.sock` | KVMD Unix socket |
| `port` | `8081` | Web 端口 |
| `bind` | `0.0.0.0` | Web 监听地址 |
| `idle_detach_seconds` | `900` | 编辑空闲自动分离时间（秒） |
| `hid_user` | `kvmd-localhid`（可选） | 优先尝试的 HID 代理用户 |

### 项目结构

| 文件 | 作用 |
|---|---|
| `server.py` | HTTP 服务、Basic 认证、API 路由、静态 UI |
| `msd.py` | 虚拟 U 盘断开/挂载/重新连接、文件读写删、镜像选择 |
| `usbswitch.py` | 主 USB（UDC）开关与恢复 |
| `imageman.py` | FAT32 镜像创建与列表 |
| `hidmanager.py` / `hidproxy.py` | HID 代理进程管理与 KVMD 本地 socket 转发 |
| `netmon.py` | 网络接口速率与累计流量 |
| `sysmon.py` | CPU 占用/温度、内存、时钟 |
| `provisioner.py` / `pikvm-provision.sh` | 扩容与设备身份重置 |
| `ui.html` | 单页前端（中文/English、深色/浅色主题） |
| `install.sh` | 安装/更新/卸载脚本，创建 systemd 服务并自检 |
| `deploy.ps1` | Windows 一键上传与更新（失败回滚） |

### 注意事项

- 开始编辑会**先从目标机断开虚拟 U 盘**；请先在目标机里“安全弹出”，否则可能损坏镜像。编辑期间目标机看不到这块 U 盘。
- 不要格式化一个已经正常的 FAT32 镜像；如果目标机写保护，请检查 KVMD 的 Flash/RW 状态并重新枚举 USB。
- 关闭主 USB 会同时断开键盘、鼠标和 U 盘，等同于拔掉 USB 线。
- “扩容存储”只在未扩容时允许执行；“重置设备身份”会更换 SSH 密钥和 SSL 证书，qKVM 需要重新信任。
- HID 代理不需要修改 KVMD 用户组或配置；某些 2025 镜像 root 调用 KVMD 本地 socket 会返回 401，代理会自动切换到 `kvmd-localhid` 等有权限的用户。
- 更新前会在 `/root/pikvm-fileman.bak` 保存上一版本（不含 `config.json`），更新失败时自动回滚。

---

## English

### Overview

PiKVM File Manager runs as a standalone systemd service on PiKVM (default port `8081`). It drives KVMD's existing tools (`kvmd-otgmsd`, `kvmd-helper-otgmsd-remount`, KVMD/ustreamer local sockets) to provide file-level management of the virtual USB drive. It does not modify KVMD configuration, nginx or `override.yaml`, and can be fully removed by uninstalling the service.

### Features

- **Virtual USB drive file manager**
  - "Start editing" disconnects the virtual drive from the target, then loop-mounts the FAT32 image with `iocharset=utf8` (Chinese filenames supported)
  - Browse folders, upload, download, delete files/empty folders, create folders, paginate (20–500 per page or all)
  - Shows total/free space, file size and modification time
  - "Finish & reconnect" reattaches the drive to the target and verifies the `rw` flag
- **FAT32 image manager**
  - Create images with MBR + FAT32, custom names and sizes from 64 to 32768 MB
  - List existing images and free space; newly created images are selected automatically
- **Live desktop preview & HID control**
  - MJPEG stream or 1 fps snapshot mode, adjustable display size and fullscreen
  - "Control" enables keyboard, mouse move/button/wheel forwarding; press `Esc` to exit
  - HID events are forwarded by a small helper (`hidproxy.py`) to the KVMD local socket; it auto-probes `kvmd-localhid` → `kvmd-vnc` / `kvmd-ipmi` / `kvmd-oled` → `root`, working across 2025 and 2026 KVMD permission models
- **Main USB switch**
  - Disconnect/restore the whole main USB gadget via UDC unbind/bind (keyboard, mouse and drive together)
  - Saves state before turning off and restores it when turned back on
- **System tools**
  - Shows card size, MSD partition, unallocated space, expansion state and certificate state
  - Expand storage: expands the MSD partition to the full card and runs `resize2fs`; refused by UI, API and script when already expanded
  - Reset identity: regenerates machine-id, SSH host keys and KVMD certificates (qKVM must re-trust the new certificate)
- **Status bars & UI**
  - Top bar shows link speed, live throughput, cumulative traffic, CPU usage/temperature, memory usage and time
  - Day/night theme and Chinese/English switching
  - Change the web password inside the page (handles PiKVM's read-only root with `rw`/`ro`)
- **Deployment & maintenance**
  - One-command Windows deployment with `deploy.ps1` (upload, strip CR from `.sh`, run `install.sh --update`, automatic rollback on failure)
  - `install.sh` creates a systemd service and a random initial password; `--update` backs up first and rolls back on failure
  - Version is shown in the page footer

### Requirements

- PiKVM (KVMD) with root SSH access
- `python3`, `kvmd-otgmsd`, `kvmd-helper-otgmsd-remount`, `losetup`, `mount` (provided by KVMD)
- Preview requires ustreamer (KVMD streamer socket `/run/kvmd/ustreamer.sock`)
- Verified:
  - PiKVM 2025 image: `kvmd-platform-v2-hdmi-rpi4 4.121-1`, kernel `6.12.56-1-rpi` (DIY V2 / CM4)
  - PiKVM 2026 image: features and HID auto-probing are compatible

### Install

**Option 1: install directly on PiKVM**

```bash
# copy the whole pikvm-fileman directory to /root/pikvm-fileman
cd /root/pikvm-fileman
bash install.sh
```

The installer prints the URL, username `admin` and a generated password. The service is named `pikvm-fileman` and listens on `0.0.0.0:8081`.

**Option 2: one-command deploy/update from Windows**

```powershell
cd pikvm-fileman
.\deploy.ps1 -PiKvm 10.10.10.105
```

The script uploads all files with `scp`, removes CR from `.sh` files, runs `install.sh --update`, and rolls back to `/root/pikvm-fileman.bak` if anything fails.

Open `http://<PiKVM-IP>:8081/` (username `admin`, password printed by the installer; it can be changed in the UI).

### Update & Uninstall

```bash
# on the device: backup + rollback-safe update
bash /root/pikvm-fileman/install.sh --update

# remove the service (files in /root/pikvm-fileman are kept)
bash /root/pikvm-fileman/install.sh --uninstall
```

On Windows, simply run `.\deploy.ps1 -PiKvm <IP>` again.

### Configuration (`config.json`)

Generated on first install at `/root/pikvm-fileman/config.json` (mode `600`):

| Key | Default | Description |
|---|---|---|
| `password` | random | Web login password |
| `image` | `/var/lib/kvmd/msd/flash.img` (change to `USB.img` after deploy) | Current virtual drive image |
| `image_dir` | `/var/lib/kvmd/msd` | Image directory |
| `mountpoint` | `/run/pikvm-fileman/mnt` | Loop mount point while editing |
| `index` | `0` | MSD LUN index |
| `target_rw` | `rw` | Read/write mode when reconnecting to the target |
| `usb_init_delay` | `3.0` | Wait seconds after USB re-initialization |
| `ustreamer_socket` | `/run/kvmd/ustreamer.sock` | ustreamer Unix socket |
| `kvmd_socket` | `/run/kvmd/kvmd.sock` | KVMD Unix socket |
| `port` | `8081` | Web port |
| `bind` | `0.0.0.0` | Web bind address |
| `idle_detach_seconds` | `900` | Idle auto-detach timeout while editing (seconds) |
| `hid_user` | `kvmd-localhid` (optional) | Preferred HID proxy user |

### Project Structure

| File | Purpose |
|---|---|
| `server.py` | HTTP server, Basic auth, API routes, static UI |
| `msd.py` | Disconnect/mount/reattach the virtual drive, file operations, image selection |
| `usbswitch.py` | Main USB (UDC) switch and restore |
| `imageman.py` | FAT32 image creation and listing |
| `hidmanager.py` / `hidproxy.py` | HID proxy process management and KVMD local socket forwarding |
| `netmon.py` | Network interface link speed, rates and counters |
| `sysmon.py` | CPU usage/temperature, memory, clock |
| `provisioner.py` / `pikvm-provision.sh` | Storage expansion and identity reset |
| `ui.html` | Single-page frontend (Chinese/English, dark/light themes) |
| `install.sh` | Install/update/uninstall script, systemd unit and self-check |
| `deploy.ps1` | One-command Windows upload/update with rollback |

### Notes

- "Start editing" **disconnects the virtual USB drive from the target first**. Safely eject it on the target before continuing, or the image may be damaged. The target cannot see the drive while editing.
- Do not format a valid FAT32 image. If the target reports write protection, check the KVMD Flash/RW state and re-enumerate the USB gadget.
- "Disconnect main USB" also disconnects keyboard and mouse, like unplugging the USB cable.
- "Expand storage" is only allowed when the card is not expanded yet. "Reset identity" regenerates SSH host keys and SSL certificates; qKVM must re-trust the device.
- The HID proxy does not require KVMD group or config changes. On some 2025 images root receives 401 on the KVMD local socket; the proxy automatically switches to an authorized user such as `kvmd-localhid`.
- Before an update, `/root/pikvm-fileman.bak` keeps the previous version (excluding `config.json`) for automatic rollback.
