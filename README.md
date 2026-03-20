# Noctalia Niri Shake Cursor

Shake the mouse and the cursor grows on `Noctalia + niri`.

This add-on installs a native Noctalia service that:

- detects sustained horizontal mouse shake with `python-evdev`
- keeps the cursor enlarged while shake activity continues
- restores the cursor only after the shake stops
- paces the grow/shrink steps against the current monitor refresh rate

The implementation is still bound by how fast `niri msg action load-config-file` can apply cursor size changes. The target pacing follows the monitor refresh rate, but the final smoothness depends on `niri` reload latency.

## Requirements

- `Noctalia` running through `qs`
- `niri`
- `python3`
- `python-evdev`
- `git`

## Install

```bash
git clone https://github.com/pir0c0pter0/noctalia-niri-shake-cursor.git
cd noctalia-niri-shake-cursor
./install.sh
```

What `install.sh` does:

- creates `~/.config/quickshell/noctalia-shell` from `/etc/xdg/quickshell/noctalia-shell` if needed
- installs the shake cursor service and detector helper
- patches `shell.qml`, `Commons/Settings.qml`, `Assets/settings-default.json`, `~/.config/noctalia/settings.json`, and `~/.config/niri/config.kdl`
- reloads `niri`
- restarts the local `qs -c noctalia-shell` instance

## Update

Run this inside the cloned repository:

```bash
./update.sh
```

It performs a `git pull --ff-only` and reruns `install.sh`.

## Remove

```bash
./remove.sh
```

It removes the installed payload and reverts the managed patches.

## Input Permissions

The detector needs access to the real mouse event devices in `/dev/input/event*`.

If shake detection does not trigger:

1. check ACLs on the mouse event devices
2. relogin after making permission changes
3. optionally install the example rule from [`extras/udev/90-noctalia-shake-cursor.rules`](extras/udev/90-noctalia-shake-cursor.rules)

Example:

```bash
sudo cp extras/udev/90-noctalia-shake-cursor.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger
```

## Files in This Repo

- `payload/ShakeCursorService.qml`: Noctalia service
- `payload/shake-cursor-detector.py`: shake detector helper
- `tools/manage.py`: idempotent installer/remover
- `install.sh`: install wrapper
- `remove.sh`: remove wrapper
- `update.sh`: update wrapper

## License

MIT
