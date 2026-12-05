"""ThinkSmart 灯带管理 · desktop entry point."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from queue import Empty, Queue
import signal
import subprocess
import sys
from threading import Thread
import time
import tkinter as tk
from tkinter import font, messagebox, ttk

from backend import APP_DIR, Availability, Backend, EFFECTS, INPUTS, PRESETS

TITLE = "ThinkSmart 灯带管理"
BG = "#F4F6F9"
PANEL = "#FFFFFF"
INK = "#15233B"
MUTED = "#4B5C72"
BLUE = "#124BB8"
EDGE = "#D9E1ED"


@dataclass(frozen=True)
class Step:
    label: str
    args: tuple[str, ...]
    targets: tuple[tuple[str, bool | None], ...] = ()
    audio: bool = False
    settle: bool = False


class Job:
    def __init__(self, command, step):
        self.step = step
        self.label = step.label
        self.audio = step.audio
        self.events = Queue()
        self.stop_by = None
        self.forced = False
        self.timed_out = False
        self.receiving = False
        self.last_line = ""
        self.deadline = time.monotonic() + (10 if self.audio else 55)
        self.wait_until = None
        self.proc = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", start_new_session=sys.platform != "win32",
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            with self.proc.stdout:
                for line in self.proc.stdout:
                    self.events.put(line.strip())
        finally:
            self.events.put(self.proc.wait())

    def stop(self):
        if self.stop_by is None:
            self.stop_by = time.monotonic() + 5
            self.proc.terminate()

    def kill_if_late(self):
        if self.stop_by is None or self.forced or time.monotonic() < self.stop_by:
            return
        self.forced = True
        try:
            if sys.platform != "win32":
                os.killpg(self.proc.pid, signal.SIGKILL)
            else:
                self.proc.kill()
        except ProcessLookupError:
            pass


class Manager:
    def __init__(self, root, backend, bridge=None):
        self.root = root
        self.backend = backend
        self.bridge = bridge
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.check = None
        self.cap = None
        self.job = None
        self.pending = deque()
        self.targets = {"top": None, "ring": None}
        self.closing = False
        self.exit_pending = False
        self.tick_id = None
        self.next_check = 0
        self.status = tk.StringVar(value="正在识别设备…")
        self.device_detail = tk.StringVar()
        self.result = tk.StringVar(value="尚未操作")
        self.activity = tk.StringVar()
        self.count = tk.IntVar(value=12)
        self.preset = tk.StringVar(value=PRESETS["ringing"])
        self.source = tk.StringVar(value=INPUTS["playback"])
        self.effect = tk.StringVar(value=EFFECTS["meter"])
        self.audio_state = tk.StringVar()
        self.top_hint = tk.StringVar()
        self.ring_hint = tk.StringVar()
        self.log, self.log_path = self.setup_log()
        self.configure()
        self.draw()
        self.refresh()
        self.tick()

    def setup_log(self):
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        else:
            base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        filename = "demo.log" if self.backend.demo else "manager.log"
        path = base / "thinksmart-light-manager" / filename
        logger = logging.Logger(TITLE)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(path, maxBytes=256 * 1024, backupCount=2, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
        except OSError:
            return logger, None
        return logger, path

    def configure(self):
        root = self.root
        root.title(TITLE)
        root.configure(bg=BG)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.icon = tk.PhotoImage(file=APP_DIR / "logo.png")
        root.iconphoto(True, self.icon)
        if sys.platform == "win32" and (APP_DIR / "logo.ico").exists():
            root.iconbitmap(default=str(APP_DIR / "logo.ico"))
        families = set(font.families(root))
        self.family = next((x for x in ("Noto Sans CJK SC", "Microsoft YaHei UI", "Microsoft YaHei",
                                       "PingFang SC", "WenQuanYi Zen Hei") if x in families), "TkDefaultFont")
        root.option_add("*TCombobox*Listbox.font", (self.family, 10))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", font=(self.family, 10), padding=(12, 7), background="#EDF2FA",
                        foreground=INK, bordercolor=EDGE, lightcolor=EDGE, darkcolor=EDGE)
        style.map("TButton", background=[("disabled", "#F1F3F7"), ("active", "#DDE8FA")],
                  foreground=[("disabled", "#65758A")])
        style.configure("Primary.TButton", background=BLUE, foreground=PANEL,
                        bordercolor=BLUE, lightcolor=BLUE, darkcolor=BLUE)
        style.map("Primary.TButton", background=[("disabled", "#E8EDF5"), ("active", "#0C409F")],
                  foreground=[("disabled", "#65758A"), ("!disabled", PANEL)])
        style.configure("TCombobox", padding=4, arrowsize=15)
        style.map("TCombobox", fieldbackground=[("readonly", PANEL), ("disabled", "#F1F3F7")],
                  foreground=[("disabled", "#65758A"), ("readonly", INK)])

    def label(self, parent, value, size=10, *, strong=False, color=INK, wrap=0, **options):
        text_option = {"text": value} if isinstance(value, str) else {"textvariable": value}
        return tk.Label(parent, **text_option, bg=parent["bg"], fg=color, justify="left",
                        font=(self.family, size, "bold" if strong else "normal"),
                        wraplength=wrap, anchor="w", **options)

    def card(self, parent):
        return tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground=EDGE, padx=13, pady=9)

    def combo(self, parent, variable, choices, width):
        return ttk.Combobox(parent, textvariable=variable, values=tuple(choices.values()), state="readonly",
                            font=(self.family, 10), width=width)

    def draw(self):
        outer = tk.Frame(self.root, bg=BG, padx=16, pady=13)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x", pady=(0, 9))
        logo = self.icon.subsample(4, 4)
        self.header_icon = logo
        tk.Label(head, image=logo, bg=BG, borderwidth=0).pack(side="left", padx=(0, 10))
        words = tk.Frame(head, bg=BG)
        words.pack(side="left")
        self.label(words, TITLE, 17, strong=True).pack(anchor="w")
        platform = "Windows" if sys.platform == "win32" else "Ubuntu"
        subtitle = "ThinkSmart Hub 11H0  ·  " + ("模拟演示" if self.backend.demo else platform + " x86_64")
        self.label(words, subtitle, 9, color=MUTED).pack(anchor="w")
        self.all_toggle = ttk.Button(head, command=lambda: self.toggle("both"), style="Primary.TButton")
        self.all_toggle.pack(side="right", padx=(10, 0))
        device = self.card(outer)
        device.pack(fill="x", pady=(0, 9))
        actions = tk.Frame(device, bg=PANEL)
        actions.pack(side="right", padx=(8, 0))
        ttk.Button(actions, text="刷新", command=self.refresh).pack(side="left", padx=(0, 4))
        ttk.Button(actions, text="复制状态", command=self.copy_status).pack(side="left", padx=(0, 4))
        self.reset = ttk.Button(actions, text="复位", command=self.reset_lamps)
        self.reset.pack(side="left")
        self.label(device, self.status, 11, strong=True, color=BLUE).pack(anchor="w")
        self.label(device, self.device_detail, 9, color=MUTED, wrap=280).pack(anchor="w")

        lamps = tk.Frame(outer, bg=BG)
        lamps.pack(fill="x", pady=(0, 9))
        lamps.columnconfigure((0, 1), weight=1, uniform="lamps")
        top = self.card(lamps)
        top.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        ring = self.card(lamps)
        ring.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self.label(top, "顶部小灯", 12, strong=True).pack(anchor="w")
        self.label(top, self.top_hint, 9, color=MUTED, wrap=235).pack(anchor="w", pady=(2, 6))
        self.top_toggle = ttk.Button(top, command=lambda: self.toggle("top"))
        self.top_toggle.pack(anchor="w")

        self.label(ring, "底部灯环", 12, strong=True).pack(anchor="w")
        self.label(ring, self.ring_hint, 9, color=MUTED, wrap=235).pack(anchor="w", pady=(2, 6))
        ring_actions = tk.Frame(ring, bg=PANEL)
        ring_actions.pack(fill="x")
        self.ring_toggle = ttk.Button(ring_actions, command=lambda: self.toggle("ring"))
        self.ring_toggle.pack(side="left")
        self.spin = ttk.Spinbox(ring_actions, from_=1, to=20, width=3, textvariable=self.count, state="readonly",
                                font=(self.family, 10), command=self.change_ring_count)
        self.spin.pack(side="left", padx=(8, 4))
        self.label(ring_actions, "格", 9, color=MUTED).pack(side="left")

        sound = self.card(outer)
        sound.pack(fill="x", pady=(0, 9))
        self.label(sound, "音乐与律动 · 底部灯环", 11, strong=True).pack(anchor="w")
        sound_actions = tk.Frame(sound, bg=PANEL)
        sound_actions.pack(fill="x", pady=(5, 3))
        self.sources = self.combo(sound_actions, self.source, INPUTS, 14)
        self.sources.pack(side="left", padx=(0, 6))
        self.effects = self.combo(sound_actions, self.effect, EFFECTS, 10)
        self.effects.pack(side="left")
        self.audio_toggle = ttk.Button(sound_actions, text="启动联动", command=self.toggle_audio, style="Primary.TButton")
        self.audio_toggle.pack(side="right", padx=(8, 0))
        self.label(sound, self.audio_state, 9, color=MUTED, wrap=520).pack(anchor="w", pady=(3, 0))

        feedback = self.card(outer)
        feedback.pack(fill="x")
        self.label(feedback, self.activity, 10, strong=True, wrap=515).pack(anchor="w")
        self.label(feedback, self.result, 9, color=MUTED, wrap=515).pack(anchor="w")
        extra = tk.Frame(outer, bg=BG)
        extra.pack(fill="x", pady=(6, 0))
        ttk.Button(extra, text="能力与验证", command=self.details).pack(side="left")
        if self.bridge:
            ttk.Button(extra, text="复制 Android 配对码", command=self.copy_pairing).pack(side="right")
        self.presets = self.combo(extra, self.preset, self.backend.presets, 9)
        self.presets.pack(side="left", padx=(6, 4))
        self.apply = ttk.Button(extra, text="应用灯效", command=self.apply_preset)
        self.apply.pack(side="left")
        self.update_controls()

    @staticmethod
    def selected(variable, choices):
        return next(key for key, value in choices.items() if value == variable.get())

    def details(self):
        messagebox.showinfo(
            "灯控能力与验证",
            "刷新检查设备和权限。灯态无法从硬件读回，界面显示本次会话的操作目标。\n\n"
            "Ubuntu｜顶部熄灯沿用双灯先闪红再熄灭的固件序列。约 40 秒后，底部按最后一次选择处理。"
            "开启顶部会用空闲预设，再恢复已选的灯环状态，期间底部可能短暂变化。\n\n"
            "Windows｜空闲、来电和常亮使用已在真机发送的 HID 预设。"
            "单灯开关、双灯关闭及音频联动仍待 Windows 适配。\n\n"
            "日志｜" + (str(self.log_path) if self.log_path else "无法写入日志"),
            parent=self.root,
        )

    def planned(self):
        targets = self.targets.copy()
        if self.job:
            targets.update(self.job.step.targets)
        for step in self.pending:
            targets.update(step.targets)
        return targets

    @staticmethod
    def lamp_text(target):
        return {True: "目标开启", False: "目标关闭", None: "实际灯态未读取"}[target]

    def update_controls(self):
        cap = self.cap or Availability("", "")
        available = not self.closing
        targets = self.planned()
        audio = self.job and self.job.audio
        next_actions = (
            (self.top_toggle, "开启顶部" if targets["top"] is False else "关闭顶部"),
            (self.ring_toggle, "开启底部" if not self.ring_is_on(targets) else "关闭底部"),
            (self.all_toggle, "全部开启" if not (audio and not self.pending)
             and all(v is False for v in targets.values()) else "全部关闭"),
        )
        for button, action in next_actions:
            button.configure(text=action if cap.direct or self.backend.demo else "开关待适配"
                             if sys.platform == "win32" else action)
            button.state(["!disabled"] if available and cap.direct else ["disabled"])
        for widget in (self.reset, self.apply):
            widget.state(["!disabled"] if available and cap.fixed else ["disabled"])
        self.spin.configure(state="readonly" if available and cap.direct else "disabled")
        self.presets.configure(state="readonly" if available and cap.fixed else "disabled")
        for widget in (self.sources, self.effects):
            widget.configure(state="readonly" if available and cap.audio and not audio else "disabled")
        self.audio_toggle.configure(text="停止联动" if audio else "启动联动")
        can_start = not self.job and not self.pending
        can_stop = audio and self.job.stop_by is None
        audio_available = available and cap.audio and (can_start or can_stop)
        self.audio_toggle.state(["!disabled"] if audio_available else ["disabled"])
        self.top_hint.set(self.lamp_text(targets["top"]))
        self.ring_hint.set("音频联动中" if audio and self.job.stop_by is None else self.lamp_text(targets["ring"]))
        if not audio:
            self.audio_state.set("选择声源并启动时才采集，停止后释放。" if cap.audio else
                                 "Windows 音频联动待适配。" if sys.platform == "win32" and not self.backend.demo
                                 else "当前设备或音频依赖不可用。")
        self.update_activity()

    def update_activity(self):
        job = self.job
        if not job:
            self.activity.set("就绪" if not self.closing else "正在关闭")
        elif job.wait_until is not None:
            remaining = max(0, int(job.wait_until - time.monotonic() + 0.99))
            context = "，已接收后续操作" if self.pending else ""
            self.activity.set(f"灯板过渡约剩 {remaining} 秒{context}")
        elif self.pending:
            self.activity.set(f"{job.label} · 后续 {len(self.pending)} 步已排队")
        else:
            self.activity.set(f"{job.label} · {'停止中' if job.stop_by is not None else '运行中'}")

    def refresh(self):
        if self.check is None and not self.closing:
            self.status.set("正在刷新设备…")
            self.check = self.pool.submit(self.backend.discover)

    def copy_status(self):
        snapshot = "\n".join((TITLE, self.status.get(), self.device_detail.get(),
                              f"顶部小灯 · {self.top_hint.get()}", f"底部灯环 · {self.ring_hint.get()}",
                              self.activity.get(), self.result.get(),
                              f"日志 · {self.log_path}" if self.log_path else "日志不可用"))
        self.root.clipboard_clear()
        self.root.clipboard_append(snapshot)
        self.result.set("状态已复制")
        self.log.info("状态已复制")

    def copy_pairing(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.bridge.token)
        self.result.set("Android 配对码已复制")

    def android_request(self, action):
        controls = {
            "top": self.top_toggle, "ring": self.ring_toggle, "both": self.all_toggle,
            "audio": self.audio_toggle, "reset": self.reset,
        }
        if action in controls:
            controls[action].invoke()
        elif action == "refresh":
            self.refresh()
        elif action in ("playback", "mic", "mixed") and self.sources.instate(["!disabled"]):
            self.source.set(INPUTS["both" if action == "mixed" else action])
        elif action in EFFECTS and self.effects.instate(["!disabled"]):
            self.effect.set(EFFECTS[action])
        source = self.selected(self.source, INPUTS)
        return {
            "text": {
                **{name: button.cget("text") for name, button in controls.items()},
                "status": self.status.get(), "detail": self.device_detail.get(),
                "topHint": self.top_hint.get(), "ringHint": self.ring_hint.get(),
                "audioHint": self.audio_state.get(), "activity": self.activity.get(), "result": self.result.get(),
            },
            "enabled": {
                **{name: button.instate(["!disabled"]) for name, button in controls.items()},
                "refresh": self.check is None and not self.closing,
                "source": self.sources.instate(["!disabled"]), "effect": self.effects.instate(["!disabled"]),
            },
            "source": "mixed" if source == "both" else source,
            "effect": self.selected(self.effect, EFFECTS),
        }

    def ring_step(self, on):
        count = self.count.get() if on else 0
        return Step(f"开启底部 · {count} 格" if on else "关闭底部", ("ring-level", str(count)), (("ring", on),))

    def reset_lamps(self):
        if self.cap and self.cap.fixed:
            self.submit(Step("复位 · 恢复空闲", ("state", "idle"), (("top", True), ("ring", True))))

    def apply_preset(self):
        if not self.cap or not self.cap.fixed:
            return
        preset = self.selected(self.preset, PRESETS)
        if preset not in self.backend.presets:
            return
        if preset == "idle":
            self.reset_lamps()
        else:
            self.submit(Step(PRESETS[preset], ("state", preset), (("top", None), ("ring", None))))

    def toggle(self, lamp):
        if not self.cap or not self.cap.direct:
            return
        targets = self.planned()
        audio = self.job and self.job.audio and not self.pending
        off = Step("关闭两灯", ("off", "--target", "both", "--wait"),
                   (("top", False), ("ring", False)), settle=True)
        if lamp == "ring":
            self.submit(self.ring_step(not self.ring_is_on(targets)))
        elif lamp == "both":
            if not audio and all(value is False for value in targets.values()):
                self.submit(Step("开启两灯", ("state", "idle"), (("top", True), ("ring", True))),
                            self.ring_step(True))
            else:
                if self.job and self.job.step.settle:
                    self.pending.clear()
                    self.update_controls()
                else:
                    self.submit(off, replace_pending=True)
        elif targets["top"] is False:
            steps = [Step("开启顶部 · 恢复空闲", ("state", "idle"), (("top", True), ("ring", True)))]
            if targets["ring"] is not None:
                steps.append(self.ring_step(targets["ring"]))
            self.submit(*steps)

        else:
            keep_ring = targets["ring"] is not False
            steps = [Step("关闭顶部 · 灯板过渡", off.args, off.targets, settle=True)]
            if keep_ring:
                steps.append(self.ring_step(True))
            self.submit(*steps)

    def ring_is_on(self, targets):
        return bool((self.job and self.job.audio and not self.pending) or targets["ring"] is not False)

    def change_ring_count(self):
        if self.cap and self.cap.direct and not (self.job and self.job.audio) and self.planned()["ring"] is True:
            self.submit(self.ring_step(True))

    def toggle_audio(self):
        if self.job and self.job.audio:
            self.submit(self.ring_step(self.targets["ring"] is True))
        elif self.cap and self.cap.audio and not self.pending and not self.job:
            source = self.selected(self.source, INPUTS)
            effect = self.selected(self.effect, EFFECTS)
            self.submit(Step(f"{self.source.get()} · {self.effect.get()}",
                             ("music", "--input", source, "--display", effect, "--exit-state", "none"),
                             audio=True))

    def submit(self, *steps, replace_pending=False):
        if self.closing:
            return
        if replace_pending:
            self.pending.clear()
        for step in steps:
            if step.args[0] == "ring-level" and self.pending and self.pending[-1].args[0] == "ring-level":
                self.pending.pop()
            self.pending.append(step)
        if self.job and self.job.audio:
            self.stop_audio()
        self.run_pending()
        self.update_controls()

    def run_pending(self):
        if self.job or not self.pending:
            return
        step = self.pending.popleft()
        try:
            self.job = Job(self.backend.command(*step.args), step)
        except (OSError, RuntimeError) as error:
            self.pending.clear()
            detail = f"{step.label} · 启动失败。{error}"
            self.result.set(detail)
            self.log.warning(detail)
            return
        self.log.info("执行 %s", step.label)
        if step.audio:
            self.audio_state.set("正在连接音频源…")

    def stop_audio(self):
        if self.job and self.job.audio and self.job.stop_by is None:
            self.job.stop()
            self.audio_state.set("正在停止并释放音频源…")

    def finish(self, code):
        job = self.job
        self.job = None
        audio_stopped = job.audio and job.stop_by is not None and (self.backend.demo or code in (0, 130, -15))
        success = not job.timed_out and not job.forced and (code == 0 or audio_stopped)
        if job.forced:
            text = "等待退出超时，进程已终止"
        elif job.timed_out:
            text = "等待音频电平超时，联动进程已退出" if job.audio else "操作超时，进程已退出"
        elif audio_stopped or (job.audio and code == 0):
            text = "联动已停止，音源进程已退出"
        elif not success:
            text = f"执行失败。{job.last_line or '退出码 ' + str(code)}"
        else:
            text = "模拟操作完成" if self.backend.demo else "指令已发送"
        if success:
            self.targets.update(job.step.targets)
        elif not job.audio:
            self.targets.update((lamp, None) for lamp, _ in job.step.targets)
            self.pending.clear()
        if job.audio and not self.pending:
            self.targets["ring"] = None
        self.result.set(f"{job.label} · {text[:125]}")
        self.log.info(self.result.get())
        self.run_pending()
        self.update_controls()

    def handle_job(self):
        job = self.job
        if not job:
            return
        while True:
            try:
                event = job.events.get_nowait()
            except Empty:
                break
            if isinstance(event, int):
                self.finish(event)
                return
            if event:
                job.last_line = event
                if job.step.settle and job.wait_until is None:
                    if event.startswith(("已发送双灯熄灭指令", "模拟双灯关闭")):
                        job.wait_until = time.monotonic() + (1.2 if self.backend.demo else 40)
            if job.audio and job.stop_by is None and event.startswith("音频电平"):
                job.receiving = True
                audio_detail = "模拟信号" if self.backend.demo else "已收到音频信号"
                self.audio_state.set(f"联动运行中 · {job.label} · {audio_detail}")
        if time.monotonic() > job.deadline and not job.receiving and job.stop_by is None:
            job.timed_out = True
            job.stop()
            self.result.set(f"{job.label} · 等待响应超时，正在终止")
            self.update_controls()
        job.kill_if_late()
        self.update_activity()

    def tick(self):
        self.tick_id = None
        if self.bridge:
            self.bridge.drain(self.android_request)
        if self.exit_pending and not self.closing:
            self.close()
            if not self.job:
                return
        self.handle_job()
        if self.closing and self.job is None:
            self.destroy()
            return
        if self.check and self.check.done():
            try:
                available = self.check.result()
            except Exception as error:
                available = Availability("设备检测失败", str(error))
            if available != self.cap:
                self.log.info("%s · %s", available.status, available.detail)
                if self.cap and not available.fixed and not available.direct and self.job is None:
                    self.targets = {"top": None, "ring": None}
            self.cap = available
            self.status.set(self.cap.status)
            self.device_detail.set(self.cap.detail)
            self.check = None
            self.next_check = time.monotonic() + 5
            self.update_controls()
        if self.job is None and time.monotonic() > self.next_check:
            self.refresh()
        self.tick_id = self.root.after(100, self.tick)

    def close(self):
        self.closing = True
        if self.job is None:
            self.destroy()
        elif self.job.audio:
            if not self.pending:
                self.pending.append(self.ring_step(self.targets["ring"] is True))
            self.stop_audio()
        else:
            self.result.set(f"{self.job.label} · 等待操作结束后关闭")
        if self.job:
            self.update_controls()

    def destroy(self):
        if self.tick_id is not None:
            self.root.after_cancel(self.tick_id)
            self.tick_id = None
        self.pool.shutdown(wait=False, cancel_futures=True)
        if self.bridge:
            self.bridge.close()
        for handler in self.log.handlers:
            handler.close()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--demo", choices=("ready", "missing", "denied", "unsupported"))
    parser.add_argument("--android-bridge", action="store_true", help="在本机启用 Android 配对入口（Ubuntu）")
    args = parser.parse_args()
    if args.android_bridge and sys.platform != "linux":
        parser.error("Android 配对入口需要 Ubuntu")
    root = tk.Tk(className="thinksmart-light-manager")
    bridge = None
    if args.android_bridge:
        from bridge import AndroidBridge
        try:
            bridge = AndroidBridge()
        except OSError as error:
            messagebox.showerror(TITLE, f"无法启动 Android 配对入口。{error}", parent=root)
            root.destroy()
            return 1
    manager = Manager(root, Backend(args.demo), bridge)

    def close_on_signal(_signal, _frame):
        manager.exit_pending = True

    signal.signal(signal.SIGTERM, close_on_signal)
    root.mainloop()


if __name__ == "__main__":
    raise SystemExit(main())
