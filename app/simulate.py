"""Synthetic CLI responses. This process has no hardware or audio access."""

import signal
import sys
import time


def stop(_signum, _frame):
    raise SystemExit(130)


def main(args):
    signal.signal(signal.SIGTERM, stop)
    if args[0] == "music":
        while True:
            print("音频电平 8/20（模拟）", flush=True)
            time.sleep(0.5)
    if args[:3] == ["off", "--target", "both"] and "--wait" in args:
        print("模拟双灯关闭，等待灯板过渡", flush=True)
        time.sleep(1.2)
    else:
        time.sleep(0.15)
    print("模拟操作完成", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
