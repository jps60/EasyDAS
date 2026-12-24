![EasyDAS: service calibration for Sony CRTs, done by a colorimeter](assets/banner.png)

# EasyDAS

Service calibration for Sony-chassis CRT monitors, driven by a colorimeter.

## ⬇ Download

| | | |
|---|---|---|
| **[Windows](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS.zip)** | Windows 10 or 11 | used on a real CRT, on Windows 10 |
| **[macOS, Apple silicon](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS-macOS-Apple-silicon.zip)** | macOS 11 or later | new, never used with a real CRT yet |
| **[macOS, Intel](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS-macOS-Intel.zip)** | macOS 10.13 or later | new, never used with a real CRT yet |
| **[Linux](https://github.com/jps60/EasyDAS/releases/latest/download/EasyDAS-linux.tar.gz)** | 64-bit Intel or AMD, X11 session | new, never used with a real CRT yet |

Unpack it, and read READ ME FIRST. For the last three, see also [Linux and macOS](docs/linux-and-mac.md).

It runs the adjustment procedures that shipped with Sony's original WinDAS (2002). Where a step says
"adjust these registers until x, y and Y read this", it does that itself: it shows the pattern, measures,
moves the registers and repeats until the target is met.

![The Finish page: white, brightness and black of each preset, and how closely the grays follow sRGB](assets/finished.png)

*The readings in these pictures are from a real run on an HP P1130.*

Protocol and file formats come from [WinDAS-Decomp](https://github.com/Shank-Mods/WinDAS-Decomp).

> **This is a beta.** It has been run from start to end on one monitor, an HP P1130 (CR1 chassis). The other models use their
> own Sony procedures, which load and pass all checks, but nobody has run them with this program yet. It makes a full backup
> first and offers to put it back if anything goes wrong, but wrong values can still leave a monitor badly misadjusted.
> Use it at your own risk, keep the backups, and please [report how it went](../../issues).

> **Danger:** a CRT holds lethal voltage inside, also when it is unplugged. On some models the service connector can only be
> reached by taking a cover off. If you have never worked on a CRT, ask somebody who has.

## What you need

- Windows, macOS or Linux. The Windows version is the one that was tested. ArgyllCMS's `spotread` is inside.
- Your own copy of Sony's WinDAS, as a folder or a .zip (release 11.690.126, see [which WinDAS works](docs/windas-versions.md)).
  The chassis data and procedures come from it. It is not included, because it belongs to Sony. It is never run.
- A USB to TTL serial adapter wired to the monitor's 4-pin service connector: TXD to RXD, RXD to TXD, GND to GND.
  Leave 5V unconnected. Never use an RS-232 (9-pin) cable. An Arduino Uno, Nano or Mega works too: tie RESET to GND
  and connect pin 0 to RXD and pin 1 to TXD.
- A colorimeter. Anything [ArgyllCMS](https://www.argyllcms.com/) supports works. Some, such as the DTP94,
  need ArgyllCMS's USB driver.

`EasyDAS.exe` is not signed, so Windows warns about it the first time: compare the SHA-256 of the zip with the one on the
[release page](../../releases/latest), then choose "More info", "Run anyway". Or build it with `tools\build_exe.ps1` (needs Python 3.12), or
run it from source: `python -m pip install -e .`,
then `python -m easydas` in place of `easydas`.

## Use

`easydas` opens the window, which leads through connecting, warming up, checking the picture and white balance. It can also show test screens on the CRT.

| Connect | Set the black level by eye | The rest is automatic |
|---|---|---|
| [![The Connect page: monitor, service cable and colorimeter](assets/connect.png)](assets/connect.png) | [![Three examples: too dark, just right, too bright](assets/black-level.png)](assets/black-level.png) | [![The program adjusting 6500K white, with target and reading](assets/running.png)](assets/running.png) |

The same things from the command line:

```
easydas import WINDAS.zip             take the chassis data from your copy of WinDAS (once)
easydas info                          monitors, ports and colorimeters
easydas demo                          calibrate a simulated monitor
easydas measure                       one colorimeter reading
easydas probe --port COM5             see if the monitor answers
easydas dump                          save all monitor memory
easydas procedures                    what can be run
easydas show cr1_wb                   the steps, and which are automatic
easydas calibrate                     the model's white balance, or name a procedure
easydas calibrate --unattended        the same without questions: the colorimeter is on the screen already
easydas restore BACKUP.json
```

Every command that talks to the monitor takes `--port`. Without it, the only port is used; if there are several you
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

Backups go to `~/EasyDAS/backups`, and logs of the window to `~/EasyDAS/logs`.

## What is automatic

| Adjustment | |
|---|---|
| White balance, drive, background, luminance: any step with x, y or Y targets | automatic |
| G2 (black level) | you, roughly, by eye; then fine-tuned with the colorimeter |
| Screen size, warm-up, geometry, focus, landing, convergence | you, with on-screen controls |
| Factory preset, failure log, serial number and polarity steps | not implemented. Such procedures refuse to start |

An aged tube may no longer reach the full brightness Sony asks for, because the monitor limits its current. The program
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
- Sony's procedure sets that current limit itself: a little above what the tube draws at 9300K white. That is left as Sony
  has it, so the limit can move by a few steps. A backup holds the old values.
- Sony's reset erases the sizes and positions you saved for each resolution. Here they are put back.
- Every preset is measured again at the end. If white, black or the shadows are wrong, the program says so.

## Safety

- Only the serial port that you choose is used. ArgyllCMS would by itself send something to every USB serial device, looking for
  instruments. That is turned off. If your colorimeter is on a serial port, as the Klein K-10 is, use the command line with
  `--option serial=COM7`.
- Each imported WinDAS file must match the SHA-256 in `easydas/manifest.txt`, and is checked again at every start.
  Damaged or edited files are refused. `--data FOLDER` skips this check, for development.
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

CRTs that Sony built, also under other names (Dell, HP, IBM, SGI, Sun, Compaq, Nokia and more), if WinDAS knows them.

| Chassis | Examples | |
|---|---|---|
| CR1, procedure `cr1_wb` | HP P1130, CPD-G520 | **run on a real HP P1130** |
| CR1, other procedures | GDM-F520, GDM-C520, CPD-G420 | not tried yet, closely related |
| CRV, G1, G1W, N3, N3P, 19N3P | GDM-FW900, CPD-G500, Dell P992, GDM-F500, GDM-F400 | not tried yet |
| D1, D98, D99, F99, V3, VC, 19VC | CPD-G200, CPD-G400, CPD-E440, CPD-200GS | not tried yet. No shadow curve: these lack the settings for it |

Sony's flat screens are in WinDAS too. They are refused.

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

- Sony's files are not part of this project. `easydas/manifest.txt` only lists their names and fingerprints.
- `spotread` is from ArgyllCMS, by Graeme Gill, under the AGPL 3 beside it: version 2.1.2 on Windows
  (`easydas/argyll/spotread.exe`), 3.5.0 on Linux and macOS (downloaded when those are built). It runs as a
  separate program. Whoever passes the exe on must also offer its source: see [docs/releasing.md](docs/releasing.md).

## Tests

`python -m pip install -e .[dev]`, then `python -m pytest`.
