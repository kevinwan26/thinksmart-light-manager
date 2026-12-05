# Lenovo ThinkSmart Hub 11H0 改造记录

这台 2021 年 2 月生产的会议终端以约 800 元购入，配有 8 GB 内存和标称 128 GB SSD，原装 Windows 10 专业版。改造目标是保留 Windows，在 Ubuntu 上运行灯控和 Waydroid，再用一套横屏首页承接家庭设备和孩子的学习 App。

## 双系统安装

1. 在 Windows 备份重要文件，确认 BIOS 模式是 UEFI。若使用 BitLocker，事先保存恢复密钥，并按 Ubuntu 安装器要求处理。打开磁盘管理，从 C 盘压缩约 80 GB，留下未分配空间，同时核对 C 盘剩余可用容量。
2. 用 Rufus x64 写入 Ubuntu 24.04 LTS Desktop amd64 镜像。选择正确的目标 U 盘，使用 GPT 和 UEFI，并让 Rufus 自动选文件系统。启动盘无需持久分区。第一只 U 盘在 Windows 可读、在开机选单却遇不到。换普通 USB U 盘后成功启动。 [Ubuntu 制作启动盘](https://ubuntu.com/desktop/docs/en/24.04/how-to/create-a-bootable-usb-stick/) · [Ubuntu 24.04 下载](https://releases.ubuntu.com/24.04/)
3. 插入有线 USB 键盘，在联想启动画面按 **F12** 选择 UEFI U 盘。试用 Ubuntu，验证触摸屏、内置音响和网络。屏幕倒置时可进 **设置 → 显示器 → 方向 → 横屏翻转**，再确认触摸落点。
4. 用**交互式安装**选择**与 Windows Boot Manager 共存安装**。在提交前确认 Ubuntu 的目标空间以及 Windows、EFI 和恢复分区。自动方案无法识别预留空间时才选择手动分区，在那块未分配空间新建 ext4 并挂载到 `/`，现有 EFI 分区保留原内容。安装后分别启动 Ubuntu 和 Windows 验证。 [Ubuntu 安装说明](https://ubuntu.com/desktop/docs/en/24.04/tutorial/install-ubuntu-desktop/)

蓝牙键盘和触屏在开机引导菜单不一定可用。需要从 Ubuntu 单次重启进 Windows 时，可以先用 `sudo efibootmgr` 查到这台机器 **Windows Boot Manager** 的编号，再用 `sudo efibootmgr -n 编号` 写入一次性的 BootNext。完成后重启。下一次启动恢复原先的固件启动顺序。

## Waydroid 与家庭首页

在 Ubuntu 的 Wayland 会话安装 Waydroid，选 x86_64 VANILLA 镜像，优先安装与 x86_64 兼容的 APK。Waydroid 通过 Android 容器运行 App，Ubuntu 继续处理显示、系统音频和 USB 灯板。家庭首页启动时等 Waydroid 的应用列表就绪，再显示可打开的 App。 [Waydroid 安装文档](https://docs.waydro.id/usage/install-on-desktops)

- **学习页。** 横屏首页设计用大按钮通往学科、错题、唐诗和轻量益智游戏。学习伴侣方向是按年级、学期组织学习、复习、概要和可打印总结。
- **家庭页。** 时钟与家庭相册适合常驻。天气、环境、家庭设备快捷控制和更深的米家接入属于后续设计。灯控入口单独打开便携小窗。
- **家长管理。** 首页只放允许的入口。把安装和系统设置放到家长账户。孩子免密码自动进入的账户采用普通用户，再结合 Android 设备管理或锁定任务模式验证退出手势、系统设置入口和重启后的行为。仅把安装器图标藏起来无法形成完整限制。

## 灯控调试

11H0 带顶部小灯、铰链灯环和独立灯板。Ubuntu 通过 `17ef:a025` 的 HID 和直接 USB 控制路径发指令，独立灯板的 USB 标识是 `17ef:60de`。Windows 原厂系统下独立灯板由 `Hub60LedDrv` 绑定。 [联想规格](https://psref.lenovo.com/syspool/Sys/PDF/ThinkSmart/ThinkSmart_Hub/ThinkSmart_Hub_Spec.html) · [联想维修资料](https://smartsupport.lenovo.com/us/en/products/smart/smart-collaboration/thinksmart-hub-teams/solutions/ht511061-removal-and-replacement-videos-thinksmart-hub-11h0-11h1-11h2-11h3-11hg-11hh)

1. Ubuntu 用 `lsusb` 识别设备，再用随包 CLI 的 `hid-path` 和 `audio-usb-path` 定位匹配节点。核对桌面账户对相应节点的读写权限。
2. 先用摄像头拍下空闲状态，再对照 `ring-level 0`、`off --target both --wait` 和 `state idle`。日常操作可直接用小窗对应开关。
3. 只关顶部时，硬件会先闪红并走约 40 秒的关闭序列，随后按最后一次操作恢复底部。初步验收用一次固定机位录像配合时间日志，分别观察顶部和露出的底部弧段。
4. 音频联动分别测试系统播放、麦克风和混合输入。系统播放监视默认播放设备，麦克风监听默认输入。电平格数和循环扫亮都控制底部灯环。1–20 是点亮格数。固件渐变有固定低亮效果，连续亮度与任意颜色依旧待验证。
5. Windows 原生诊断匹配电话 HID 用途 `000B/0001` 和 3 字节输出报告。录像观察到来电灯效、恢复空闲和观察期内常亮。独立开关及音频模式仍待 Windows 适配。手机 APK 由 Ubuntu 代为控灯。

刷新小窗能重新检测设备和权限。写入返回用来核对指令发送结果，实际灯态用固定机位观察。顶部等待期间，底部开关继续接收操作，队列会合并相邻的底部指令。 [安装与使用](../README.md)

在 Ubuntu 包的解压目录可以直接执行下面的查询。

```sh
lsusb -d 17ef:a025
lsusb -d 17ef:60de
python3 app/thinksmart-led.py hid-path
python3 app/thinksmart-led.py audio-usb-path
```

需要复查一项灯效时，分别运行对应的一行并观察两盏灯。最后一行恢复空闲状态。

```sh
python3 app/thinksmart-led.py ring-level 0
python3 app/thinksmart-led.py off --target both --wait
python3 app/thinksmart-led.py ring-level 12
python3 app/thinksmart-led.py state idle
```

早期尝试使用 Hub 500 的 USB 控制流程，在 `0x1E` 等待完成标记时超时。日志里的状态 `0x00` 和清理步骤只能说明该次测试提前结束。这里的开关使用另行验证过的 11H0 路径。
