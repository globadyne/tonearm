# Tonearm for iPhone and Android

The remote for Tonearm: library, versions, search, queue, Now Playing with the
waveform and signal path, zone switching and Eversolo volume. It finds the
Tonearm server on your Wi-Fi by itself (Bonjour), or you can type its address.

One codebase (React Native / Expo) for both phones. It talks to the server's
normal web API, so it keeps working whatever the server is built with.

## Android

GitHub builds the app every time something in `mobile/` changes.

1. On your phone, open the repo's **Releases** page and the release
   **Tonearm for Android (latest build)**.
2. Tap **Tonearm.apk**, then allow installs from your browser when Android asks.

## iPhone (on a Mac with Xcode)

You can hand these steps to Claude Code on the Mac.

```sh
# once: tools
brew install node cocoapods        # or: sudo gem install cocoapods

git clone https://github.com/globadyne/tonearm.git
cd tonearm/mobile
npm ci
npx expo prebuild --platform ios   # creates ios/ and installs pods
open ios/Tonearm.xcworkspace
```

In Xcode:

1. Select the **Tonearm** target → **Signing & Capabilities** → choose your
   Team (a free "Personal Team" from your Apple ID works).
   If Xcode says the bundle identifier is taken, change it to something like
   `com.yourname.tonearm`.
2. Plug in your iPhone, choose it as the run destination.
3. **Product → Scheme → Edit Scheme → Run → Build Configuration: Release**
   (so the app runs on its own, without a development server).
4. Press **Run**. The first time, on the iPhone: Settings → General →
   VPN & Device Management → trust your developer certificate, and turn on
   Settings → Privacy & Security → Developer Mode.
5. When the app asks to find devices on your local network, allow it.

With a free Apple ID the app must be re-installed from Xcode every 7 days.
A paid Apple Developer account ($99/yr) removes that limit and allows TestFlight.

Command-line alternative to steps 1–4, once signing is set up:
`npx expo run:ios --device --configuration Release`

## Developing

```sh
npm ci
npx expo start            # scan the QR code with Expo Go (no Bonjour in Expo Go: type the address)
npx expo export -p web    # web build; Tonearm serves mobile/dist at /app
```
