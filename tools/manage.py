#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import time
from pathlib import Path


MARKER = "NOCTALIA NIRI SHAKE CURSOR"
INIT_START = f"// BEGIN {MARKER}"
INIT_END = f"// END {MARKER}"
SETTINGS_START = f"    // BEGIN {MARKER}"
SETTINGS_END = f"    // END {MARKER}"
INIT_LINE = "ShakeCursorService.init();"
CURSOR_INCLUDE_RE = re.compile(r'^\s*include\s+"\.\/cfg\/cursor-locate\.kdl"(?:\s*//.*)?\s*$', re.MULTILINE)
ACCESSIBILITY_RE = re.compile(
    r"(?ms)^    // accessibility\s*\n"
    r"    property JsonObject accessibility: JsonObject \{\n"
    r"(?P<body>.*?)"
    r"^    \}\s*\n?"
)

DEFAULT_ACCESSIBILITY = {
    "shakeCursorEnabled": True,
    "shakeCursorMagnification": 2.5,
    "shakeCursorDurationMs": 900,
    "shakeCursorCooldownMs": 1600,
}

ACCESSIBILITY_PROPERTY_LINES = [
    "      property bool shakeCursorEnabled: true",
    "      property real shakeCursorMagnification: 2.5",
    "      property int shakeCursorDurationMs: 900",
    "      property int shakeCursorCooldownMs: 1600",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manage the Noctalia + niri shake cursor add-on.")
    parser.add_argument("action", choices=["install", "remove"])
    parser.add_argument("--config-home", default=os.environ.get("XDG_CONFIG_HOME"))
    parser.add_argument("--system-shell-source", default="/etc/xdg/quickshell/noctalia-shell")
    parser.add_argument("--skip-reload", action="store_true")
    return parser.parse_args()


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def log(message: str) -> None:
    print(f"[noctalia-shake-cursor] {message}")


def warn(message: str) -> None:
    print(f"[noctalia-shake-cursor] warning: {message}", file=sys.stderr)


def run(cmd: list[str], check: bool) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, check=check)


def xdg_config_home(cli_value: str | None) -> Path:
    if cli_value:
        return Path(cli_value).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    return json.loads(text)


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def build_accessibility_block(existing_lines: list[str] | None = None) -> str:
    body_lines: list[str] = []
    if existing_lines:
        for line in existing_lines:
            normalized = line.rstrip()
            if normalized and normalized not in body_lines:
                body_lines.append(normalized)

    for line in ACCESSIBILITY_PROPERTY_LINES:
        if line not in body_lines:
            body_lines.append(line)

    body = "\n".join(body_lines)
    return (
        f"    // BEGIN {MARKER}\n"
        "    // accessibility\n"
        "    property JsonObject accessibility: JsonObject {\n"
        f"{body}\n"
        "    }\n"
        f"    // END {MARKER}\n\n"
    )


def replace_marker_block(text: str, start_marker: str, end_marker: str, replacement: str) -> str:
    start_index = text.find(start_marker)
    if start_index == -1:
        return text

    line_start = text.rfind("\n", 0, start_index)
    if line_start == -1:
        line_start = 0
    else:
        line_start += 1

    end_index = text.find(end_marker, start_index)
    if end_index == -1:
        return text

    line_end = text.find("\n", end_index)
    if line_end == -1:
        line_end = len(text)
    else:
        line_end += 1

    return text[:line_start] + replacement + text[line_end:]


def ensure_shell_init(text: str) -> str:
    if INIT_START in text and INIT_END in text:
        return replace_marker_block(text, INIT_START, INIT_END, managed_init_block(text))

    line_match = re.search(r"^(?P<indent>[ \t]*)ShakeCursorService\.init\(\);\s*$", text, re.MULTILINE)
    if line_match:
        block = managed_init_block(text, indent=line_match.group("indent"))
        start = line_match.start()
        line_start = text.rfind("\n", 0, start)
        line_start = 0 if line_start == -1 else line_start + 1
        line_end = text.find("\n", line_match.end())
        line_end = len(text) if line_end == -1 else line_end + 1
        return text[:line_start] + block + text[line_end:]

    anchor = re.search(r"^(?P<indent>[ \t]*)IPCService\.init\(screenDetector\);\s*$", text, re.MULTILINE)
    if not anchor:
        raise RuntimeError("Could not find IPCService.init(screenDetector); in shell.qml")

    insert_at = text.find("\n", anchor.end())
    insert_at = len(text) if insert_at == -1 else insert_at + 1
    block = managed_init_block(text, indent=anchor.group("indent"))
    return text[:insert_at] + block + text[insert_at:]


def managed_init_block(text: str, indent: str | None = None) -> str:
    effective_indent = indent
    if effective_indent is None:
      anchor = re.search(r"^(?P<indent>[ \t]*)IPCService\.init\(screenDetector\);\s*$", text, re.MULTILINE)
      effective_indent = anchor.group("indent") if anchor else "          "
    return (
        f"{effective_indent}{INIT_START}\n"
        f"{effective_indent}{INIT_LINE}\n"
        f"{effective_indent}{INIT_END}\n"
    )


def remove_shell_init(text: str) -> str:
    if INIT_START in text and INIT_END in text:
        return replace_marker_block(text, INIT_START, INIT_END, "")
    return re.sub(r"^[ \t]*ShakeCursorService\.init\(\);\s*\n?", "", text, flags=re.MULTILINE)


def ensure_settings_qml(text: str) -> str:
    block = build_accessibility_block()

    if SETTINGS_START in text and SETTINGS_END in text:
        return replace_marker_block(text, SETTINGS_START.strip(), SETTINGS_END.strip(), block)

    match = ACCESSIBILITY_RE.search(text)
    if match:
        existing_body = [
            line.rstrip()
            for line in match.group("body").splitlines()
            if line.strip()
        ]
        block = build_accessibility_block(existing_body)
        return text[:match.start()] + block + text[match.end():]

    anchor = "\n    // ui\n"
    if anchor not in text:
        raise RuntimeError("Could not find the ui settings section in Commons/Settings.qml")

    return text.replace(anchor, "\n" + block + "    // ui\n", 1)


def remove_settings_qml(text: str) -> str:
    if SETTINGS_START in text and SETTINGS_END in text:
        return replace_marker_block(text, SETTINGS_START.strip(), SETTINGS_END.strip(), "")

    match = ACCESSIBILITY_RE.search(text)
    if not match:
        return text

    property_lines = [line.strip() for line in match.group("body").splitlines() if line.strip().startswith("property ")]
    expected = {line.strip() for line in ACCESSIBILITY_PROPERTY_LINES}
    if set(property_lines) != expected:
        return text

    return text[:match.start()] + text[match.end():]


def ensure_json_accessibility(path: Path, overwrite_existing: bool) -> None:
    data = load_json(path)
    if not isinstance(data, dict):
        raise RuntimeError(f"{path} does not contain a JSON object")

    accessibility = data.get("accessibility")
    if not isinstance(accessibility, dict):
        accessibility = {}
        data["accessibility"] = accessibility

    for key, value in DEFAULT_ACCESSIBILITY.items():
        if overwrite_existing or key not in accessibility:
            accessibility[key] = value

    write_json(path, data)


def remove_json_accessibility(path: Path) -> None:
    if not path.exists():
        return

    data = load_json(path)
    if not isinstance(data, dict):
        return

    accessibility = data.get("accessibility")
    if not isinstance(accessibility, dict):
        write_json(path, data)
        return

    for key in list(DEFAULT_ACCESSIBILITY):
        accessibility.pop(key, None)

    if not accessibility:
        data.pop("accessibility", None)

    write_json(path, data)


def ensure_niri_include(text: str) -> str:
    include_line = 'include "./cfg/cursor-locate.kdl" // noctalia-shake-cursor'
    if CURSOR_INCLUDE_RE.search(text):
        return CURSOR_INCLUDE_RE.sub(include_line, text, count=1)

    spawn_match = re.search(r"^spawn-at-startup\s", text, re.MULTILINE)
    insertion = include_line + "\n"
    if spawn_match:
        return text[:spawn_match.start()] + insertion + text[spawn_match.start():]

    if text and not text.endswith("\n"):
        text += "\n"
    return text + insertion


def remove_niri_include(text: str) -> str:
    updated = CURSOR_INCLUDE_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", updated)


def ensure_local_shell_copy(target_shell_dir: Path, system_shell_source: Path) -> None:
    if target_shell_dir.exists():
        return

    if not system_shell_source.exists():
        raise RuntimeError(
            f"Local Noctalia override does not exist and source shell was not found at {system_shell_source}"
        )

    log(f"Copying Noctalia shell override to {target_shell_dir}")
    shutil.copytree(system_shell_source, target_shell_dir)


def copy_payload(repo: Path, target_shell_dir: Path, niri_dir: Path) -> None:
    payload_dir = repo / "payload"

    service_src = payload_dir / "ShakeCursorService.qml"
    helper_src = payload_dir / "shake-cursor-detector.py"
    cursor_locate_src = payload_dir / "cursor-locate.kdl"

    service_dst = target_shell_dir / "Services" / "Control" / "ShakeCursorService.qml"
    helper_dst = target_shell_dir / "Scripts" / "python" / "src" / "control" / "shake-cursor-detector.py"
    cursor_locate_dst = niri_dir / "cfg" / "cursor-locate.kdl"

    service_dst.parent.mkdir(parents=True, exist_ok=True)
    helper_dst.parent.mkdir(parents=True, exist_ok=True)
    cursor_locate_dst.parent.mkdir(parents=True, exist_ok=True)

    shutil.copy2(service_src, service_dst)
    shutil.copy2(helper_src, helper_dst)
    shutil.copy2(cursor_locate_src, cursor_locate_dst)


def remove_payload(target_shell_dir: Path, niri_dir: Path) -> None:
    for path in [
        target_shell_dir / "Services" / "Control" / "ShakeCursorService.qml",
        target_shell_dir / "Scripts" / "python" / "src" / "control" / "shake-cursor-detector.py",
        niri_dir / "cfg" / "cursor-locate.kdl",
    ]:
        if path.exists():
            path.unlink()


def restart_quickshell(skip_reload: bool) -> None:
    if skip_reload:
        return

    if shutil.which("qs") is None:
        warn("qs was not found in PATH; skipping shell restart")
        return

    for pid in list_quickshell_pids():
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not list_quickshell_pids():
            break
        time.sleep(0.1)

    result = subprocess.run(["qs", "-c", "noctalia-shell", "--daemonize"], text=True, check=False)
    if result.returncode != 0:
        warn("qs restart reported a non-zero status")


def list_quickshell_pids() -> list[int]:
    if shutil.which("pgrep") is None:
        return []

    result = subprocess.run(
        ["pgrep", "-f", r"(^|/)qs( .*)?-c noctalia-shell($| )"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode not in (0, 1):
        return []

    pids: list[int] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            pids.append(int(line))
        except ValueError:
            continue
    return pids


def reload_niri(config_path: Path, skip_reload: bool) -> None:
    if skip_reload:
        return

    if shutil.which("niri") is None:
        warn("niri was not found in PATH; skipping niri reload")
        return

    if config_path.exists():
        run(["niri", "validate", "-c", str(config_path)], check=True)

    run(["niri", "msg", "action", "load-config-file"], check=False)


def warn_if_evdev_missing() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import evdev"],
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0:
        warn("python-evdev is not available for the active python3 interpreter")


def install(args: argparse.Namespace) -> None:
    repo = repo_root()
    config_home = xdg_config_home(args.config_home)
    target_shell_dir = config_home / "quickshell" / "noctalia-shell"
    niri_dir = config_home / "niri"
    noctalia_dir = config_home / "noctalia"

    ensure_local_shell_copy(target_shell_dir, Path(args.system_shell_source))
    copy_payload(repo, target_shell_dir, niri_dir)

    shell_qml = target_shell_dir / "shell.qml"
    settings_qml = target_shell_dir / "Commons" / "Settings.qml"
    defaults_json = target_shell_dir / "Assets" / "settings-default.json"
    user_settings_json = noctalia_dir / "settings.json"
    niri_config = niri_dir / "config.kdl"

    write_text(shell_qml, ensure_shell_init(read_text(shell_qml)))
    write_text(settings_qml, ensure_settings_qml(read_text(settings_qml)))
    ensure_json_accessibility(defaults_json, overwrite_existing=False)
    ensure_json_accessibility(user_settings_json, overwrite_existing=False)
    write_text(niri_config, ensure_niri_include(read_text(niri_config)))

    warn_if_evdev_missing()
    reload_niri(niri_config, args.skip_reload)
    restart_quickshell(args.skip_reload)

    log("Install complete")
    log("If shake detection does not trigger, check input ACLs or install extras/udev/90-noctalia-shake-cursor.rules")


def remove(args: argparse.Namespace) -> None:
    config_home = xdg_config_home(args.config_home)
    target_shell_dir = config_home / "quickshell" / "noctalia-shell"
    niri_dir = config_home / "niri"
    noctalia_dir = config_home / "noctalia"

    shell_qml = target_shell_dir / "shell.qml"
    settings_qml = target_shell_dir / "Commons" / "Settings.qml"
    defaults_json = target_shell_dir / "Assets" / "settings-default.json"
    user_settings_json = noctalia_dir / "settings.json"
    niri_config = niri_dir / "config.kdl"

    if shell_qml.exists():
        write_text(shell_qml, remove_shell_init(read_text(shell_qml)))

    if settings_qml.exists():
        write_text(settings_qml, remove_settings_qml(read_text(settings_qml)))

    if defaults_json.exists():
        remove_json_accessibility(defaults_json)

    if user_settings_json.exists():
        remove_json_accessibility(user_settings_json)

    if niri_config.exists():
        write_text(niri_config, remove_niri_include(read_text(niri_config)))

    remove_payload(target_shell_dir, niri_dir)
    reload_niri(niri_config, args.skip_reload)
    restart_quickshell(args.skip_reload)
    log("Remove complete")


def main() -> int:
    args = parse_args()
    try:
        if args.action == "install":
            install(args)
        else:
            remove(args)
        return 0
    except Exception as error:
        warn(str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
