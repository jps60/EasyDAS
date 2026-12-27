#!/usr/bin/env bash
# Builds the Linux or macOS download: tools/build_unix.sh NAME ARGYLL SHA256
# NAME is what the file is called, ARGYLL the part of ArgyllCMS's file name that says the system.
set -euo pipefail
cd "$(dirname "$0")/.."
name=$1 argyll=$2 sha=$3 version=3.5.0
rm -rf build dist && mkdir -p build/argyll dist

curl -sSfL --retry 8 --retry-all-errors --retry-delay 15 --connect-timeout 30 -o build/argyll.tgz "https://www.argyllcms.com/Argyll_V${version}_${argyll}.tgz"
python - build/argyll.tgz "$sha" <<'P'
import hashlib, sys
got = hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest()
sys.exit(None if got == sys.argv[2] else f"ArgyllCMS is not the file that was expected: {got}")
P
tar xzf build/argyll.tgz -C build --strip-components=1
cp build/bin/spotread build/argyll/ && cp build/License.txt build/argyll/ && chmod +x build/argyll/spotread

printf 'import sys\nfrom easydas.cli import main\nsys.exit(main())\n' > build/start.py
common=(--noconfirm --clean --name EasyDAS --paths . --specpath build --workpath build/work --distpath dist
        --add-data "$PWD/easydas/manifest.txt:easydas" --add-data "$PWD/easydas/data:easydas/data" --add-data "$PWD/build/argyll/License.txt:easydas/argyll"
        --add-binary "$PWD/build/argyll/spotread:easydas/argyll" --exclude-module PIL
        --hidden-import easydas.sim --hidden-import easydas.gui)

if [ "$(uname)" = Darwin ]; then
  pyinstaller "${common[@]}" --windowed --onedir --icon "$PWD/assets/icon.png" --osx-bundle-identifier io.github.jps60.easydas build/start.py
  rm -rf dist/EasyDAS
  codesign --force --deep --sign - dist/EasyDAS.app
  mkdir dist/pack && cp -R dist/EasyDAS.app dist/pack/ && cp docs/read-me-first-mac.txt "dist/pack/READ ME FIRST.txt" && cp LICENSE dist/pack/EasyDAS-License.txt
  cp build/argyll/License.txt dist/pack/ArgyllCMS-License.txt
  (cd dist && mv pack EasyDAS && ditto -c -k --keepParent EasyDAS "EasyDAS-$name.zip")
else
  pyinstaller "${common[@]}" --onefile build/start.py
  mkdir dist/pack && mv dist/EasyDAS dist/pack/ && mv dist/pack dist/EasyDAS
  cp docs/read-me-first-linux.txt "dist/EasyDAS/READ ME FIRST.txt" && cp LICENSE dist/EasyDAS/EasyDAS-License.txt
  cp build/argyll/License.txt dist/EasyDAS/ArgyllCMS-License.txt && cp build/usb/55-Argyll.rules dist/EasyDAS/
  chmod 644 dist/EasyDAS/*.txt dist/EasyDAS/*.rules
  tar czf "dist/EasyDAS-$name.tar.gz" -C dist EasyDAS
fi
ls -l dist
