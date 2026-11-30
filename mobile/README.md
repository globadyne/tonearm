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

## iPhone simulator (no phone needed)

```sh
cd mobile && npm ci
npx expo run:ios          # builds and opens it in the iOS Simulator; no signing
```
In the simulator, type your server's address on the first screen (Bonjour
discovery works too when the Mac is on the same network). Sound from "this
phone" plays through the Mac.

## TestFlight

Needs the Apple Developer Program ($99/yr) on your Apple ID.

**With Expo's build service** (does the certificates and upload for you):
```sh
cd mobile && npm ci
npx eas-cli@latest login          # free Expo account
npx eas-cli@latest build -p ios --profile production --auto-submit
```
It asks for your Apple ID, creates the app in App Store Connect, builds in
the cloud and uploads to TestFlight. Build numbers go up by themselves.

**With Xcode:** create the app in App Store Connect (bundle ID
`com.globadyne.tonearm`), then `npx expo prebuild -p ios`, open
`ios/Tonearm.xcworkspace`, pick your Team, choose "Any iOS Device (arm64)",
Product → Archive → Distribute App → App Store Connect → Upload. Raise
`ios.buildNumber` in app.json for each new upload.

Then in App Store Connect → TestFlight: add yourself under Internal Testing
and install from the TestFlight app on the iPhone (no cable). Internal
testers get builds as soon as Apple finishes processing (usually 10–30 min);
external testers need a short Beta App Review first.

## Developing

```sh
npm ci
npx expo start            # scan the QR code with Expo Go (no Bonjour in Expo Go: type the address)
npx expo export -p web    # web build; Tonearm serves mobile/dist at /app
```
