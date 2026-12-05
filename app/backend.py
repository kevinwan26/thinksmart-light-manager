"""Device discovery and the supported command surface for the desktop app."""

import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path
import shutil
import subprocess
import sys

APP_DIR = Path(__file__).resolve().parent
PRESETS = {"idle": "恢复空闲", "call": "通话", "ringing": "来电", "steady": "常亮", "slow-blink": "慢闪"}
INPUTS = {"playback": "系统播放", "mic": "麦克风", "both": "播放与麦克风"}
EFFECTS = {"meter": "电平格数", "sweep": "循环扫亮"}


@dataclass(frozen=True)
class Availability:
    status: str
    detail: str
    fixed: bool = False
    direct: bool = False
    audio: bool = False


class Backend:
    def __init__(self, demo=None):
        self.demo = demo
        self.cli = APP_DIR / "thinksmart-led.py"
        if not self.cli.is_file():
            self.cli = APP_DIR.parent.parent / "thinksmart-led" / "thinksmart-led.py"
        self.windows_cli = APP_DIR / "light-native.exe"
        self.presets = PRESETS
        if sys.platform == "win32" and not demo:
            self.presets = {key: PRESETS[key] for key in ("idle", "ringing", "steady")}

    def discover(self):
        if self.demo:
            return {
                "ready": Availability("模拟设备已连接", "演示模式 · 所有操作仅在隔离模拟后端运行", True, True, True),
                "missing": Availability("设备未连接", "演示模式 · 未找到 ThinkSmart 灯控接口"),
                "denied": Availability("缺少灯控权限", "演示模式 · 当前账户无法写入灯控接口"),
                "unsupported": Availability("硬件不支持", "演示模式 · 灯控接口版本未适配"),
            }[self.demo]
        if sys.platform == "win32":
            return self.discover_windows()
        if sys.platform != "linux":
            return Availability("系统不支持", "实体灯控面向 Ubuntu x86_64。")
        return self.discover_linux()

    def discover_windows(self):
        if not self.windows_cli.is_file():
            return Availability("Windows 组件缺失", "请完整解压便携包。")
        probe = subprocess.run(
            [str(self.windows_cli), "--app-probe"], capture_output=True, timeout=8,
            text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if probe.returncode == 0:
            return Availability("设备可操作", "可用 HID 预设。独立开关及联动待适配。", fixed=True)
        status = {2: "硬件不支持", 4: "设备未连接", 5: "缺少灯控权限", 7: "灯控接口被占用"}
        return Availability(status.get(probe.returncode, "灯控接口不可访问"),
                            "Windows HID 检测结果 " + str(probe.returncode))

    def discover_linux(self):
        spec = importlib.util.spec_from_file_location("thinksmart_cli", self.cli)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        try:
            hid = cli.find_audio_hid()
        except cli.LedError as error:
            status = "设备未连接" if str(error).endswith("找到 0 个") else "硬件不支持"
            return Availability(status, str(error))
        if not os.access(hid, os.W_OK):
            return Availability("缺少灯控权限", f"当前账户无法写入 {hid}。请核对现有 Ubuntu 灯控授权。")
        try:
            usb = cli.find_audio_usb()
        except cli.LedError as error:
            return Availability("直接灯控不可用", f"仅可用固定预设。{error}", fixed=True)
        if not os.access(usb, os.R_OK | os.W_OK):
            return Availability("直接灯控缺少权限", f"仅可用固定预设。当前账户无法读写 {usb}。", fixed=True)
        audio = shutil.which("parec") is not None
        detail = "HID 与直接 USB 接口可访问"
        detail += " · 音频源在启动时连接" if audio else " · 音频联动缺少 parec"
        return Availability("设备可操作", detail, True, True, audio)

    def command(self, *args):
        if self.demo == "ready":
            python = Path(sys.executable)
            if sys.platform == "win32":
                python = python.with_name("python.exe")
            return [str(python), "-I", "-B", "-X", "utf8", "-u", str(APP_DIR / "simulate.py"), *args]
        if sys.platform == "win32" and not self.demo and len(args) == 2 and args[0] == "state":
            if args[1] in self.presets:
                return [str(self.windows_cli), "--app-state", args[1]]
        if sys.platform != "linux" or self.demo:
            raise RuntimeError("当前后端不支持灯控写入")
        return [sys.executable, "-I", "-B", "-u", str(self.cli), *args]
