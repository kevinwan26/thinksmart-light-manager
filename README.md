# ThinkSmart 灯带管理 0.2.0

适用于 Lenovo ThinkSmart Hub 11H0。便携中文小窗支持顶部小灯、底部灯环和双灯快捷操作。

| 功能 | Ubuntu 24.04 LTS x86_64 | Windows 10 / 11 x86_64 |
| --- | --- | --- |
| 刷新、复制状态、复位、日志 | 支持 | 支持 |
| 顶部、底部及双灯开关 | 支持，顶部关闭有约 40 秒过渡 | 独立开关和双灯关闭待适配 |
| 灯环格数 | 1–20 格 | 待适配 |
| 固定预设 | 恢复空闲、通话、来电、常亮、慢闪 | 恢复空闲、来电、常亮 |
| 音乐与律动 | 系统播放、麦克风或混合，电平格数或循环扫亮 | 待适配 |
| 读取当前实际灯态 | 待验证 | 待验证 |

**刷新**检查设备和写入权限。界面显示操作目标与指令回执，实物灯态需观察。**复制状态**复制设备、两盏灯的操作目标、运行状态及日志路径。**复位**发送设备空闲预设。

关闭顶部会进入约 40 秒的固件过渡。等待时仍可按底部开关，过渡结束后按最后一次选择处理。开启顶部使用空闲预设，再恢复底部目标，底部可能短暂变化。灯环格数控制点亮范围。独立调光及自定义颜色待适配。

## Ubuntu

解压后进入目录，安装桌面和音频依赖，然后启动。

```sh
sudo apt install python3-tk pulseaudio-utils
./thinksmart-light-manager
```

灯控使用当前账户已有的 HID 和 USB 访问权限。固定预设走 HID，格数和联动使用直接 USB。音频源通过桌面会话的 PipeWire-Pulse 或 PulseAudio 打开，点击「启动联动」后才采集，停止或关闭小窗时释放。应用只处理电平，不保存录音。

将应用装入当前用户菜单。小卡家庭智能中心也可以通过同一 Desktop ID 启动。

```sh
./install-user
gtk-launch thinksmart-light-manager.desktop
```

使用 `./install-user --remove` 卸载。便携版的 `--demo ready` 使用模拟设备和模拟音源。也可用 `missing`、`denied`、`unsupported` 查看其他设备状态。

日志位于 `$XDG_STATE_HOME/thinksmart-light-manager/manager.log`，默认是 `~/.local/state/thinksmart-light-manager/manager.log`。

## Windows

完整解压 ZIP，双击 `ThinkSmart 灯带管理.exe`。包内自带 CPython 3.14.10 x64、Tcl/Tk 和原生 HID 后端。启动器未签名。复位、来电和常亮使用 Windows 真机诊断匹配到的 HID 接口。新版图形入口待 Windows 真机复核。

PowerShell 可用 `& '.\ThinkSmart 灯带管理.exe' --demo ready` 打开模拟窗口。日志位于 `%LOCALAPPDATA%\thinksmart-light-manager\manager.log`。

## Android / Waydroid

APK 是 Ubuntu 灯控的配对客户端。灯板、声音采集和操作队列由 Ubuntu 小窗负责。Android 端通过 ADB 转发连接同一台 Ubuntu 主机，桥接仅绑定主机回环地址，配对码随窗口关闭失效。建议用在 ThinkSmart 上的 Waydroid，Android 模拟器也可用于演示。

1. Ubuntu 保持灯控权限正常。在解压目录运行 `./thinksmart-light-manager --android-bridge`。
2. 启动 Waydroid，安装 APK。使用本机 ADB 连接已启用调试的 Waydroid，按 Waydroid 实际显示的 IP 替换下面的占位地址。仅在明确选定的实例建立转发。
3. 打开 APK，点 Ubuntu 小窗的「复制 Android 配对码」，将 32 位配对码粘贴到 APK 再连接。用完后可在 Ubuntu 关闭小窗，或手动撤销 ADB 转发。 [Waydroid ADB 文档](https://docs.waydro.id/faq/using-adb-with-waydroid)

```sh
sudo apt install adb
waydroid app install ./thinksmart-light-manager-0.2.0-android.apk
adb connect WAYDROID_IP:5555
adb -s WAYDROID_IP:5555 reverse tcp:18727 tcp:18727
# 用完后撤销该设备上的转发
adb -s WAYDROID_IP:5555 reverse --remove tcp:18727
```

APK 没有原生架构依赖，要求 Android 9 或更新版本和近期的 Android System WebView。调试签名试用包可侧载。灯效可在 Ubuntu 使用 `--demo ready --android-bridge` 演示。通过 Android 启动联动后，可在两端停止。退出 Android 界面后 Ubuntu 仍会继续已启动的联动。

## 源码构建

桌面构建需要 Python 3、Pillow、`msiextract`、Zig 0.15.2。Windows 包下载并校验 Python.org 的 x64 MSI 组件。Android 构建需要 JDK 17 和 Android SDK Platform 35、Build Tools 35.0.0。正式自签可通过 `ANDROID_SIGNING_KEYSTORE` 指定自己的签名密钥库。

```sh
python3 tools/package.py --zig /path/to/zig
ANDROID_HOME=/path/to/sdk JAVA_HOME=/path/to/jdk ./android/build.sh
```

[双系统与灯控过程 Wiki](docs/Wiki.md)
