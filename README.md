# Hue Control — KDE tray application

A Python system-tray application for controlling Philips Hue lights on KDE Plasma (Wayland). It automatically dims selected lights when mouse and keyboard activity stops and restores their configured brightness when activity resumes.

## Features

- KDE system tray icon for opening and hiding the control window.
- Individual bulb power controls, brightness sliders (1–100%) and Auto dim checkboxes.
- Global automatic dimming switch.
- Configurable idle timeout, minimum brightness (0–100%) and dimming fade duration.
- Fixed 1.5-second brightness restoration, independent of the dimming fade duration.
- A minimum brightness of 0% switches eligible lights off; activity switches them back on.
- Collapsible Individual Bulbs and Dimming Settings sections, with saved expansion state.
- Settings cogwheel for Hue Bridge connection and configuration file shortcuts.
- Persistent preferences and automatic reconnection to a saved bridge at startup.

## Screenshots

![Top Bar icon](img/top_bar.png)

![Minimal size](img/minimum_size.png)

![Max size](img/max_size.png)

![Settings Window](img/settings.png)

## Requirements

- Linux with KDE Plasma and an active Wayland desktop session.
- Python 3 with virtual environment support and pip.
- `PyQt6` and `phue` Python packages.
- `swayidle`, with idle notification support provided by the Wayland compositor.
- A Philips Hue Bridge and reachable Hue lights on your local network.
- For configuration editor shortcuts: `xdg-mime` and either `gtk-launch` or KDE's `kioclient` launcher.

## Installation

Install the system dependencies using your distribution's package manager. Examples (package availability can vary by distribution release):

```bash
# Arch Linux / EndeavourOS
sudo pacman -S python python-pip swayidle xdg-utils

# Debian / Ubuntu / KDE neon
sudo apt install python3 python3-venv python3-pip swayidle xdg-utils

# Fedora
sudo dnf install python3 python3-pip swayidle xdg-utils
```

Save `hue_tray_settings.py` in a permanent directory. The following examples assume `~/.local/share/hue-tray/` and that your terminal is currently in the directory containing the downloaded script:

```bash
mkdir -p ~/.local/share/hue-tray
cp hue_tray_settings.py ~/.local/share/hue-tray/
cd ~/.local/share/hue-tray
python3 -m venv .venv
.venv/bin/python -m pip install PyQt6 phue
```

Launch the application:

```bash
~/.local/share/hue-tray/.venv/bin/python ~/.local/share/hue-tray/hue_tray_settings.py
```

## First-time configuration

1. Open Hue Control using its system tray icon. The window also opens automatically on startup.
2. Click the settings cogwheel next to the title.
3. Enter the local IP address of your Hue Bridge.
4. Press the physical link button on the bridge if authorization is required, then click **Connect**.
5. Close the settings dialog once connected.
6. Enable **Automatic dimming** globally and **Auto dim** for each bulb you want controlled.
7. Set each bulb's normal brightness using its slider.
8. Configure the idle timeout, minimum brightness and fade duration under **Dimming Settings**.

The bridge IP and preferences are saved automatically. Subsequent launches attempt to reconnect to the saved bridge.

## Dimming settings

| Setting | Default | Range / behavior |
| --- | --- | --- |
| Automatic dimming | Enabled | Global enable/disable |
| Dim after | 60 seconds | 5–3600 seconds |
| Minimum brightness | 20% | 0–100%; 0% turns lights off |
| Fade duration | 2 seconds | 0–3600 seconds; 0 is immediate |
| Restore duration | 1.5 seconds | Fixed in the script |
| Individual brightness | Saved or current bulb brightness | 1–100% |

Only selected bulbs that are on when idle dimming begins are dimmed. Bulbs tracked as automatically dimmed are restored to their configured slider brightness on activity. Manual power controls remain available.

## Keep running in the background

Close the Hue Control window using its **X** button, or hide it using the tray icon. This hides the window without quitting the application. The Python event loop and idle monitor remain running. Click the tray icon to reopen the window.

Do not click **Quit** unless you want to stop automatic dimming. Quitting stops the idle monitor and attempts to restore dimmed bulbs.

If starting manually from a terminal and you want to close that terminal afterward, launch with `nohup`:

```bash
mkdir -p ~/.config/hue-tray
nohup ~/.local/share/hue-tray/.venv/bin/python \
  ~/.local/share/hue-tray/hue_tray_settings.py \
  > ~/.config/hue-tray/application.log 2>&1 < /dev/null &
disown
```

`disown` is supported by shells such as Bash and Zsh. The KDE autostart method below avoids needing a terminal at all. Use only one launch method at a time; the script does not enforce a single running instance.

## Start automatically when the PC is turned on

Because this application requires the KDE Wayland session and system tray, it should start **after desktop login**, not as a root service before login. If automatic login is enabled, this happens automatically after boot.

### Option 1: KDE System Settings

1. Open **System Settings** and search for **Autostart**.
2. Add a login script (or an application entry if you have the [build binary](https://github.com/dovry/kde-hue-control/releases) saved).
3. For a login script, create the launcher below and select it in Autostart:

```bash
cat > ~/.local/share/hue-tray/start-hue-tray.sh <<'SH'
#!/bin/sh
exec "$HOME/.local/share/hue-tray/.venv/bin/python" "$HOME/.local/share/hue-tray/hue_tray_settings.py"
SH
chmod +x ~/.local/share/hue-tray/start-hue-tray.sh
```

4. Log out and back in to test the entry.

### Option 2: Create a desktop autostart entry

Alternatively, run the following in a terminal. The shell expands `$HOME` when writing the file, ensuring the desktop entry contains absolute paths.

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/hue-tray.desktop <<EOF_DESKTOP
[Desktop Entry]
Type=Application
Name=Hue Control
Comment=Automatically dim Philips Hue lights when idle
Exec="$HOME/.local/share/hue-tray/.venv/bin/python" "$HOME/.local/share/hue-tray/hue_tray_settings.py"
Icon=preferences-system
Terminal=false
OnlyShowIn=KDE;
EOF_DESKTOP
```

Use either option, not both. To disable automatic startup, remove the entry through KDE Autostart or delete `~/.config/autostart/hue-tray.desktop` if using Option 2.

**Startup behavior:** the current script opens its main window after approximately two seconds and attempts to reconnect after approximately 2.6 seconds. Close the window to leave it running in the tray. There is no silent-start command-line option in this version.

## Configuration and logs

| File | Purpose |
| --- | --- |
| `~/.config/hue-tray/settings.json` | Bridge IP, dimming settings, individual bulb preferences and collapsed section states |
| `~/.python_hue` | Bridge authorization credentials used by `phue` under its default configuration |
| `~/.config/hue-tray/idle-state` | Temporary idle/active marker managed by the application |
| `~/.config/hue-tray/swayidle.log` | Idle monitor diagnostic log |
| `~/.config/hue-tray/application.log` | Application output if launched using the `nohup` example |

The application also creates isolated `swayidle-home` and `swayidle-xdg` directories under its configuration directory to avoid loading personal swayidle settings.

The settings dialog provides **Open location** and **Open in editor** for the settings JSON, bridge authorization file and swayidle log. The editor action uses the desktop's default `text/plain` association. Quit the application before manually modifying settings, then restart it to load the changes. Do not share `.python_hue` publicly, since it may contain bridge credentials.

## How it works

`PyQt6` provides the GUI, system tray and timers. `phue` communicates with the Hue Bridge over the local network. The application starts a `swayidle` subprocess to detect desktop inactivity. Idle and resume callbacks invoke a short-lived helper mode of the Python script, which writes `idle` or `active` into the marker file. A Qt timer checks the marker approximately every 350 milliseconds and sends the appropriate Hue commands. Native Hue transitions perform the dimming and restoration.

## Troubleshooting

**No tray icon:** Check that KDE's System Tray widget is enabled and that Hue Control is not hidden in the tray overflow menu.

**No connection to the bridge:** Verify its IP address, local network connectivity and authorization. Press the bridge link button and reconnect if necessary.

**No automatic dimming:** Verify the Wayland session (`echo "$XDG_SESSION_TYPE"`), check that `command -v swayidle` returns a path, and ensure both global and individual Auto dim controls are enabled. Inspect the idle monitor log:

```bash
tail -n 50 ~/.config/hue-tray/swayidle.log
```

**Dimming stops after closing the window:** Make sure you used the window close button rather than Quit. Check that the main application and idle monitor remain running:

```bash
pgrep -af hue_tray_settings.py
pgrep -a swayidle
```

**Changing the idle timeout has no effect:** The current implementation can retain an already-running swayidle process when the timeout changes. Disable and re-enable automatic dimming, or restart Hue Control, to apply the new timeout.

**Autostart fails:** Run the same absolute Python and script paths manually from a terminal in KDE, check that the virtual environment exists, and ensure the autostart entry is enabled. Do not use `sudo` to launch the GUI.

**Wrong editor opens:** Check the default plain-text application with `xdg-mime query default text/plain` and adjust KDE's file associations if necessary.

## Known limitations

- Designed for KDE Wayland; other desktops and X11 are not verified.
- The GUI opens on startup; automatic hidden startup is not implemented.
- The monitor reports an unexpected swayidle exit but does not automatically restart it.
- Bridge connection and native transitions depend on network availability and device support. A failed startup connection may require manual reconnection.
- This README describes `hue_tray_settings.py`. Installation and autostart commands are suggested deployment instructions, not features tested on a live KDE/Hue system for this documentation.
