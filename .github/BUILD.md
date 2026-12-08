# Building Hue Tray for Linux

The GitHub Actions workflow packages Python, PyQt6, phue and swayidle into a single executable using PyInstaller. End users do not need pip or a virtual environment. This is not a fully static binary: compatible Linux system libraries, KDE Plasma on Wayland, and a reachable Hue Bridge are still required. The build targets x86-64 Ubuntu 24.04 or compatible newer systems; older distributions and ARM are not guaranteed.

## Repository setup

Copy the supplied `hue_tray_settings.py` and `.github/workflows/build.yml` into the repository at those exact paths. The supplied Python script changes idle callbacks to write the marker using the shell rather than invoking the frozen executable as Python, and looks for bundled swayidle before falling back to PATH. Other application logic is retained.

Commit the files and push them. In GitHub, open Actions → Build Linux executable → Run workflow to produce a downloadable artifact. To publish a release automatically, create and push a version tag:

```bash
git add hue_tray_settings.py .github/workflows/build.yml BUILD.md
git commit -m "Add standalone Linux build"
git push
git tag v1.0.0
git push origin v1.0.0
```

The executable, checksum and swayidle copyright notice will appear under Releases. Use a new tag for each release. Actions must be enabled and repository policy must permit release writes. Before distributing, review and include all applicable license notices and source obligations, especially PyQt6/Qt and bundled libraries; the supplied swayidle notice alone is not a full compliance package.

## Local build (Ubuntu 24.04 x86-64)

```bash
sudo apt update
sudo apt install python3-venv swayidle libegl1 libgl1 libxkbcommon0 libdbus-1-3 libxcb-cursor0
python3 -m venv .venv
source .venv/bin/activate
pip install pyinstaller PyQt6 phue
pyinstaller --clean --noconfirm --onefile --name hue-tray-linux-x86_64 --collect-all PyQt6 --hidden-import phue --add-binary "$(command -v swayidle):bin" hue_tray_settings.py
```

Output: `dist/hue-tray-linux-x86_64`.

## Installation for users

Download the executable and SHA256SUMS from Releases to the same directory, then run:

```bash
sha256sum -c SHA256SUMS
install -Dm755 hue-tray-linux-x86_64 ~/.local/bin/hue-tray
~/.local/bin/hue-tray
```

Connect to the Hue Bridge in Settings. Close the popup to keep automatic dimming running; choose Quit to stop it.

## Start automatically at KDE login

In System Settings → Autostart, add the installed executable, or run:

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/hue-tray.desktop <<DESKTOP
[Desktop Entry]
Type=Application
Name=Hue Tray
Exec="$HOME/.local/bin/hue-tray"
Terminal=false
DESKTOP
```

The application starts after login, not before the graphical session exists. Existing configuration under `~/.config/hue-tray` is retained.

## Release testing

Test on a clean KDE Wayland machine without Python packages or swayidle installed. Verify the tray, bridge connection, manual brightness, idle dimming while hidden, 0% dimming, 1.5-second restoration, editor integration and autostart. Check `~/.config/hue-tray/swayidle.log` for errors. One-file builds extract to a temporary directory; a noexec temporary filesystem may prevent launch. System library compatibility and desktop launcher behavior must be tested on each supported distribution.

The workflow is a starting point, not a tested release. Dependency versions are not pinned; pin and audit them before production distribution. For PyInstaller runtime details see https://pyinstaller.org/en/stable/runtime-information.html and https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html.
