# Access for AI assistants

EasyDAS has a server for the [Model Context Protocol](https://modelcontextprotocol.io). It is part of `easydas.exe`, talks over
stdin and stdout, and opens no network connection. What the assistant reads does go to whoever runs that assistant.

## Set it up

1. In EasyDAS, go through the Connect page once: the assistant uses the monitor, model and port that you chose there.
2. Under Advanced, AI assistants, press "Copy the setup for an assistant", or run `easydas mcp --config`. Paste it into the
   MCP settings of your assistant. For Claude Code: `claude mcp add easydas -- C:\path\to\easydas.exe mcp`.
3. Ask it something, for example "Is my CRT still calibrated?"

## What it may do is up to you

| Under Advanced | It can |
|---|---|
| Only look (the default) | read settings, show patterns, measure |
| Try changes | also change picture settings. They are undone when it disconnects |
| Try and save | also save changes, run a white balance, restore a backup |

The permission ends after two hours, or when you press "Only look". That also stops a calibration that it started, and
puts the old settings back. A calibration that is still running when the two hours are up may finish.

These rules are in the program, not in the instructions for the assistant:

- Only settings that a person adjusts in Sony's own procedures can be written, within Sony's limits. The current limiter
  and the emergency shutdown (`ABL_...`) cannot be written by an assistant at all. A white balance does set them, the way
  Sony's procedure does.
- A full backup is made before the first change. If the assistant or the PC dies, EasyDAS offers it at its next start.
- The serial port is never guessed.
- Every call is in `~/EasyDAS/logs/ai-DATE.txt`, and is shown in Details while the window is open.

An assistant that can also run any command on your PC could press the switch itself, by writing that file. It is told not
to. If you do not trust it with that, do not give it a shell.

## Without MCP

`easydas tool` lists the tools. `easydas tool NAME '{...}'` runs one and prints JSON. Changes that are not saved are undone when
that command ends.

```
easydas tool status
easydas tool measure '{"colors": [[255, 255, 255], [0, 0, 0]]}'
```
