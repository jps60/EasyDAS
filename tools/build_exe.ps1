# Builds dist\easydas.exe: one file that needs no Python or ArgyllCMS. Sony's files are not in it.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
python -m venv build\venv
build\venv\Scripts\python -m pip install --quiet pyserial pyinstaller
if ($LASTEXITCODE) { throw 'Could not install the build tools' }
Set-Content build\start.py 'import sys; from easydas.cli import main; sys.exit(main())'
build\venv\Scripts\pyinstaller --noconfirm --clean --onefile --console --hide-console hide-early `
    --name easydas --paths . --icon "$PWD\assets\icon.ico" --specpath build --workpath build\work --distpath dist `
    --add-data "$PWD\easydas\manifest.txt;easydas" --add-data "$PWD\easydas\data;easydas\data" --add-data "$PWD\easydas\argyll;easydas\argyll" `
    --hidden-import easydas.sim --hidden-import easydas.gui build\start.py
if ($LASTEXITCODE) { throw 'PyInstaller failed' }
