# Where the data comes from

Up to beta 2, EasyDAS read register addresses and procedures from a copy of Sony's WinDAS that each person had to find. Now it brings
its own data for white balance:

| File | What is in it |
|---|---|
| `easydas/data/chassis.json` | For each chassis: how a register is read and written over the service cable, its address and its limits |
| `easydas/data/models.json` | Model names, which chassis each one has, and for some the video mode to use |
| `easydas/data/recipes/` | For each chassis: what to show, what to measure, which registers to turn, and the target colors and light levels |

## How it was made

The aim was to take over facts, and nothing that Sony *wrote*. A fact is, for example, that a certain register of a chassis is the
gain of the red gun, or that its 9300K white should be x 0.283, y 0.298. The hardware needs these to be what they are.

1. A script read Sony's files and wrote the tables `chassis.json` and `models.json`: addresses, limits, command bytes and model names.
   Registers got new names, such as `gain.r` and `light.dim`. The list of models was sorted, and double entries were merged.
2. The same side wrote fact sheets of the white balance: what is shown, what is measured, the targets, and the order in which things
   happen. Screen texts, instructions, titles, comments and Sony's names for registers were left out. These sheets are not published.
3. Others designed a recipe format, wrote the program that runs it (`easydas/recipe.py`), and wrote the recipes from the sheets.
4. The recipes were run on a simulated monitor and compared with the sheets, step by step and register by register, in 30 chassis
   families. Another reviewer compared the whole package with Sony's files, and what still resembled them was changed.

Nearly all of this was done by AI models under the direction of a person. The ones that wrote the recipes were told not to open Sony's
files, and worked in sessions that had not read them. That was an instruction, not a technical barrier: the files were on the same PC. The
code for reading WinDAS files, which is older, was in reach too. The formats and the protocol were known from
[WinDAS-Decomp](https://github.com/Shank-Mods/WinDAS-Decomp) and [SonyDAS-Decomp](https://github.com/Shank-Mods/SonyDAS-Decomp).

So the names, texts, layout and code are EasyDAS's own, while what the recipes *do* is close to Sony's on purpose. No lawyer has looked
at it, and this page does not claim that one would agree.

## Where it differs from Sony's procedures on purpose

- The corrections for tube age are reset before anything is measured, not after everything is adjusted.
- Black level, the final check, and the curve for the video card work with the colorimeter. Sony's procedures leave them to the eye or out.
- On the N2 chassis the beam current limits do not stay wide open at the end.
- In a few procedures the same step had three copies, one for each gun, with different numbers in one of them. The recipes use one
  number: the one that two of the three copies have.
- On the Compaq P110, Sony works out 5000K from 6500K with fixed offsets. Here it is measured.
- Tests of the old settings, messages, picture size and warm-up are not part of the recipes.

## If something is wrong

A wrong address or limit is the worst mistake that this data can have. If a monitor behaves oddly, or if you have a service manual
that says something else, please [open an issue](https://github.com/jps60/EasyDAS/issues) with the model and the setting.

The recipe format is short: `easydas/data/recipes/VC.json` is a good one to start with, and `tests/test_recipe.py` shows each kind of
step. `python -m pytest tests/test_own.py` runs every recipe on simulated monitors.
