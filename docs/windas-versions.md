# Adding Sony's other procedures

EasyDAS does white balance with its own data. **Nobody needs WinDAS for that.** But WinDAS also has procedures for geometry, focus,
landing and convergence. If you have a copy, add it under Advanced, "Sony's other procedures", or with `easydas import WINDAS.zip`. You
then find them in the list of procedures, and do them by hand with on-screen controls. Steps for the factory preset, the failure log,
the serial number and polarity are not implemented: procedures that have them refuse to start. Each file must match the SHA-256 in
`easydas/manifest.txt`, and is checked again at every start. WinDAS itself is never run.

## Which WinDAS works

**WinDAS 11.690.126, of 1 November 2002.** It is the only release that EasyDAS accepts, and the only one we could find in
circulation (searched December 2026).

Sony keeps its own list of releases in `windas.rls`. It has 27 entries, from October 2000 to 11.690.126. We
found none of the earlier 26 for download, and no sign of a later one. That does not prove there are none: a copy from
a service center could be different. EasyDAS reads the number from that file and names it if it refuses a copy.

## Copies that were compared

Each file that EasyDAS reads was compared by SHA-256.

| Copy | Files that match | |
|---|---|---|
| archive.org, `trinitron-windas` / `windas.zip` | 787 of 787 | installed, with patched `windas.exe` |
| archive.org, `sony-das-original` / `DASX.zip` | 787 of 787 | the same, plus the DOS programs |
| haste.4saken.org / `WinDAS.zip` (gone; archived in 2015) | 787 of 787 | Sony's own installer, not patched |
| oldcomputer.info / `wdas.7z` | 787 of 787 | installed, patched |
| MediaFire, "windas (XP ONLY) - Copy.zip", from Blur Busters | 787 of 787 | installed, patched, without the original exe |

So "the newer version" on some sites is not newer: only the packaging differs.

## What does differ: windas.exe

| | SHA-256 starts with | |
|---|---|---|
| Sony's | `ed95aef64492e49e` | asks for a dongle; what WinDAS-Decomp rebuilds |
| Patched | `3508b405b43c857a` | 103 bytes changed by hobbyists, to run without the dongle |

EasyDAS neither runs nor checks `windas.exe`, so both are fine.

## What does not work

- **SonyDAS**, the older DOS program. EasyDAS has its own data for the white balance of those monitors, and does not read its files.
- **Sony's installer itself.** Run it or unpack it with 7-Zip first, then choose the folder that contains `mdlsel.ins`.
- **Edited or damaged copies.** Files that differ are left out, because their values would be written to a monitor.

## If a different release turns up

Do not add its hashes to `manifest.txt` just like that. Compare the `.mdl`, `.chs`, `.bus`, `.ec2`, `.std` and `.prc` files with
11.690.126 first: a changed register address or limit matters more than a changed text.
