# SongFinder

Erkennt das Lied, das in einem Video/Track (YouTube, TikTok, SoundCloud, Instagram, Twitch …)
an einer bestimmten Zeitstelle läuft – mit Titel, Künstler, Album, Jahr, Genre, Label und Cover.
Optional: Lied mit einem Klick zu einer Spotify-Playlist hinzufügen.

## Fertige Programme (`dist/`)
| Datei | Plattform | Hinweise |
|---|---|---|
| `SongFinder.exe` | Windows 10/11 (64 Bit) | Doppelklick, keine Installation. Öffnet ein App-Fenster (Edge/Chrome). |
| `SongFinder.apk` | Android 7+ (64 Bit) | Installieren erlauben („Unbekannte Quellen“). Links per „Teilen“ → SongFinder. |

## Spotify einrichten (einmalig)
1. developer.spotify.com/dashboard → „Create app“.
2. Redirect URIs eintragen: `http://127.0.0.1:8765/callback` (PC) und `songfinder://callback` (Android).
3. „Web API“ anhaken, speichern, Client ID kopieren → in SongFinder unter Einstellungen → Spotify einfügen → Verbinden.

## Aufbau
- `songfinder.py` – Shazam-Fingerabdruck (numpy) + Audio-Ausschnitt via ffmpeg (PC)
- `media.py` – gemeinsam für PC & Android: yt-dlp, HLS-Ausschnitte, Shazam-Anfrage, iTunes-Ergänzung
- `server.py` – PC-App: lokaler Server + App-Fenster
- `web/index.html` – Oberfläche (PC und Android)
- `android/` – Android-App (Kotlin + Chaquopy/Python für yt-dlp)
  - `Signature.kt` – Fingerabdruck in Kotlin (byte-identisch mit Python, siehe `SignatureTest`)
  - `AudioDecoder.kt` – Dekodieren mit MediaCodec, Resampling auf 16 kHz
- `build.sh` – baut EXE (Wine + PyInstaller) und APK (Gradle)

## WICHTIG: Signierschlüssel
`android/songfinder.jks` + `android/keystore.properties` sicher aufbewahren (nicht veröffentlichen!).
Nur mit diesem Schlüssel kann eine neue APK als Update über die installierte App installiert werden.

## Kommandozeile
```
python songfinder.py "https://youtu.be/dQw4w9WgXcQ" 0:45
```
