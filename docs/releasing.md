# Releasing

1. Set the version in `easydas/__init__.py` and `pyproject.toml`. Run `python -m pytest`, then `tools\build_exe.ps1`.
2. Publish from a clean copy made with `git archive`, never by pushing a working repository whose history could hold Sony's files.
   Make sure that no file of Sony's is in it, nor in the history: `git log --all --name-only` must show no `chassis.zip`,
   `.mdl`, `.prc` or `.STP`. New data must follow [own-data.md](own-data.md): facts, in our own names and words.
3. Attach `EasyDAS.zip`, always with that name because the README links to it: a folder with `EasyDAS.exe`, `docs/read-me-first-windows.txt`
   and both licences. Next to it:
   - the source of ArgyllCMS 2.1.2, `Argyll_V2.1.2_src.zip`. Its licence, the AGPL 3, requires that whoever gets
     `spotread.exe` can get the source too. argyllcms.com only keeps the newest; MacPorts has it:
     https://distfiles.macports.org/argyll/Argyll_V2.1.2_src.zip
   - `easydas/argyll/License.txt`.
   - the Linux and macOS downloads that GitHub's Build workflow made from the same commit, and `Argyll_V3.5.0_src.zip` for them
     (https://www.argyllcms.com/Argyll_V3.5.0_src.zip). The README links to all of them by name.
4. Put the SHA-256 of the zip in the text. It is not signed, so Windows SmartScreen warns about it.
5. Do not link to, or attach, a copy of WinDAS.
