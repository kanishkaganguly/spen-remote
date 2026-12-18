<p align="center">
  <img src="assets/logo.png" alt="spen-remote logo" width="160" />
</p>

<h1 align="center">spen-remote</h1>

<p align="center">
  Turn your <strong>Samsung Galaxy S26 Ultra + S-Pen</strong> (or any S-Pen device) into a low-latency wireless Linux graphics tablet over local WiFi — with <strong>zero external Python dependencies</strong> and <strong>no Android app install required</strong>.
</p>

<p align="center">
  <a href="https://github.com/kanishkaganguly/spen-remote/releases/latest"><img src="https://img.shields.io/github/v/release/kanishkaganguly/spen-remote?style=flat-square&color=2dd4bf" alt="Latest Release" /></a>
  <img src="https://img.shields.io/badge/python-3.8%2B%20stdlib%20only-818cf8?style=flat-square" alt="Python 3.8+ stdlib only" />
  <img src="https://img.shields.io/badge/platform-Linux%20uinput-1e293b?style=flat-square" alt="Linux uinput" />
</p>

Your Linux PC creates a virtual Wacom-compatible stylus & eraser directly via `/dev/uinput` (pure Python stdlib `ioctl`s) and serves a fullscreen OLED-dark web drawing pad (PWA) to your phone.

## Features

- **Zero Dependencies**: 100% Python 3 standard library (no `evdev`, no `websockets`, no virtualenvs).
- **Real Linux Pen Input (`/dev/uinput`)**: 4096-level pressure sensitivity, X/Y tilt, hover cursor tracking, barrel/side button, and dedicated `eraser` (`BTN_TOOL_RUBBER`) switching — works natively in Krita, Xournal++, GIMP, Inkscape, Blender, browsers, etc.
- **Full Hardware Polling Rate**: Uses the browser Pointer Events API with `getCoalescedEvents()` packed into 16-byte binary WebSocket frames (`TCP_NODELAY`, uncompressed).
- **Native Palm Rejection**: Only `pointerType === 'pen'` draws on the canvas; resting your hand on the screen is ignored.
- **X11 Multi-Monitor & Writing Zone Mapping**: Automatically discovers your monitors (`xrandr`) and maps both `stylus` and `eraser` cleanly with `xinput` Coordinate Transformation Matrices. Includes a draggable **Writing Zone** (75% / 50% / 35%) for comfortable handwriting on large monitors, plus automatic aspect-ratio locking.
- **OLED Dark Mode + Express Key Rail**: Pure black canvas with optional faint dot grid & fading ink trail, collapsible left/right-handed Express Key rail (`Erase`, `Undo`, `Redo`, `Pan`, `Brush +/-`, `Monitor`), fullscreen + Wake Lock support, and PWA "Add to Home Screen".

## Install from GitHub Releases

Grab the latest artifacts from the [Releases](https://github.com/kanishkaganguly/spen-remote/releases) page:

- **Ubuntu / Linux Mint / Debian (`.deb` — auto-configures `/dev/uinput` permissions):**
  ```bash
  sudo apt install ./spen-remote_*_all.deb
  spen-remote
  ```
- **Any Linux distro (x86_64 or ARM64) — single portable file (`.pyz`):**
  ```bash
  chmod +x spen-remote.pyz
  ./spen-remote.pyz
  ```

## Run from Source

```bash
./spen-remote
```

1. Scan the QR code printed in your terminal with your phone (or open the printed `http://<pc-ip>:8765/` URL in Chrome / Samsung Internet).
2. Tap **Full** (or use browser menu → *Add to Home screen* for a true fullscreen app).
3. Hover and draw with your S-Pen!

## CLI Options

```bash
spen-remote --port 8765 --monitor DP-0        # Pick port & initial monitor
spen-remote --monitor HDMI-0 --scale 0.5      # Start in 50% writing zone
spen-remote --random-token                    # Require a one-time pairing token
spen-remote --no-qr                           # Skip terminal QR code
```

## Building & Publishing Releases

Build local release artifacts (`dist/spen-remote.pyz`, `dist/spen-remote_<version>_all.deb`, and `dist/SHA256SUMS.txt`):

```bash
python3 build.py
```

To publish a GitHub Release with the `.pyz` and `.deb` attached:
- **Manual via GitHub Actions:** Open **Actions → Release → Run workflow**, enter a tag (e.g. `v0.1.0`), and click **Run workflow**.
- **Or by pushing a tag:**
  ```bash
  git tag v0.1.0
  git push origin v0.1.0
  ```
- **Or manual upload:** Run `python3 build.py` locally and drag the files from `dist/` onto a new release in the GitHub UI.

## Samsung S-Pen Tip

If pressing the S-Pen side button while hovering opens Samsung's **Air Command** menu instead of right-clicking / erasing on Linux:
- Open **Settings → Advanced features → S Pen → Air Command** and toggle off **Open Air command with Pen button**.

## Troubleshooting

- **Can't connect from phone?** Make sure your phone and PC are on the same WiFi/LAN, and if a firewall (`ufw`) is enabled, allow port `8765/tcp`:
  ```bash
  sudo ufw allow 8765/tcp
  ```
- **Permission denied on `/dev/uinput`?** Install the `.deb` package (which adds `/etc/udev/rules.d/99-spen-remote.rules` automatically), or grant access manually:
  ```bash
  sudo setfacl -m u:$USER:rw /dev/uinput
  ```
