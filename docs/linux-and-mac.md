# Linux and macOS

These versions share all of the calibration with the Windows version. What differs is how they find the monitor, show patterns and
load the curve. That part has been tried on Linux and Mac machines without a CRT, and **not with a real one yet**. Please
[report how it goes](https://github.com/jps60/EasyDAS/issues).

## Linux

- 64-bit Intel or AMD, glibc 2.35 or newer (Ubuntu 22.04, Debian 12, Fedora 36, Mint 21 or later).
- **An X11 (Xorg) session.** Wayland does not let programs set the video card's curves. The program says so and does not start a
  calibration there.
- Permission to use the colorimeter: `sudo cp 55-Argyll.rules /etc/udev/rules.d/` (the file is in the download), then restart.
- Permission to use the serial port: `sudo usermod -aG dialout $USER` (on Arch: `uucp`), then log out and in.
- The video mode is changed with `xrandr`. If it is missing, you are asked to do it yourself.

## macOS

- Two downloads: Apple silicon (built for macOS 11 or later, tried on 26) and Intel (built for macOS 10.13 or later, tried on 15).
- It is not signed by Apple. The first time, open it, then go to System Settings, Privacy & Security, "Open Anyway".
- macOS does not say whether Night Shift, True Tone or HDR are on. Turn them off for the CRT.
- macOS does not pass on whether a monitor is analog. If yours is not recognised, choose it and its model on the Connect page.
- The command line is inside the program: `/Applications/EasyDAS.app/Contents/MacOS/EasyDAS info`.

## Building

`bash tools/build_unix.sh` with the arguments that `.github/workflows/build.yml` uses. ArgyllCMS 3.5.0 is downloaded and checked.
