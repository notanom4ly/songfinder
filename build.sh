#!/bin/bash
# Builds dist/SongFinder.exe (needs Wine prefix with Python 3.12 + pyinstaller numpy==1.26.4 yt-dlp pywebview)
# and dist/SongFinder.apk (needs Android SDK).
set -e
ROOT=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$ROOT/dist"
if [ "$1" != "apk" ]; then
  mkdir -p /run/user/$(id -u) && chmod 700 /run/user/$(id -u)  # Wine crashes without it
  export WINEPREFIX=${WINEPREFIX:-/opt/winbuild/prefix} WINEDEBUG=-all
  B="$WINEPREFIX/drive_c/build"; rm -rf "$B"; mkdir -p "$B"
  cp -r "$ROOT"/{songfinder.py,media.py,server.py,winicon.py,web,assets} "$B"/
  cp "${FFMPEG_EXE:-/opt/winbuild/ffmpeg.exe}" "$B"/ffmpeg.exe
  (cd "$B" && wine 'C:\py312\python.exe' -m PyInstaller --noconfirm --onefile --windowed --name SongFinder \
     --icon 'assets\icon.ico' --add-data "web;web" --add-data 'assets\icon.ico;.' --hidden-import winicon --collect-all webview --hidden-import clr --add-binary "ffmpeg.exe;." --collect-submodules yt_dlp \
     --exclude-module tkinter server.py < /dev/null 2>&1 | cat > build.log)
  cp "$B/dist/SongFinder.exe" "$ROOT/dist/"
fi
if [ "$1" != "exe" ]; then
  (cd "$ROOT/android" && ANDROID_HOME=${ANDROID_HOME:-/opt/android-sdk} gradle --no-daemon -q assembleRelease)
  cp "$ROOT/android/app/build/outputs/apk/release/app-release.apk" "$ROOT/dist/SongFinder.apk"
fi
ls -la "$ROOT/dist"
