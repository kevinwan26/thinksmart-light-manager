#!/usr/bin/env python3
"""Lenovo ThinkSmart Hub 11H0 灯效与音频电平工具"""

import argparse
import ctypes
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import struct
import subprocess
import sys
import tempfile
import time
import wave
from contextlib import ExitStack, contextmanager
from statistics import median

VID = 0x17EF
PID = 0x60DE
LEVEL_MAX = 20
BOTH_OFF_SETTLE_SECONDS = 40
RING_DIM_SETTLE_SECONDS = 40
SWEEP_UPDATE_SECONDS = 0.04
RING_OFF_REPORT = 0x0020
REPORT_DESCRIPTOR_SHA256 = "d4bec8a8c4a59317e3b0f9e3a2e12b184bb3ef5daf982c4d84532bf12a668569"
HID_STATES = {
    "idle": 0x0000,
    "call": 0x0001,
    "ringing": 0x0002,
    "steady": 0x0080,
    "slow-blink": 0x0100,
    "indicator-sleep": 0x0200,
}
SAMPLE_RATE = 16000
WINDOW_MS = 80
SAMPLES = struct.Struct("<" + "h" * (SAMPLE_RATE * WINDOW_MS // 1000))
RUNTIME_DIR = f"/run/user/{os.getuid()}"
CHECK_TONES = ((2, 6, 0.02), (8, 12, 0.07), (14, 18, 0.16))
EXTERNAL_MIC_CUE = "THINKSMART_PLAY_MIC_TONES"
# Frequency and overlap timing must match capture-check.py.
CHECK_MIC_FREQUENCY = 523.25
CHECK_TONE_OVERLAP = (20, 25)


class LedError(Exception):
    pass


def find_board():
    boards = []
    for device in Path("/sys/bus/usb/devices").glob("*/idVendor"):
        try:
            if int(device.read_text(), 16) != VID:
                continue
            usb = device.parent
            if int((usb / "idProduct").read_text(), 16) != PID:
                continue
            bus = int((usb / "busnum").read_text())
            address = int((usb / "devnum").read_text())
            revision = (usb / "bcdDevice").read_text().strip()
        except FileNotFoundError:
            continue
        boards.append((bus, address, revision))
    if len(boards) != 1:
        raise LedError(f"需要找到一块 Lenovo ThinkSmart LED 17ef:60de，实际找到 {len(boards)} 块")
    bus, address, revision = boards[0]
    return Path(f"/dev/bus/usb/{bus:03}/{address:03}"), revision


def find_audio_hid():
    devices = []
    for entry in Path("/sys/class/hidraw").glob("hidraw*"):
        hid = entry / "device"
        try:
            properties = set((hid / "uevent").read_text().splitlines())
            if "HID_ID=0003:000017EF:0000A025" not in properties:
                continue
            if (hid.resolve().parent / "bInterfaceNumber").read_text().strip() != "05":
                continue
            descriptor = (hid / "report_descriptor").read_bytes()
        except FileNotFoundError:
            continue
        if hashlib.sha256(descriptor).hexdigest() != REPORT_DESCRIPTOR_SHA256:
            raise LedError("ThinkSmart Audio 的 HID 报告描述符与实测版本不一致")
        devices.append(Path("/dev", entry.name))
    if len(devices) != 1:
        raise LedError(f"需要找到 1 个 ThinkSmart Audio 17ef:a025 接口 05，找到 {len(devices)} 个")
    return devices[0]


def try_lock(handle):
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def wait_for_lock(handle, wait_seconds):
    deadline = time.monotonic() + wait_seconds
    while not try_lock(handle):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))
    return True


@contextmanager
def open_audio_hid(wait_seconds=0):
    path = find_audio_hid()
    if not os.access(path, os.W_OK):
        raise LedError(f"当前用户缺少 {path} 的写权限，请查看 Ubuntu 桌面的灯控说明")
    with path.open("wb", buffering=0) as device:
        if not wait_for_lock(device, wait_seconds):
            raise LedError("灯控接口正在使用，请等当前操作结束后再试")
        yield device


def open_music_stop_lock():
    directory = Path.home() / ".local" / "share" / "thinksmart-led"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return (directory / "music-stop.lock").open("ab")


def music_stop_requested(lock):
    if not try_lock(lock):
        return True
    fcntl.flock(lock, fcntl.LOCK_UN)
    return False


def send_state(device, state):
    send_hid_report(device, HID_STATES[state])


def send_hid_report(device, flags):
    report = struct.pack("<BH", 0x02, flags)
    if device.write(report) != len(report):
        raise LedError("HID 灯态报告写入长度不完整")


class UsbControlTransfer(ctypes.Structure):
    _fields_ = [
        ("request_type", ctypes.c_uint8),
        ("request", ctypes.c_uint8),
        ("value", ctypes.c_uint16),
        ("index", ctypes.c_uint16),
        ("length", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


USBDEVFS_CONTROL = (3 << 30) | (ctypes.sizeof(UsbControlTransfer) << 16) | (ord("U") << 8)


def find_audio_usb():
    hid = find_audio_hid()
    usb = (Path("/sys/class/hidraw") / hid.name / "device").resolve().parents[1]
    revision = (usb / "bcdDevice").read_text().strip()
    if revision != "0011":
        raise LedError(f"音频控制器 USB 版本 {revision} 未适配直接灯控")
    _, board_revision = find_board()
    if board_revision != "0101":
        raise LedError(f"灯板 USB 版本 {board_revision} 未适配直接灯控")
    bus = int((usb / "busnum").read_text())
    address = int((usb / "devnum").read_text())
    return Path(f"/dev/bus/usb/{bus:03}/{address:03}")


def open_audio_usb():
    path = find_audio_usb()
    try:
        return path.open("r+b", buffering=0)
    except PermissionError as error:
        raise LedError(f"当前用户缺少 {path} 写权限。请运行桌面的 ThinkSmart 测试入口完成授权") from error


def send_ring_level(usb, level):
    send_led_command(usb, 0x1E, level)


def send_both_off(usb):
    send_led_command(usb, 0x4E, 2)


def send_top_off(usb, ring_segments):
    send_both_off(usb)
    # The firmware flashes both lights before it can accept a new ring frame.
    time.sleep(BOTH_OFF_SETTLE_SECONDS)
    send_ring_level(usb, ring_segments)


def send_ring_dim(usb):
    send_led_command(usb, 0x4F, 2)
    try:
        time.sleep(0.5)
    finally:
        # The stop request lets the firmware finish the current fade cycle.
        send_led_command(usb, 0x4F, 1)
    time.sleep(RING_DIM_SETTLE_SECONDS)


def send_led_command(usb, command, parameter):
    # The audio controller forwards two data bytes to the LED board over I²C.
    payload = (ctypes.c_uint8 * 2)(command, parameter)
    transfer = UsbControlTransfer(0x40, 0x3E, 0x007E, 0, len(payload), 1000, ctypes.addressof(payload))
    try:
        written = fcntl.ioctl(usb, USBDEVFS_CONTROL, transfer)
    except OSError as error:
        raise LedError(f"灯控 USB 请求 {command:02x} {parameter:02x} 失败。{error}") from error
    if written != len(payload):
        raise LedError(f"灯控 USB 请求 {command:02x} {parameter:02x} 只写入 {written} 字节")


def board_firmware_version():
    device, _ = find_board()
    data = (ctypes.c_uint8 * 4)()
    transfer = UsbControlTransfer(0xC0, 0xD0, 0, 0, len(data), 1000, ctypes.addressof(data))
    with device.open("r+b", buffering=0) as handle:
        received = fcntl.ioctl(handle, USBDEVFS_CONTROL, transfer)
    if received != len(data):
        raise LedError(f"灯板固件版本请求返回 {received} 字节，预期 {len(data)} 字节")
    return bytes(data).hex(" ")


def probe():
    device, revision = find_board()
    print(f"Lenovo ThinkSmart LED 17ef:60de，USB 版本 {revision}，{device}")
    report_board_version(print)
    path = find_audio_hid()
    print(f"Lenovo ThinkSmart Audio 17ef:a025，接口 05，{path}")
    print(f"当前用户写权限 {'可用' if os.access(path, os.W_OK) else '缺失'}")
    try:
        usb = find_audio_usb()
        access = "可用" if os.access(usb, os.W_OK) else "缺失"
        print(f"直接灯控 USB {usb}，当前用户写权限 {access}")
    except LedError as error:
        print(error)


def audio_level(frame, floor, ceiling):
    samples = SAMPLES.unpack(frame)
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    if rms == 0:
        return 0
    dbfs = 20 * math.log10(rms / 32768)
    volume = (dbfs - floor) / (ceiling - floor)
    return round(LEVEL_MAX * min(1.0, max(0.0, volume)))


def recorded_tone_amplitude(pcm, frequency):
    # A half-second Hann window rejects the separate 440 Hz speaker test tone.
    window_size = SAMPLE_RATE // 2
    window = struct.Struct(f"<{window_size}h")
    weights = [0.5 - 0.5 * math.cos(math.tau * i / window_size) for i in range(window_size)]
    cosine = [weight * math.cos(math.tau * frequency * i / SAMPLE_RATE) for i, weight in enumerate(weights)]
    sine = [weight * math.sin(math.tau * frequency * i / SAMPLE_RATE) for i, weight in enumerate(weights)]
    amplitudes = []
    for offset in range(0, len(pcm) - window.size + 1, window.size):
        samples = window.unpack_from(pcm, offset)
        real = sum(sample * weight for sample, weight in zip(samples, cosine))
        imaginary = sum(sample * weight for sample, weight in zip(samples, sine))
        amplitudes.append(4 * math.hypot(real, imaginary) / (32768 * window_size))
    return median(amplitudes) if amplitudes else 0.0


@contextmanager
def capture_audio(source, name, env):
    command = [
        "parec", f"--device={source}", "--raw", "--format=s16le",
        f"--rate={SAMPLE_RATE}", "--channels=1", f"--latency-msec={WINDOW_MS}",
        f"--client-name=ThinkSmart LED ({name})",
    ]
    with subprocess.Popen(command, stdout=subprocess.PIPE, env=env) as capture:
        try:
            yield capture.stdout
        finally:
            capture.terminate()
            try:
                capture.wait(timeout=1)
            except subprocess.TimeoutExpired:
                capture.kill()
                capture.wait()


def follow_audio(args, device=None, on_window=None, report=print, usb=None, stop_lock=None):
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", RUNTIME_DIR)
    sources = {}
    if args.input in ("playback", "both"):
        sources["外放"] = (args.source, args.floor, args.ceiling)
    if args.input in ("mic", "both"):
        sources["麦克风"] = (args.mic_source, args.mic_floor, args.mic_ceiling)

    previous = None
    sent_state = False
    effect_active = False
    last_activity = -math.inf
    started = time.monotonic()
    deadline = started + args.seconds if args.seconds else math.inf
    sweep = usb is not None and getattr(args, "display", "meter") == "sweep"
    sweep_phase = 0.0
    sweep_speed = 0.0
    speed_range = args.max_speed - args.min_speed if sweep else 0.0
    level_range = LEVEL_MAX - args.threshold if sweep else 0
    last_step = started
    update_interval = SWEEP_UPDATE_SECONDS if sweep else WINDOW_MS / 1000
    with ExitStack() as stack:
        selector = stack.enter_context(selectors.DefaultSelector())
        frames = {name: bytearray() for name in sources}
        levels = {}
        for name, (source, _, _) in sources.items():
            capture = stack.enter_context(capture_audio(source, name, env))
            selector.register(capture, selectors.EVENT_READ, name)
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                if stop_lock is not None and music_stop_requested(stop_lock):
                    report("已收到关灯请求，正在退出音频灯效", flush=True)
                    sent_state = False
                    return
                wait = update_interval
                if sweep and len(levels) == len(sources):
                    wait = max(0.0, last_step + update_interval - time.monotonic())
                for key, _ in selector.select(timeout=min(remaining, wait)):
                    name = key.data
                    frame = frames[name]
                    data = os.read(key.fd, SAMPLES.size - len(frame))
                    if not data:
                        raise LedError(f"{name}音频源已停止，使用 pactl list short sources 检查")
                    frame.extend(data)
                    if len(frame) == SAMPLES.size:
                        _, floor, ceiling = sources[name]
                        level = audio_level(frame, floor, ceiling)
                        levels[name] = level, time.monotonic()
                        frame.clear()

                now = time.monotonic()
                if on_window is not None:
                    on_window(now - started, levels)
                if len(levels) != len(sources):
                    continue
                current = tuple(
                    level if now - updated < 1 else 0
                    for level, updated in (levels[name] for name in sources)
                )
                level = max(current)
                if usb is not None:
                    segments = round(level * args.max_segments / LEVEL_MAX)
                    if sweep:
                        if now < last_step + update_interval:
                            continue
                        elapsed = now - last_step
                        last_step = now
                        if level < args.threshold:
                            sweep_phase = 0.0
                            speed = 0.0
                            segments = 0
                        else:
                            fraction = (level - args.threshold) / level_range if level_range else 1.0
                            speed = args.min_speed + speed_range * fraction
                            # Preserve each visible step even if audio or USB handling runs late.
                            sweep_phase = (sweep_phase + min(1.0, elapsed * sweep_speed)) % args.max_segments
                            segments = 1 + int(sweep_phase)
                        if speed != sweep_speed and speed:
                            period = args.max_segments / speed
                            report(f"扫亮速度 {speed:.1f} 格/秒，预计每轮 {period:.2f} 秒", flush=True)
                        sweep_speed = speed
                    if segments != previous:
                        sent_state = True
                        send_ring_level(usb, segments)
                        detail = "，".join(f"{name} {value}" for name, value in zip(sources, current))
                        report(f"音频电平 {level}/{LEVEL_MAX}（{detail}），已发送灯环格数 {segments}", flush=True)
                    previous = segments
                    continue
                if device is None:
                    if current != previous:
                        detail = "，".join(f"{name} {value}" for name, value in zip(sources, current))
                        report(f"音频电平 {level}/{LEVEL_MAX}（{detail}）", flush=True)
                else:
                    if level >= args.threshold:
                        last_activity = now
                    active = now - last_activity < args.hold
                    if active != effect_active or previous is None:
                        state = args.effect if active else args.quiet_state
                        sent_state = True
                        send_state(device, state)
                        effect_active = active
                        detail = "，".join(f"{name} {value}" for name, value in zip(sources, current))
                        report(f"音频电平 {level}/{LEVEL_MAX}（{detail}），已发送灯态 {state}", flush=True)
                previous = current
            if previous is None:
                raise LedError("到达测试时限，未收到所有音频输入的采样")
        finally:
            # The waiting off command owns the next lamp update once it gets the HID lock.
            if sent_state and args.exit_state != "none" and not (
                stop_lock is not None and music_stop_requested(stop_lock)
            ):
                original_error = sys.exc_info()[0]
                try:
                    send_state(device, args.exit_state)
                    report(f"已发送退出灯态 {args.exit_state}", flush=True)
                except (LedError, OSError) as error:
                    if original_error is None:
                        raise
                    print(f"恢复退出灯态失败。{error}", file=sys.stderr, flush=True)


@contextmanager
def play_test_tones(seconds, tones, sink, *, wait_for_end=True):
    # Play at the configured speaker volume, with soft ramps to avoid clicks.
    with tempfile.TemporaryFile() as audio:
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            position = 0
            for start, end, amplitude in tones:
                wav.writeframesraw(bytes(2 * SAMPLE_RATE * (start - position)))
                count = SAMPLE_RATE * (end - start)
                ramp = SAMPLE_RATE // 20
                pcm = (
                    round(32767 * amplitude * min(1, n / ramp, (count - 1 - n) / ramp)
                          * math.sin(math.tau * 440 * n / SAMPLE_RATE))
                    for n in range(count)
                )
                wav.writeframesraw(struct.pack(f"<{count}h", *pcm))
                position = end
            wav.writeframesraw(bytes(2 * SAMPLE_RATE * (seconds - position)))
        audio.seek(0)
        with subprocess.Popen(
            ["paplay", f"--device={sink}", "--latency-msec=80", "--stream-name=ThinkSmart LED test"],
            stdin=audio,
        ) as playback:
            try:
                yield playback.pid
                if wait_for_end and playback.wait(timeout=3):
                    raise LedError("测试音播放失败")
            finally:
                if playback.poll() is None:
                    playback.kill()
                    playback.wait()


def audio_command(*command):
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", RUNTIME_DIR)
    env["LC_ALL"] = "C.UTF-8"
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=3)
    if result.returncode:
        raise LedError(f"{command[0]} 执行失败。{result.stderr.strip()}")
    return result.stdout


def require_idle_playback():
    streams = json.loads(audio_command("pactl", "-f", "json", "list", "sink-inputs"))
    if any(not stream.get("corked", False) for stream in streams):
        raise LedError("PipeWire 已有播放流，跳过涉及外放或调整外放音量的项目")


def find_builtin_audio(kind):
    endpoints = json.loads(audio_command("pactl", "-f", "json", "list", kind))
    matches = []
    for endpoint in endpoints:
        properties = endpoint["properties"]
        if properties.get("device.class") == "monitor":
            continue
        if (properties.get("device.vendor.id"), properties.get("device.product.id")) == ("0x17ef", "0xa025"):
            matches.append(endpoint)
    if len(matches) != 1:
        label = "外放" if kind == "sinks" else "麦克风"
        raise LedError(f"需要找到一路 ThinkSmart 内置{label}，实际找到 {len(matches)} 路")
    return matches[0]


def require_test_playback(pid, sink_index):
    streams = json.loads(audio_command("pactl", "-f", "json", "list", "sink-inputs"))
    playing = [stream for stream in streams if not stream.get("corked", False)]
    if len(playing) != 1:
        raise LedError("需要只有一路测试音正在外放，停止本项音量测试")
    stream = playing[0]
    if (stream["properties"].get("application.process.id"), stream["sink"]) != (str(pid), sink_index):
        raise LedError("当前播放流与 ThinkSmart 测试音或内置扬声器不匹配")


def playback_mixer(hid, numid):
    interface = (Path("/sys/class/hidraw") / Path(hid.name).name / "device").resolve().parent
    cards = list(interface.parent.glob("*/sound/card[0-9]*"))
    if len(cards) != 1:
        raise LedError("无法确定 ThinkSmart 内置音频的 ALSA 声卡")
    return "amixer", "-c", cards[0].name.removeprefix("card"), f"numid={numid}"


def observe_volume_steps(report, label, read, write, step, seconds, check_playback=require_idle_playback):
    original = read()
    report(f"{label} 各声道原值 {original}，准备降低两次")
    time.sleep(seconds)
    check_playback()
    if read() != original:
        raise LedError(f"{label} 的音量已变化，跳过此项")
    try:
        for reduction in (step, 2 * step):
            check_playback()
            target = tuple(max(0, level - reduction) for level in original)
            write(target)
            actual = read()
            report(f"{label} 写入 {target}，读回 {actual}，观察两盏灯")
            if actual != target:
                raise LedError(f"{label} 写入值与读回值不一致")
            time.sleep(seconds)
    finally:
        write(original)
        restored = read()
        report(f"{label} 恢复原值 {original}，读回 {restored}")
        if restored != original:
            raise LedError(f"{label} 恢复后读回值不一致")
    time.sleep(seconds)


def check_mixer_volume(hid, report, numid, limits, seconds):
    require_idle_playback()
    card = playback_mixer(hid, numid)

    def read():
        output = audio_command(*card[:-1], "cget", card[-1])
        if "name='PCM Playback Volume'" not in output:
            raise LedError(f"ALSA {card[-1]} 控件名称不匹配")
        expected = f"values=2,min={limits[0]},max={limits[1]},"
        match = re.search(r"^  : values=(\d+),(\d+)$", output, re.MULTILINE)
        if expected not in output or match is None:
            raise LedError(f"ALSA {card[-1]} 取值范围或声道数不匹配")
        return tuple(map(int, match.groups()))

    def write(values):
        audio_command(*card[:-1], "-q", "cset", card[-1], ",".join(map(str, values)))

    observe_volume_steps(report, card[-1], read, write, limits[1] // 5, seconds)


def check_desktop_volume(report, seconds):
    require_idle_playback()
    sink = find_builtin_audio("sinks")
    name = sink["name"]

    def read():
        current = find_builtin_audio("sinks")
        if (current["name"], current["index"]) != (name, sink["index"]):
            raise LedError("测试期间 ThinkSmart 内置外放设备已变化")
        return tuple(current["volume"][channel]["value"] for channel in current["channel_map"].split(","))

    def write(values):
        audio_command("pactl", "set-sink-volume", name, *map(str, values))

    if sink["mute"] or max(read()) == 0:
        raise LedError("内置外放当前静音或音量为零，无法比较播放时的灯态")
    duration = 4 * seconds + 3
    with play_test_tones(duration, ((0, duration, 0.08),), name) as pid:
        time.sleep(1)

        def check_playback():
            require_test_playback(pid, sink["index"])

        check_playback()
        report("内置扬声器正在播放测试音，观察灯环格数和顶部小灯")
        observe_volume_steps(report, "Ubuntu 内置外放音量", read, write, 6554, seconds, check_playback)


def run_usb_admin(*command, input_value=None):
    result = subprocess.run(
        ("sudo", "-n", *command), input=input_value, capture_output=True, text=True, timeout=5,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode:
        raise LedError(f"USB 管理命令失败。{result.stderr.strip()}")
    return result.stdout


def lamp_board_sysfs():
    if not Path("/sys/class/dmi/id/product_name").read_text().strip().startswith("11H0"):
        raise LedError("灯板供电测试仅适用于 ThinkSmart Hub 11H0")
    path, _ = find_board()
    device_number = path.stat().st_rdev
    sysfs = (Path("/sys/dev/char") / f"{os.major(device_number)}:{os.minor(device_number)}").resolve(strict=True)
    if (sysfs / "idProduct").read_text().strip() != "60de":
        raise LedError("灯板的 USB 设备编号已变化")
    return sysfs


def write_usb_attribute(path, value):
    run_usb_admin("/usr/bin/tee", str(path), input_value=value + "\n")
    if path.read_text().strip() != value:
        raise LedError(f"{path.name} 的读回值与写入值 {value} 不一致")


def check_board_suspend(report, seconds):
    power = lamp_board_sysfs() / "power"
    control = power / "control"
    status = power / "runtime_status"
    original = control.read_text().strip()
    try:
        write_usb_attribute(control, "auto")
        time.sleep(seconds / 2)
        report(f"灯板 USB 运行状态 {status.read_text().strip()}，继续观察两盏灯")
        time.sleep(seconds / 2)
        if status.read_text().strip() != "suspended":
            raise LedError("灯板 USB 未进入运行时休眠")
    finally:
        if control.read_text().strip() != original:
            write_usb_attribute(control, original)
        report(f"灯板休眠设置已恢复为 {original}")


def check_board_port_power(report, seconds):
    board = lamp_board_sysfs()
    hub = board.parent
    if ((hub / "idVendor").read_text().strip(), (hub / "idProduct").read_text().strip()) != ("05e3", "0608"):
        raise LedError("灯板的上游集线器与实机记录不符")
    port = (board / "port").resolve(strict=True)
    if port.parent.parent != hub or (port / "device").resolve(strict=True) != board:
        raise LedError("无法确认独立灯板端口")
    slot = f"{(hub / 'busnum').read_text().strip()}:{(hub / 'devnum').read_text().strip()}"
    descriptor = run_usb_admin("/usr/bin/lsusb", "-v", "-s", slot)
    if "Per-port power switching" not in descriptor:
        mode = next(
            (line.strip() for line in descriptor.splitlines() if "power switching" in line.lower()),
            "供电控制模式未知",
        )
        raise LedError(f"集线器供电描述为 {mode}，跳过单端口断电")
    report(f"集线器报告支持单端口供电，灯板位于 {port.name}")
    disable = port / "disable"
    if disable.read_text().strip() != "0":
        raise LedError("灯板端口原本处于关闭状态")

    audio_hid = find_audio_hid()
    audio_device = (Path("/sys/class/hidraw") / audio_hid.name / "device").resolve().parent.parent
    if audio_device.parent == hub:
        raise LedError("灯板与内置音频共用上游集线器，无法隔离断电测试")
    audio_address = (audio_device / "devnum").read_text()
    try:
        write_usb_attribute(disable, "1")
        deadline = time.monotonic() + 3
        while (board / "idProduct").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        if (board / "idProduct").exists():
            raise LedError("灯板仍在 USB 总线上")
        report("灯板端口已禁用，观察两盏灯。USB 端口状态需与录像对应")
        time.sleep(seconds)
    finally:
        write_usb_attribute(disable, "0")
        deadline = time.monotonic() + 5
        while not (board / "idProduct").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        if not (board / "idProduct").exists() or (board / "idProduct").read_text().strip() != "60de":
            raise LedError("灯板端口已启用，灯板尚未重新枚举")
        report("灯板端口已恢复，USB 已重新识别灯板")
        report_board_version(report)
    if (audio_device / "devnum").read_text() != audio_address:
        raise LedError("内置音频设备在测试期间重新枚举")
    report("内置音频 USB 地址保持一致")


def report_board_version(report):
    try:
        report(f"灯板固件版本报告 {board_firmware_version()}")
    except (LedError, OSError) as error:
        report(f"灯板固件版本读取失败。{error}")


def check_video_audio(hid, report, mode, seconds, tones, cues, *, mic_floor=-55, threshold=6, usb=None,
                      display="meter", verify_tones=False, external_mic_at=None):
    sink = find_builtin_audio("sinks") if tones or mode in ("playback", "both") else None
    mic = find_builtin_audio("sources") if mode in ("mic", "both") else None
    monitor = None
    if mode in ("playback", "both"):
        monitor = sink.get("monitor_source")
        if not monitor:
            raise LedError("ThinkSmart 内置外放缺少监听源")
        report(f"外放监听源 {monitor}")
    if mic:
        report(f"麦克风输入源 {mic['name']}")
    args = argparse.Namespace(
        input=mode, seconds=seconds, source=monitor, mic_source=mic["name"] if mic else None,
        floor=-55, ceiling=-18, mic_floor=mic_floor, mic_ceiling=-18, threshold=threshold, hold=1.2,
        effect="ringing", quiet_state="idle", exit_state="idle", max_segments=LEVEL_MAX,
        display=display, min_speed=4, max_speed=20,
    )
    pending = iter(cues)
    cue = next(pending, None)
    peaks = {}
    # Give the audio server and capture streams time to settle at each transition.
    tone_windows = {}
    if verify_tones:
        for name in ("外放", "麦克风"):
            offset = external_mic_at if name == "麦克风" and external_mic_at is not None else 0
            tone_windows[name] = [(offset + 0.6, offset + 1.8)] + [
                (offset + start + 1.5, offset + end - 0.25) for start, end, _ in CHECK_TONES
            ]
    tone_levels = {}
    last_sample = {}
    independent = None
    independent_bytes = 0
    independent_first = None
    independent_last = None
    external_cued = False
    monitor_during_external_tone = []
    overlap_levels = {}
    overlap_pcm = bytearray()
    dual_external = mode == "both" and external_mic_at is not None
    if dual_external:
        overlap_start = external_mic_at + CHECK_TONE_OVERLAP[0]
        overlap_end = external_mic_at + CHECK_TONE_OVERLAP[1]

    def on_window(elapsed, levels):
        nonlocal cue, independent_bytes, independent_first, independent_last, external_cued
        if external_mic_at is not None and not external_cued and elapsed >= external_mic_at:
            if "麦克风" not in levels:
                raise LedError("外部声源启动前未收到麦克风采样")
            report(f"{EXTERNAL_MIC_CUE} {mode}")
            external_cued = True
        while cue is not None and elapsed >= cue[0]:
            report(cue[1])
            cue = next(pending, None)
        for name, (level, sampled_at) in levels.items():
            peaks[name] = max(level, peaks.get(name, 0))
            if verify_tones and sampled_at != last_sample.get(name):
                last_sample[name] = sampled_at
                for index, (start, end) in enumerate(tone_windows[name]):
                    if start <= elapsed < end:
                        tone_levels.setdefault(name, {}).setdefault(index, []).append(level)
                        break
                if dual_external:
                    if name == "外放":
                        start, end = tone_windows["麦克风"][-1]
                        if start <= elapsed < end:
                            monitor_during_external_tone.append(level)
                    if overlap_start + 1.5 <= elapsed < overlap_end - 0.25:
                        overlap_levels.setdefault(name, []).append(level)
        if independent is not None:
            try:
                data = os.read(independent.fileno(), 65536)
            except BlockingIOError:
                return
            if not data:
                raise LedError("独立录音客户端提前结束")
            independent_bytes += len(data)
            if dual_external and overlap_start + 1.5 <= elapsed < overlap_end - 0.25:
                overlap_pcm.extend(data)
            if independent_first is None:
                independent_first = elapsed
            independent_last = elapsed

    with ExitStack() as stack:
        if tones:
            require_idle_playback()
            stack.enter_context(play_test_tones(seconds, tones, sink["name"]))
        if mode == "both":
            env = os.environ.copy()
            env.setdefault("XDG_RUNTIME_DIR", RUNTIME_DIR)
            independent = stack.enter_context(capture_audio(args.mic_source, "独立并发录音测试", env))
            os.set_blocking(independent.fileno(), False)
        follow_audio(args, hid, on_window=on_window, report=report, usb=usb)
    detail = "，".join(f"{name} {peak}/{LEVEL_MAX}" for name, peak in peaks.items())
    report(f"检测到的峰值 {detail}，触发门槛 {args.threshold}/{LEVEL_MAX}")
    if mode == "both":
        captured = independent_bytes / (2 * SAMPLE_RATE)
        span = independent_last - independent_first if independent_first is not None else 0
        report(f"独立录音客户端收到 {captured:.1f} 秒 PCM，持续 {span:.1f} 秒，采样已丢弃")
        if min(captured, span) < seconds * 0.75:
            raise LedError("独立客户端收到的音频低于预期时长")
    if verify_tones:
        failed_sources = []
        expected_sources = {"playback": ("外放",), "mic": ("麦克风",), "both": ("外放", "麦克风")}
        for name in expected_sources[mode]:
            windows = tone_levels.get(name, {})
            if len(windows) != len(tone_windows[name]):
                failed_sources.append(name)
                continue
            typical = [median(windows[index]) for index in range(len(tone_windows[name]))]
            report(f"{name}的静音、低、中、高电平中位数 {' / '.join(f'{value:g}' for value in typical)}")
            if typical[-1] < threshold or typical[-1] - max(typical[0], typical[1]) < 3:
                failed_sources.append(name)
        if dual_external:
            if not monitor_during_external_tone:
                failed_sources.append("麦克风单独受激时的外放监听")
            else:
                monitor_level = median(monitor_during_external_tone)
                report(f"Mac 发出高电平测试音时，ThinkSmart 外放监听中位数 {monitor_level:g}/{LEVEL_MAX}")
                if monitor_level >= threshold:
                    failed_sources.append("麦克风单独受激时的外放监听")
            overlap = {name: median(samples) for name, samples in overlap_levels.items()}
            overlap_detail = "，".join(f"{name} {level:g}/{LEVEL_MAX}" for name, level in overlap.items())
            report(f"两路同时有声的中位数 {overlap_detail or '暂无采样'}")
            for name in expected_sources[mode]:
                if overlap.get(name, 0) < threshold:
                    failed_sources.append(f"两路同时有声时的{name}")
            mic_tone = recorded_tone_amplitude(overlap_pcm, CHECK_MIC_FREQUENCY)
            nearby_noise = max(recorded_tone_amplitude(overlap_pcm, CHECK_MIC_FREQUENCY + offset)
                               for offset in (-12, 12))
            mic_tone_dbfs = 20 * math.log10(max(mic_tone, 1e-8))
            report(f"两路同时有声时，独立录音中的 Mac 测试音 {mic_tone_dbfs:.1f} dBFS")
            if mic_tone_dbfs < mic_floor or mic_tone < 3 * nearby_noise:
                failed_sources.append("两路同时有声时麦克风拾取独立的 Mac 测试音")
        if failed_sources:
            raise LedError(f"以下音源的测试音电平变化不足或采样缺失。{'、'.join(failed_sources)}")


def check_video(hid):
    started = time.monotonic()
    failures = []
    number = 0
    total = 22

    def report(message, *, flush=True):
        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        print(f"[{minutes:02d}:{seconds:02d}] {message}", flush=flush)

    def run_stage(label, duration, action, *args):
        nonlocal number
        number += 1
        report(f"{number:02d}/{total}  {label}（{duration} 秒）")
        try:
            action(*args)
        except (LedError, OSError, subprocess.TimeoutExpired) as error:
            failures.append(number)
            report(f"第 {number:02d} 项失败，继续下一项。{error}")

    def observe(flags, seconds, reset=False):
        if reset:
            send_state(hid, "idle")
            time.sleep(2)
        send_hid_report(hid, flags)
        report(f"已发送 HID 0x{flags:04X}，同时观察顶部小灯和底部灯环")
        time.sleep(seconds)

    report(f"ThinkSmart 双灯连续录像测试，{total} 项，约 8 分半钟")
    try:
        report_board_version(report)
        run_stage("空闲基线，调整拍摄角度", 15, observe, 0, 15)
        run_stage("来电跑马灯，观察上下灯的变化", 18, observe, 0x0002, 18)
        run_stage("跑马灯切换到休眠候选，留意最后 10 秒", 35, observe, 0x0200, 35)
        run_stage("恢复空闲", 8, observe, 0, 8)
        run_stage("休眠与通话组合，留意最后 10 秒", 35, observe, 0x0201, 35)
        try:
            send_state(hid, "idle")
        except (LedError, OSError) as error:
            report(f"灯板 USB 测试前的空闲报告发送失败。{error}")
        run_stage("灯板 USB 运行时休眠，观察上下灯", 22, check_board_suspend, report, 22)
        run_stage("灯板单端口断电与恢复，观察上下灯", 25, check_board_port_power, report, 20)

        # The LED Usage Page lists one output bit for each of these usages.
        for flags, usage, label in (
            (0x0001, 0x17, "通话"),
            (0x0004, 0x09, "静音指示"),
            (0x0008, 0x20, "保持通话"),
            (0x0010, 0x19, "留言指示"),
            (RING_OFF_REPORT, 0x1E, "扬声器指示"),
            (0x0040, 0x24, "指示灯"),
            (0x0080, 0x3D, "常亮候选"),
            (0x0100, 0x3F, "慢闪候选"),
        ):
            run_stage(
                f"{label}，HID 用途 0x{usage:02X}，先空闲 2 秒",
                17, observe, flags, 15, True,
            )

        run_stage(
            "外放联动，测试音自动播放", 34, check_video_audio, hid, report, "playback", 34,
            ((5, 11, 0.008), (14, 21, 0.20), (24, 29, 0.20)),
            ((5, "外放低电平测试音"), (14, "外放中电平测试音"),
             (24, "再次播放测试音"), (30, "外放静音观察")),
        )
        run_stage(
            "麦克风联动，先保持安静", 28, check_video_audio, hid, report, "mic", 28,
            (), ((6, "现在请对着 ThinkSmart 说话 12 秒"), (18, "请停止说话，观察灯光")),
        )
        run_stage(
            "外放和麦克风同时监听，先保持安静", 34,
            check_video_audio, hid, report, "both", 34,
            ((4, 9, 0.20), (20, 26, 0.20)),
            ((4, "自动外放，请保持安静"), (11, "现在请说话 5 秒，当前没有测试音"),
             (16, "请暂停说话"), (20, "测试音响起，请同时说话 6 秒"),
             (26, "请停止说话，观察恢复")),
        )
        run_stage("内置声卡外放音量控件 11，观察灯环格数", 32,
                  check_mixer_volume, hid, report, 11, (0, 220), 8)
        run_stage("内置声卡外放音量控件 13，观察灯环格数", 32,
                  check_mixer_volume, hid, report, 13, (0, 175), 8)
        run_stage("播放测试音时降低并恢复 Ubuntu 系统外放音量，观察两盏灯", 35,
                  check_desktop_volume, report, 8)
        run_stage("最终恢复空闲，观察两盏灯", 10, observe, 0, 10)
    finally:
        try:
            send_state(hid, "idle")
            report("已发送空闲恢复报告")
        except (LedError, OSError) as error:
            report(f"最终空闲恢复报告发送失败。{error}")
            failures.append("最终恢复")
    if failures:
        report(f"测试结束。跳过或失败的项目 {', '.join(map(str, failures))}，详细原因见日志")
        return 1
    report(f"测试结束。{number}/{total} 项已运行，请以录像为准确认灯光")
    return 0


def turn_ring_off(hid):
    send_state(hid, "idle")
    time.sleep(2)
    send_hid_report(hid, RING_OFF_REPORT)


def check_followup(hid):
    started = time.monotonic()
    failures = []

    def report(message, *, flush=True):
        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        print(f"[{minutes:02d}:{seconds:02d}] {message}", flush=flush)

    def observe(state, seconds):
        send_state(hid, state)
        report(f"已发送灯态 {state}，请同时拍摄顶部小灯和底部灯环")
        time.sleep(seconds)

    def ring_off_hold():
        turn_ring_off(hid)
        report("只发送一次底部灯环熄灯指令，观察 120 秒")
        for _ in range(4):
            time.sleep(30)
            report("经过 30 秒，灯控程序未再次写入灯光")

    def ring_off_playback():
        require_idle_playback()
        sink = find_builtin_audio("sinks")
        turn_ring_off(hid)
        report("已发送底部熄灯指令。约 8 秒后响起测试音，观察播放前、中、后两盏灯")
        with play_test_tones(62, ((8, 22, 0.025), (30, 49, 0.16)), sink["name"]):
            for seconds, cue in (
                (8, "开始第一段测试音"), (14, "第一段测试音结束"),
                (8, "开始第二段测试音"), (19, "第二段测试音结束"),
                (13, "已观察播放结束后的灯态"),
            ):
                time.sleep(seconds)
                report(f"按播放时间表，{cue}")

    def change_top_candidate(state):
        turn_ring_off(hid)
        report("已发送底部熄灯指令，先观察 5 秒")
        time.sleep(5)
        observe(state, 23)

    def check_audio(mode, seconds, tones, cues):
        check_video_audio(hid, report, mode, seconds, tones, cues, mic_floor=-63)

    stages = (
        ("空闲基线，调整拍摄角度", observe, ("idle", 12)),
        ("底部灯环持续熄灭，观察顶部小灯", ring_off_hold, ()),
        ("底部灯环关闭后播放测试音，查看是否重新亮起", ring_off_playback, ()),
        ("底部灯环关闭后切换通话预设，观察两盏灯", change_top_candidate, ("call",)),
        ("底部灯环关闭后切换休眠预设，观察两盏灯", change_top_candidate, ("indicator-sleep",)),
        ("外放联动，测试音自动播放", check_audio,
         ("playback", 34, ((5, 12, 0.012), (15, 22, 0.07), (25, 30, 0.20)),
          ((5, "低电平测试音"), (15, "中电平测试音"), (25, "高电平测试音"), (30, "停止播放")))),
        ("麦克风联动，先安静，按屏幕提示讲话", check_audio,
         ("mic", 34, (), ((8, "现在请讲话 16 秒"), (24, "请停止讲话")))),
        ("双路联动，同时验证第二个录音客户端", check_audio,
         ("both", 42, ((6, 13, 0.13), (26, 35, 0.13)),
          ((6, "自动外放，请保持安静"), (16, "请讲话 6 秒，当前没有外放"),
           (22, "请暂停讲话"), (26, "测试音响起，请同时讲话"), (35, "请停止讲话")))),
        ("恢复空闲，观察两盏灯", observe, ("idle", 10)),
    )
    report(f"ThinkSmart 双灯集中复测，{len(stages)} 项，约 6 分 20 秒。请开始录像")
    try:
        for number, (label, action, args) in enumerate(stages, 1):
            report(f"{number:02d}/{len(stages)}  {label}")
            try:
                action(*args)
            except (LedError, OSError, subprocess.TimeoutExpired) as error:
                failures.append(str(number))
                report(f"第 {number:02d} 项未完成。{error}")
    finally:
        send_state(hid, "idle")
        report("已发送空闲恢复报告")
    if failures:
        report(f"复测结束，未完成的项目 {', '.join(failures)}，详细原因见日志")
        return 1
    report("复测结束，可以停止录像")
    return 0


def check_direct(hid, usb):
    started = time.monotonic()
    failures = []
    errors = (LedError, OSError, subprocess.TimeoutExpired)

    def report(message, *, flush=True):
        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        print(f"[{minutes:02d}:{seconds:02d}] {message}", flush=flush)

    def observe_idle(seconds):
        send_state(hid, "idle")
        time.sleep(seconds)

    def observe_level(level, seconds):
        send_ring_level(usb, level)
        report(f"USB 已接收灯环 {level} 格指令")
        time.sleep(seconds)

    def observe_levels():
        for level in (0, 5, 10, 20):
            try:
                observe_level(level, 8)
            except errors as error:
                failures.append(f"02/{level} 格")
                report(f"第 02 项 {level} 格未完成。{error}")

    def observe_off():
        send_both_off(usb)
        time.sleep(40)

    def observe_ring_only():
        observe_level(10, 16)
        report("灯环回到 0 格，观察两盏灯")
        observe_level(0, 8)

    def observe_music():
        check_video_audio(
            hid, report, "both", 58,
            ((6, 12, 0.012), (14, 20, 0.07), (22, 29, 0.20), (45, 53, 0.10)),
            ((6, "低电平外放"), (14, "中电平外放"), (22, "高电平外放"),
             (31, "请安静 3 秒"), (34, "请讲话，当前没有外放"), (42, "请暂停讲话"),
             (45, "请随测试音一起讲话"), (53, "请停止讲话")),
            mic_floor=-63, usb=usb,
        )

    stages = (
        ("空闲基线，先观察两盏灯", observe_idle, (8,)),
        ("依次发送灯环 0、5、10、20 格，每档 8 秒，观察顶部是否跟着变化", observe_levels, ()),
        ("测试双灯熄灭，预计先闪三次，随后观察 40 秒", observe_off, ()),
        ("只点亮灯环 10 格，观察顶部是否继续熄灭", observe_ring_only, ()),
        ("双路音频电平控制灯环，按提示讲话", observe_music, ()),
    )
    try:
        for number, (label, action, args) in enumerate(stages, 1):
            report(f"{number:02d}/06 {label}")
            try:
                action(*args)
            except errors as error:
                failures.append(f"{number:02d}")
                report(f"第 {number:02d} 项未完成。{error}")
    finally:
        report("06/06 发送空闲恢复报告，观察两盏灯")
        try:
            observe_idle(10)
        except errors as error:
            failures.append("06")
            report(f"第 06 项未完成。{error}")
    if failures:
        report(f"复测结束，未完成的项目 {', '.join(failures)}，详细原因见日志")
        return 1
    report("复测结束，可以停止录像")
    return 0


def check_off_command(report, target, *options):
    command = [sys.executable, "-I", str(Path(__file__).resolve()), "off", "--target", target, *options]
    timeout = 9 + (BOTH_OFF_SETTLE_SECONDS if target == "top" else 0)
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise LedError(f"关灯命令失败。{result.stderr.strip()}")
    for line in result.stdout.splitlines():
        report(line)


def check_music_off(report, target):
    require_idle_playback()
    sink = find_builtin_audio("sinks")
    monitor = sink.get("monitor_source")
    if not monitor:
        raise LedError("ThinkSmart 内置外放缺少监听源")
    command = [sys.executable, "-I", str(Path(__file__).resolve())]
    lamps = "双灯" if target == "both" else "底部灯环"
    observation_seconds = BOTH_OFF_SETTLE_SECONDS if target == "both" else 6
    tone_seconds = observation_seconds + 20
    with (
        tempfile.TemporaryFile() as output,
        play_test_tones(tone_seconds, ((0, tone_seconds, 0.12),), sink["name"],
                        wait_for_end=False) as playback_pid,
        subprocess.Popen(
            command + ["music", "--input", "playback", "--source", monitor, "--display", "meter", "--seconds", "12"],
            stdout=output, stderr=subprocess.STDOUT,
        ) as music,
    ):
        def music_log():
            return os.pread(output.fileno(), 32768, 0).decode("utf-8", errors="replace").strip()

        try:
            deadline = time.monotonic() + 5
            while not re.search(r"已发送灯环格数 [1-9]", music_log()):
                if music.poll() is not None or time.monotonic() >= deadline:
                    raise LedError(f"未观察到音频灯效点亮灯环。{music_log()}")
                time.sleep(0.05)
            report("音频灯效已发出亮灯指令，观察当前灯环")
            time.sleep(2)
            report("外放继续播放，运行独立关灯命令")
            check_off_command(report, target)
            music_status = music.wait(timeout=3)
            output_text = music_log()
            if music_status or "已收到关灯请求" not in output_text or "已发送退出灯态" in output_text:
                raise LedError(f"音频灯效进程未正常交接灯控。{output_text}")
            require_test_playback(playback_pid, sink["index"])
            report(f"音频灯效已退出，外放仍在播放，观察{lamps}是否熄灭")
            time.sleep(observation_seconds)
            require_test_playback(playback_pid, sink["index"])
            report(f"{lamps}熄灭观察时间结束，测试音仍在外放")
        finally:
            if music.poll() is None:
                music.terminate()
                try:
                    music.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    music.kill()
                    music.wait()


def check_auto(external_mic=False, check_ring_brightness=False):
    started = time.monotonic()
    failures = []

    def report(message, *, flush=True):
        elapsed = time.monotonic() - started
        print(f"[{elapsed:06.2f}s] {message}", flush=flush)

    def show_off(target, *options):
        with open_audio_hid() as device, open_audio_usb() as control:
            send_state(device, "idle")
            time.sleep(1)
            send_state(device, "call")
            time.sleep(2)
            send_ring_level(control, LEVEL_MAX)
        report(f"THINKSMART_OFF_FRAME {target} before 已发送顶部通话灯态和底部 20 格指令，观察双灯基线")
        time.sleep(5)
        command = " ".join(("off", "--target", target, *options))
        report(f"运行日常关灯命令 {command}")
        check_off_command(report, target, *options)
        if target == "both":
            time.sleep(BOTH_OFF_SETTLE_SECONDS - 8)
        report(f"THINKSMART_OFF_FRAME {target} after 观察关灯后的两盏灯")
        time.sleep(8)

    def show_ring_brightness():
        with open_audio_hid() as device, open_audio_usb() as control:
            send_state(device, "call")
            time.sleep(5)
            send_ring_level(control, LEVEL_MAX)
            report("THINKSMART_RING_BRIGHTNESS full 已发送底部全环亮灯，顶部处于通话灯态")
            time.sleep(5)
            report("启动固件渐变，发送停止请求，让固件输出完当前轮的低亮帧")
            send_ring_dim(control)
            report("THINKSMART_RING_BRIGHTNESS dim 渐变等待结束，观察灯环是否保持低亮、顶部是否熄灭")
            time.sleep(6)
            send_ring_level(control, LEVEL_MAX)
            report("THINKSMART_RING_BRIGHTNESS restored 已发送底部全环亮灯，观察顶部是否继续熄灭")
            time.sleep(6)
            send_ring_level(control, 0)
            report("THINKSMART_RING_BRIGHTNESS off 已发送底部灯环熄灭")
            time.sleep(5)

    def check_audio(mode, display):
        seconds = 21
        tones = CHECK_TONES
        cues = ((2, "内置扬声器低电平"), (8, "内置扬声器中电平"),
                (14, "内置扬声器高电平"), (18, "内置扬声器停止发声"))
        external_mic_at = None
        if external_mic and mode in ("mic", "both"):
            external_mic_at = 2 if mode == "mic" else 21
            seconds += external_mic_at
            external_cue = (external_mic_at, "麦克风采样已启动，由 Mac 扬声器发声")
            external_cues = (external_cue, *((external_mic_at + start, f"Mac 扬声器{label}电平")
                                             for (start, _, _), label in zip(CHECK_TONES, ("低", "中", "高"))))
            if mode == "mic":
                tones, cues = (), external_cues
            else:
                overlap_start, overlap_end = (external_mic_at + offset for offset in CHECK_TONE_OVERLAP)
                seconds = overlap_end + 3
                tones += ((overlap_start, overlap_end, 0.10),)
                cues += external_cues + ((overlap_start, "两台机器同时发声"), (overlap_end, "两台机器停止发声"))
        check_video_audio(hid, report, mode, seconds, tones, cues, usb=usb, mic_floor=-65,
                          display=display, verify_tones=True, external_mic_at=external_mic_at)

    def restore():
        with open_audio_hid() as device:
            send_state(device, "idle")
        report("测试结束，已发送空闲灯态")
        time.sleep(3)

    off_stages = (
        ("底部灯环熄灭，顶部保持点亮", ("ring",)),
        ("顶部熄灯后底部保留 10 格", ("top", "--ring-segments", "10")),
        ("双灯熄灭，含红闪及观察时间", ("both",)),
    )
    audio_stages = (
        ("只读外放，灯环格数随电平变化", ("playback", "meter")),
        ("只读麦克风，用扬声器发声供麦克风拾取", ("mic", "meter")),
        ("同时读取两路，测试灯环扫亮变速及并发录音", ("both", "sweep")),
    )
    stage_count = len(off_stages) + len(audio_stages)
    total = stage_count + 3 + int(check_ring_brightness)

    def run_stage(index, label, action, args=()):
        report(f"{index:02}/{total:02} {label}")
        try:
            action(*args)
        except (LedError, OSError, subprocess.TimeoutExpired) as error:
            failures.append(index)
            report(f"第 {index:02} 项失败。{error}")

    try:
        for index, (label, args) in enumerate(off_stages, start=1):
            run_stage(index, label, show_off, args)
        with open_audio_hid() as hid, open_audio_usb() as usb:
            for index, (label, args) in enumerate(audio_stages, start=len(off_stages) + 1):
                run_stage(index, label, check_audio, args)
        run_stage(stage_count + 1, "外放继续播放时停止音频灯效并关闭双灯", check_music_off, (report, "both"))
        run_stage(stage_count + 2, "顶部已熄灭，外放继续播放时仅关闭底部灯环", check_music_off, (report, "ring"))
        if check_ring_brightness:
            run_stage(total - 1, "对照灯环全亮、低亮、恢复全亮和熄灭，同时观察顶部", show_ring_brightness)
    finally:
        run_stage(total, "恢复空闲灯态", restore)
    report("日志仅确认指令与音频采样。两盏灯的状态以同步画面为准")
    return int(bool(failures))


def audio_threshold(value):
    level = int(value)
    if not 1 <= level <= LEVEL_MAX:
        raise argparse.ArgumentTypeError(f"触发电平需在 1–{LEVEL_MAX} 之间")
    return level


def ring_segments(value):
    level = int(value)
    if not 0 <= level <= LEVEL_MAX:
        raise argparse.ArgumentTypeError(f"灯环格数需在 0–{LEVEL_MAX} 之间")
    return level


def stop_music(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)
    subparsers.add_parser("probe", help="识别灯板和灯控接口")
    subparsers.add_parser("hid-path", help="输出匹配实测灯控接口的设备路径")
    subparsers.add_parser("audio-usb-path", help="输出直接灯控接口的设备路径")
    subparsers.add_parser("restore", help="清除会议灯态，恢复空闲状态")
    subparsers.add_parser("ring-off", help="关闭底部灯环")
    off = subparsers.add_parser("off", help="停止音频灯效并关闭指定的灯")
    off.add_argument("--target", choices=("ring", "top", "both"), default="ring")
    off.add_argument("--ring-segments", type=ring_segments, help="关顶部后重新点亮的底部格数")
    off.add_argument("--wait", action="store_true", help="关闭双灯后等待灯板过渡结束")
    ring_level = subparsers.add_parser("ring-level", help="设置点亮的灯环格数（0–20）")
    ring_level.add_argument("segments", type=ring_segments)
    subparsers.add_parser("ring-dim", help="运行约 40 秒的固件渐变，保留固定低亮灯环并熄灭顶部")
    subparsers.add_parser("check-led-output", help="旧测试已停用，请运行 thinksmart-test")
    subparsers.add_parser("check-video", help="一次录像测试双灯状态和音频联动")
    subparsers.add_parser("check-followup", help="复测持续关灯和三种音频联动")
    subparsers.add_parser("check-direct", help="集中验证直接灯控的格数、熄灯和麦克风联动")
    check = subparsers.add_parser("check-auto", help="自动播放测试音并按时间记录双灯验收步骤")
    check.add_argument("--external-mic", action="store_true", help="通知 Mac 以独立扬声器测试麦克风")
    check.add_argument("--check-ring-brightness", action="store_true", help="对照观察固件渐变后的灯环低亮帧")
    state = subparsers.add_parser("state", help="发送一个设备预设灯态")
    state.add_argument("name", choices=HID_STATES, help="设备预设灯态名称")
    music = subparsers.add_parser("music", help="按实时音频电平触发灯效或设置灯环格数")
    music.add_argument(
        "--input", choices=("playback", "mic", "both"), default="playback",
        help="选择外放、麦克风或同时监听两者。双输入使用较高的一路电平",
    )
    music.add_argument("--source", default="@DEFAULT_MONITOR@", help="播放监视源名称")
    music.add_argument("--mic-source", default="@DEFAULT_SOURCE@", help="麦克风输入源名称")
    music.add_argument("--display", choices=("preset", "meter", "sweep"), default="preset",
                       help="preset 触发预设动画，meter 显示格数，sweep 由音量决定扫亮速度")
    music.add_argument("--max-segments", type=audio_threshold, default=LEVEL_MAX,
                       help="格数和扫亮模式的最大点亮格数，默认 20")
    music.add_argument("--min-speed", type=float, default=4, help="扫亮模式的最低速度，默认 4 格/秒")
    music.add_argument("--max-speed", type=float, default=20, help="扫亮模式的最高速度，默认 20 格/秒")
    music.add_argument("--floor", type=float, default=-55, help="电平零点，单位 dBFS")
    music.add_argument("--ceiling", type=float, default=-18, help="满格音量，单位 dBFS")
    music.add_argument("--mic-floor", type=float, help="麦克风电平零点，单位 dBFS，默认沿用 --floor")
    music.add_argument("--mic-ceiling", type=float, help="麦克风满格音量，单位 dBFS，默认沿用 --ceiling")
    music.add_argument("--seconds", type=float, help="运行时长，默认持续运行")
    music.add_argument("--threshold", type=audio_threshold, default=5, help="触发电平，默认 5/20")
    music.add_argument("--hold", type=float, default=1.2, help="低于触发电平后维持灯效的秒数，默认 1.2")
    music.add_argument("--effect", choices=("ringing", "call", "slow-blink"), default="ringing")
    music.add_argument("--quiet-state", choices=HID_STATES, default="idle")
    music.add_argument("--exit-state", choices=(*HID_STATES, "none"), default="idle")
    music.add_argument("--levels-only", action="store_true", help="只显示电平，供测试")
    args = parser.parse_args()

    if args.mode == "off":
        if args.target == "top" and not args.ring_segments:
            off.error("--target top 需要用 --ring-segments 指定恢复的灯环格数（1–20）")
        if args.target != "top" and args.ring_segments is not None:
            off.error("--ring-segments 用于 --target top")
        if args.wait and args.target != "both":
            off.error("--wait 用于 --target both")

    try:
        if args.mode == "check-led-output":
            raise LedError("旧版寄存器写入测试已停用，请运行 ~/.local/bin/thinksmart-test")
        if args.mode in ("check-video", "check-followup", "check-direct", "check-auto"):
            signal.signal(signal.SIGTERM, stop_music)
        if args.mode == "music":
            if not -100 <= args.floor < args.ceiling <= 0:
                music.error("电平范围需满足 -100 ≤ floor < ceiling ≤ 0")
            if args.mic_floor is None:
                args.mic_floor = args.floor
            if args.mic_ceiling is None:
                args.mic_ceiling = args.ceiling
            if not -100 <= args.mic_floor < args.mic_ceiling <= 0:
                music.error("麦克风电平范围需满足 -100 ≤ mic-floor < mic-ceiling ≤ 0")
            if args.seconds is not None and (not math.isfinite(args.seconds) or args.seconds <= 0):
                music.error("--seconds 需要是大于 0 的有限数字")
            if not math.isfinite(args.hold) or args.hold <= 0:
                music.error("--hold 需要是大于 0 的有限数字")
            if not 0 < args.min_speed <= args.max_speed <= 1 / SWEEP_UPDATE_SECONDS:
                music.error("扫亮速度需满足 0 < min-speed ≤ max-speed ≤ 25 格/秒")
            signal.signal(signal.SIGTERM, stop_music)
            if args.levels_only:
                follow_audio(args)
                return 0
        if args.mode == "probe":
            probe()
            return 0
        if args.mode == "hid-path":
            print(find_audio_hid())
            return 0
        if args.mode == "audio-usb-path":
            print(find_audio_usb())
            return 0
        if args.mode == "check-auto":
            return check_auto(external_mic=args.external_mic, check_ring_brightness=args.check_ring_brightness)
        with ExitStack() as stack:
            turning_off = args.mode in ("off", "ring-off")
            if turning_off:
                if args.mode == "off":
                    usb = stack.enter_context(open_audio_usb())
                # Hold the stop request until the HID lock is released and the off command is sent.
                stop_lock = stack.enter_context(open_music_stop_lock())
                if not wait_for_lock(stop_lock, 5):
                    raise LedError("已有一条关灯命令正在执行")
            device = stack.enter_context(open_audio_hid(wait_seconds=5 if turning_off else 0))
            if args.mode == "music":
                stop_lock = stack.enter_context(open_music_stop_lock())
                if args.display in ("meter", "sweep"):
                    with open_audio_usb() as usb:
                        follow_audio(args, device, usb=usb, stop_lock=stop_lock)
                else:
                    follow_audio(args, device, stop_lock=stop_lock)
            elif args.mode == "check-direct":
                with open_audio_usb() as usb:
                    return check_direct(device, usb)
            elif args.mode == "ring-level":
                with open_audio_usb() as usb:
                    send_ring_level(usb, args.segments)
                    print(f"USB 已接收灯环 {args.segments} 格指令", flush=True)
            elif args.mode == "ring-dim":
                with open_audio_usb() as usb:
                    print(f"正在发送灯板渐变指令，等待约 {RING_DIM_SETTLE_SECONDS} 秒", flush=True)
                    send_ring_dim(usb)
                    print("USB 已接收渐变启动和停止指令，请观察灯环和顶部灯态", flush=True)
            elif args.mode == "off":
                if args.target == "top":
                    print("两灯会先闪红光，再点亮指定的底部格数", flush=True)
                    send_top_off(usb, args.ring_segments)
                    print(f"已发送顶部熄灭序列，底部恢复到 {args.ring_segments} 格", flush=True)
                elif args.target == "both":
                    send_both_off(usb)
                    print("已发送双灯熄灭指令，两灯会先闪红光再熄灭", flush=True)
                    if args.wait:
                        time.sleep(BOTH_OFF_SETTLE_SECONDS)
                else:
                    send_ring_level(usb, 0)
                    print("已发送底部灯环 0 格指令", flush=True)
            elif args.mode == "check-video":
                return check_video(device)
            elif args.mode == "check-followup":
                return check_followup(device)
            elif args.mode == "ring-off":
                turn_ring_off(device)
                print("已发送底部灯环熄灯指令", flush=True)
            else:
                name = "idle" if args.mode == "restore" else args.name
                send_state(device, name)
                print(f"已发送灯态 {name}（0x{HID_STATES[name]:04x}）", flush=True)
    except KeyboardInterrupt:
        return 130
    except (LedError, OSError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
