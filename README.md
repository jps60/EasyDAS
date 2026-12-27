![EasyDAS: service calibration for Sony CRTs, done by a colorimeter](assets/banner.png)

# EasyDAS

Service calibration for Sony-chassis CRT monitors, driven by a colorimeter.

## ⬇ Download

> **These downloads are still beta 2, which needs your own copy of Sony's WinDAS.** This page already describes the next version, which
> brings its own data. Until it is released, you can only get it by running it from the source.

| | | |
|---|---|---|
| **[Windows](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS.zip)** | Windows 10 or 11 | used on a real CRT, on Windows 10 |
| **[macOS, Apple silicon](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS-macOS-Apple-silicon.zip)** | macOS 11 or later | new, never used with a real CRT yet |
| **[macOS, Intel](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS-macOS-Intel.zip)** | macOS 10.13 or later | new, never used with a real CRT yet |
| **[Linux](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS-linux.tar.gz)** | 64-bit Intel or AMD, X11 session | new, never used with a real CRT yet |

Unpack it, and read READ ME FIRST. For the last three, see also [Linux and macOS](docs/linux-and-mac.md).

It does the white balance that a service center did with Sony's WinDAS, and nothing else is needed for it: the data for about
390 models is inside. It shows a pattern, measures, moves the monitor's registers and repeats until the target is met.

![The Finish page: white, brightness and black of each preset, and how closely the grays follow sRGB](assets/finished.png)

*The readings in these pictures are from a real run on an HP P1130.*

The protocol was worked out by [WinDAS-Decomp](https://github.com/Shank-Mods/WinDAS-Decomp) and
[SonyDAS-Decomp](https://github.com/Shank-Mods/SonyDAS-Decomp). EasyDAS contains no files, texts or program code of Sony's:
[where its data comes from](docs/own-data.md).

> **This is a beta.** Beta 2 was run from start to end on one monitor, an HP P1130 (CR1 chassis), with Sony's files. Since then the
> program has its own data and recipes. Those were compared with Sony's for every model and run on simulated monitors. On the real P1130, reading, backup and
> restore were tried with them, but **no calibration yet**. It makes a full backup first and offers to put it back if anything goes wrong, but wrong values can still leave
> a monitor badly misadjusted.
> Use it at your own risk, keep the backups, and please [report how it went](../../issues).

> **Danger:** a CRT holds lethal voltage inside, also when it is unplugged. On some models the service connector can only be
> reached by taking a cover off. If you have never worked on a CRT, ask somebody who has.

## What you need

- Windows, macOS or Linux. The Windows version is the one that was tested. ArgyllCMS's `spotread` is inside.
- A USB to TTL serial adapter wired to the monitor's 4-pin service connector: TXD to RXD, RXD to TXD, GND to GND.
  Leave 5V unconnected. Never use an RS-232 (9-pin) cable. An Arduino Uno, Nano or Mega works too: tie RESET to GND
  and connect pin 0 to RXD and pin 1 to TXD.
- A colorimeter. Anything [ArgyllCMS](https://www.argyllcms.com/) supports works. Some, such as the DTP94,
  need ArgyllCMS's USB driver.

`EasyDAS.exe` is not signed, so Windows warns about it the first time: compare the SHA-256 of the zip with the one on the
[release page](../../releases/latest), then choose "More info", "Run anyway". Or build it with `tools\build_exe.ps1` (needs Python 3.12), or
run it from source: `python -m pip install -e .`,
then `python -m easydas` in place of `easydas`.

To [adjust by hand](#any-other-crt-by-hand) you need only the colorimeter.

## Use

`easydas` opens the window, which leads through connecting, warming up, checking the picture and white balance. It can also show test screens on the CRT.

| Connect | Set the black level by eye | The rest is automatic |
|---|---|---|
| [![The Connect page: monitor, service cable and colorimeter](assets/connect.png)](assets/connect.png) | [![Three examples: too dark, just right, too bright](assets/black-level.png)](assets/black-level.png) | [![The program adjusting 6500K white, with target and reading](assets/running.png)](assets/running.png) |

The same things from the command line:

```
easydas info                          monitors, ports and colorimeters
easydas demo                          calibrate a simulated monitor
easydas measure                       one colorimeter reading
easydas probe --port COM5             see if the monitor answers
easydas dump                          save all monitor memory
easydas procedures                    what can be run
easydas show CR1-1                    the steps, and what each one adjusts
easydas calibrate                     the model's white balance, or name a procedure
easydas calibrate --unattended        the same without questions: the colorimeter is on the screen already
easydas restore BACKUP.json
```

The model is recognised from what the monitor tells the PC, if its name is enough. Otherwise choose it on the Connect page, or with
`--model GDM-FW900`. Every command that talks to the monitor takes `--port`. Without it, the only port is used; if there are several you
have to choose. With several CRTs, `--monitor` tells which one. `--port auto` looks for the monitor by sending a few bytes to every serial device.

White balance runs on the CRT itself and needs only the keyboard, so the CRT can be the only screen:

1. Instructions. Enter.
2. Ten dark squares: Up and Down until 7 or more can be seen on a black background. Enter. (H shows the examples again.)
3. A circle: put the colorimeter on it. Enter.
4. The rest is automatic. A chime tells when it is done.

Esc takes the pattern away and brings the program back at any time, with the run paused. Pressed four times, it stops and
puts the old settings back.

With several monitors, choose yours on the Connect page. "Show me" puts a message on it. The program stops if the service
cable turns out to be in a different one.

### Any other CRT: by hand

"Adjust by hand" works with any color CRT that has its own color controls, without a service cable. The colorimeter
looks at the screen, and the program says in big words what to do: "a little more blue". It goes back and forth between a bright and a
dark picture until both are right. This PC can show the pictures, or the monitor itself or a console can. The names of the controls are
filled in for the Ikegami HTM-1550R and HTM-2050R and the Sony PVM-2030 and PVM-2530. It has been tested with simulated monitors only.

Backups go to `~/EasyDAS/backups`, and logs of the window to `~/EasyDAS/logs`.

## What is automatic

| Adjustment | |
|---|---|
| White balance of every preset, and sRGB if the monitor has it | automatic |
| Black level (G2) | you, roughly, by eye; then fine-tuned with the colorimeter. On the oldest chassis by eye only |
| Geometry, focus, landing, convergence | not included. Someone with a copy of WinDAS can [add its procedures](docs/windas-versions.md) and do them by hand |

An aged tube may no longer reach the full brightness that is asked for, because the monitor limits its current. The program
does not push against that limit. It aims for the highest steady brightness below it, gets the color right there, and says so
at the end.

If a target is unclear or cannot be reached otherwise, the registers go back to where they were and you are asked.

### Where it departs from Sony's white balance

- Sony resets the monitor's corrections for tube age *after* adjusting everything with them in place. On a tube that is not
  new this spoils the result: black glows blue. Here they are reset before anything is measured.
- Sony never measures how bright dark gray is. Here G2 is tuned until gray level 38 gives 0.37% of white's light, as long as
  black stays black. **That number comes from one monitor and one person:** it is what an HP P1130 gave at the black its
  owner liked best in a side-by-side comparison. It has not been tried on other tubes yet. If yours ends up too dark or too
  bright, please report it. No other setting from that monitor is in the program; everything else is measured on yours.
- With a black that is really off, a CRT is too dark just above black, and no register changes that. So the last step
  measures the grays and makes a curve for the video card, one per color, that follows sRGB (or gamma 2.2 or 2.4, under
  Advanced). It is loaded at login and can be switched off on the Finish page, under Advanced, or with `easydas curve off`.
  It works only on this PC: a console on the same monitor shows darker shadows.
- The monitor is left on 6500K, with full contrast and brightness in the middle, because the curve is made for that.
- Sony's procedure sets that current limit itself: a little above what the tube draws at 9300K white. EasyDAS does the same,
  so the limit can move by a few steps. A backup holds the old values. On one old chassis, N2, Sony's leaves the limits wide open
  at the end. Here they end at the measured value, or at the old one if that was higher.
- Sony's reset erases the sizes and positions you saved for each resolution. Here they are put back.
- Every preset is measured again at the end. If white, black or the shadows are wrong, the program says so.

## Safety

- Only the serial port that you choose is used. ArgyllCMS would by itself send something to every USB serial device, looking for
  instruments. That is turned off. If your colorimeter is on a serial port, as the Klein K-10 is, use the command line with
  `--option serial=COM7`.
- The monitor is read-only until a full register backup is on disk.
- If the program crashes or is cut off, the next start says so, leaves a report in `~/EasyDAS/logs`, and offers the old
  settings if the monitor was left half changed.
- A procedure is checked from start to end before anything is written.
- A setting that shares storage with others is only written if reading them back succeeded. The original
  writes stale data in that case.
- Procedures save to the monitor's memory themselves. If one stops part way you are offered the old settings back.
  They are then saved for good and compared with the backup. If the program or the PC dies in the middle, it offers
  that at the next start.
- On Windows, while measuring or showing test screens, changed AMD color settings are held at neutral and put back afterwards. It
  does not start while Windows Night light, a color filter, HDR or a program such as f.lux is active. The settings of
  Nvidia and Intel drivers cannot be read: you are asked to check them.

## Which monitors

CRTs that Sony built, also under other names (Dell, HP, IBM, SGI, Sun, Compaq, Nokia and more). `easydas models` lists them.

| Chassis | Examples | |
|---|---|---|
| CR1 | HP P1130, CPD-G520 | run on a real HP P1130 with beta 2. With the new data only backup and restore were, yet |
| CR1, other variants | GDM-F520, GDM-C520, CPD-G420 | not tried yet, closely related |
| CRV, G1, G1W, N3, N3P, 19N3P | GDM-FW900, CPD-G500, Dell P992, GDM-F500, GDM-F400 | not tried yet |
| D1, D98, D99, F99, V3, VC, 19VC | CPD-G200, CPD-G400, CPD-E440, CPD-200GS | not tried yet |
| N1, S1, X1, X2, N2, N2H, X2R, X2F, V2, 24W1, D1P, D1E and others, from before about 1998 | GDM-17SE2T, GDM-20SE2T, GDM-W900, CPD-200SF, CPD-220GS, HP A4331 | not tried yet. The black level is set by eye, and there is no final check and no shadow curve |

With a monitor of the last row, EasyDAS first asks it for the limits of every setting that will be adjusted, and stops if one does not
exist. The CPD-110GS, CPD-210GS, CPD-E100, HMD-A and HMD-V are not supported: they are connected in another way or need more than is
implemented. Flat screens are not supported either.

## AI assistants

An assistant such as Claude can look at the monitor's settings, measure, and help to find out what is wrong, over MCP or the
command line. It can only change something while you allow it under Advanced. See [docs/ai.md](docs/ai.md).

## Adding a colorimeter

See [docs/colorimeter-modules.md](docs/colorimeter-modules.md).

## Support

If this saved your CRT: [buy me a coffee](https://buymeacoffee.com/swiftfingers).

## License

[MIT](LICENSE), except for the parts below.

## Third-party parts

- Sony's files are not part of this project, and are not needed. `easydas/manifest.txt` only lists the names and fingerprints of
  those that can be added. Sony, Trinitron and the model names are trademarks of their owners, who have nothing to do with EasyDAS.
- `spotread` is from ArgyllCMS, by Graeme Gill, under the AGPL 3 beside it: version 2.1.2 on Windows
  (`easydas/argyll/spotread.exe`), 3.5.0 on Linux and macOS (downloaded when those are built). It runs as a
  separate program. Whoever passes the exe on must also offer its source: see [docs/releasing.md](docs/releasing.md).

## Tests

`python -m pip install -e .[dev]`, then `python -m pytest`.
