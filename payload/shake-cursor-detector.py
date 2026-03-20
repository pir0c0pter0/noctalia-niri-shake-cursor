#!/usr/bin/env python3
"""Detect sustained horizontal mouse shakes and emit lifecycle JSON lines."""

from __future__ import annotations

import argparse
import json
import selectors
import signal
import sys
import time
from collections import deque

from evdev import InputDevice, ecodes, list_devices


RUNNING = True


def stop_running(_signum, _frame):
    global RUNNING
    RUNNING = False


def emit(event_type: str) -> None:
    print(json.dumps({"type": event_type, "timestamp": time.time()}), flush=True)


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class ShakeDetector:
    def __init__(
        self,
        window_ms: int,
        min_horizontal_path: float,
        max_net_ratio: float,
        max_vertical_ratio: float,
        min_direction_changes: int,
        min_horizontal_delta: float,
        keepalive_ms: int,
        idle_ms: int,
    ) -> None:
        self.window_s = window_ms / 1000.0
        self.min_horizontal_path = min_horizontal_path
        self.max_net_ratio = max_net_ratio
        self.max_vertical_ratio = max_vertical_ratio
        self.min_direction_changes = min_direction_changes
        self.min_horizontal_delta = min_horizontal_delta
        self.keepalive_s = keepalive_ms / 1000.0
        self.idle_s = idle_ms / 1000.0

        self.events: deque[tuple[float, float, float]] = deque()
        self.direction_changes: deque[float] = deque()
        self.last_direction = 0
        self.active = False
        self.last_qualified_at = 0.0
        self.last_emit_at = 0.0

    def trim(self, timestamp: float) -> None:
        cutoff = timestamp - self.window_s

        while self.events and self.events[0][0] < cutoff:
          self.events.popleft()

        while self.direction_changes and self.direction_changes[0] < cutoff:
          self.direction_changes.popleft()

        if not self.events:
          self.last_direction = 0

    def qualifies(self) -> bool:
        horizontal_path = sum(abs(event_dx) for _, event_dx, _ in self.events)
        if horizontal_path < self.min_horizontal_path:
            return False

        vertical_path = sum(abs(event_dy) for _, _, event_dy in self.events)
        net_dx = abs(sum(event_dx for _, event_dx, _ in self.events))

        if len(self.direction_changes) < self.min_direction_changes:
            return False

        if net_dx > horizontal_path * self.max_net_ratio:
            return False

        if vertical_path > max(horizontal_path * self.max_vertical_ratio, 24):
            return False

        return True

    def feed(self, dx: float, dy: float, timestamp: float) -> list[str]:
        if dx == 0 and dy == 0:
            return []

        self.events.append((timestamp, dx, dy))
        self.trim(timestamp)

        if abs(dx) >= self.min_horizontal_delta:
            direction = 1 if dx > 0 else -1
            if self.last_direction and direction != self.last_direction:
                self.direction_changes.append(timestamp)
            self.last_direction = direction

        if not self.qualifies():
            return []

        self.last_qualified_at = timestamp

        if not self.active:
            self.active = True
            self.last_emit_at = timestamp
            return ["shake-start"]

        if timestamp - self.last_emit_at >= self.keepalive_s:
            self.last_emit_at = timestamp
            return ["shake-continue"]

        return []

    def tick(self, timestamp: float) -> list[str]:
        self.trim(timestamp)

        if self.active and timestamp - self.last_qualified_at >= self.idle_s:
            self.active = False
            self.last_emit_at = 0.0
            self.last_qualified_at = 0.0
            self.events.clear()
            self.direction_changes.clear()
            self.last_direction = 0
            return ["shake-end"]

        return []


class PointerDeviceMonitor:
    def __init__(self, debug: bool) -> None:
        self.debug = debug
        self.selector = selectors.DefaultSelector()
        self.devices: dict[str, InputDevice] = {}
        self.pending_motion: dict[str, list[int]] = {}

    def close_all(self) -> None:
        for path in list(self.devices):
            self.close_device(path)

    def close_device(self, path: str) -> None:
        device = self.devices.pop(path, None)
        self.pending_motion.pop(path, None)

        if device is None:
            return

        try:
            self.selector.unregister(device.fd)
        except Exception:
            pass

        try:
            device.close()
        except Exception:
            pass

        if self.debug:
            log(f"closed {path}")

    def scan(self) -> None:
        for path in list_devices():
            if path in self.devices:
                continue

            try:
                device = InputDevice(path)
            except OSError as error:
                if self.debug:
                    log(f"skip {path}: {error}")
                continue

            if not self.is_pointer_device(device):
                device.close()
                continue

            self.devices[path] = device
            self.pending_motion[path] = [0, 0]
            self.selector.register(device.fd, selectors.EVENT_READ, device)

            if self.debug:
                log(f"tracking {path}: {device.name}")

    @staticmethod
    def is_pointer_device(device: InputDevice) -> bool:
        capabilities = device.capabilities(absinfo=False)
        relative_axes = set(capabilities.get(ecodes.EV_REL, []))
        key_codes = set(capabilities.get(ecodes.EV_KEY, []))

        has_relative_motion = ecodes.REL_X in relative_axes and ecodes.REL_Y in relative_axes
        has_mouse_buttons = ecodes.BTN_MOUSE in key_codes or ecodes.BTN_LEFT in key_codes

        return has_relative_motion and has_mouse_buttons


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Detect sustained shake gestures from mouse motion.")
    parser.add_argument("--window-ms", type=int, default=550)
    parser.add_argument("--min-horizontal-path", type=float, default=85.0)
    parser.add_argument("--max-net-ratio", type=float, default=0.60)
    parser.add_argument("--max-vertical-ratio", type=float, default=1.4)
    parser.add_argument("--min-direction-changes", type=int, default=2)
    parser.add_argument("--min-horizontal-delta", type=float, default=1.0)
    parser.add_argument("--keepalive-ms", type=int, default=90)
    parser.add_argument("--idle-ms", type=int, default=180)
    parser.add_argument("--scan-interval-ms", type=int, default=3000)
    parser.add_argument("--debug", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    signal.signal(signal.SIGINT, stop_running)
    signal.signal(signal.SIGTERM, stop_running)

    detector = ShakeDetector(
        window_ms=args.window_ms,
        min_horizontal_path=args.min_horizontal_path,
        max_net_ratio=args.max_net_ratio,
        max_vertical_ratio=args.max_vertical_ratio,
        min_direction_changes=args.min_direction_changes,
        min_horizontal_delta=args.min_horizontal_delta,
        keepalive_ms=args.keepalive_ms,
        idle_ms=args.idle_ms,
    )

    monitor = PointerDeviceMonitor(debug=args.debug)
    monitor.scan()
    next_scan_at = time.monotonic() + (args.scan_interval_ms / 1000.0)

    try:
        while RUNNING:
            now = time.monotonic()
            if now >= next_scan_at:
                monitor.scan()
                next_scan_at = now + (args.scan_interval_ms / 1000.0)

            events = monitor.selector.select(timeout=0.05)
            for key, _mask in events:
                device: InputDevice = key.data
                path = device.path

                try:
                    for event in device.read():
                        if event.type == ecodes.EV_REL:
                            motion = monitor.pending_motion[path]
                            if event.code == ecodes.REL_X:
                                motion[0] += event.value
                            elif event.code == ecodes.REL_Y:
                                motion[1] += event.value
                        elif event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                            dx, dy = monitor.pending_motion[path]
                            monitor.pending_motion[path] = [0, 0]

                            for event_type in detector.feed(dx, dy, time.monotonic()):
                                emit(event_type)
                except OSError as error:
                    if args.debug:
                        log(f"device error {path}: {error}")
                    monitor.close_device(path)

            for event_type in detector.tick(time.monotonic()):
                emit(event_type)

        return 0
    finally:
        monitor.close_all()


if __name__ == "__main__":
    raise SystemExit(main())
