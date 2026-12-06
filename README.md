# TrackMania Mac

**Play TrackMania games on an Apple Silicon Mac.** One free app, the TrackMania
Mac hub, installs and launches a collection of TrackMania titles and sets up
what they need: a patched Windows compatibility layer (Wine), DirectX and, for
Nations and United Forever, the Competition Patch. You don't need Windows, a
virtual machine or developer tools. Nations Forever, United Forever, Nations
ESWC, Sunrise eXtreme, TrackMania Original and Trackmania (2020) are supported and the other games
are listed but unsupported (see
[Which games work?](#which-games-work)).

**Website:** <https://tmmac.vakesz.com/> ·
**Download:** [latest release](https://github.com/vakesz/TrackMania-MacOS/releases/latest)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hub-dark.png">
  <img src="docs/images/hub.png" alt="The TrackMania Mac hub with five games installed and Nations Forever selected, showing the Play and Open Launcher buttons" width="900">
</picture>

This is an independent community project, not affiliated with Nadeo or Ubisoft.
Games and Microsoft DirectX are downloaded from their original hosts or supplied
by you. They are not redistributed here.

> [!NOTE]
> Trackmania (2020) installs through Ubisoft Connect and needs a Ubisoft account. Read
> [Trackmania (2020)](docs/tm-2020.md), including [About the sign-in](docs/tm-2020.md#about-the-sign-in),
> before you install it.

## What you need

- A Mac with Apple Silicon (M1 or later) running macOS 14 Sonoma or later.
  Intel Macs are not supported.
- macOS 15.4 or later for the fastest physics. On older versions the
  x87sidecar accelerator can't hook Rosetta, so the game runs on stock Rosetta
  and is slower. The installer warns when this happens.
- An internet connection and a few gigabytes of free disk space.
- Rosetta 2. If it's missing, the installer adds it for you.

## Quick start

1. **Download** `TrackMania-Mac-<version>.app.zip` from the
   [latest release](https://github.com/vakesz/TrackMania-MacOS/releases/latest).
2. **Unzip it** and drag **TrackMania Mac.app** into your **Applications** folder.
3. **Open it.** If macOS says it can't verify the app, open
   **System Settings > Privacy & Security**, scroll down and click
   **Open Anyway**. You only have to do this once.
4. **Pick a game** in the sidebar. If you're not sure, choose TrackMania
   Nations Forever, which is free, and click **Install or Repair**. United
   Forever, Nations ESWC, Sunrise eXtreme, TrackMania Original and Trackmania
   (2020) are supported too; United Forever, Sunrise eXtreme and TrackMania
   Original need your key, and Trackmania (2020) needs a Ubisoft account.
   Choose **Download prebuilt (recommended)** when asked how to get the
   runtime. Downloading takes a few minutes; building it yourself takes hours.
   The other games ask for what they need: a retail installer, a disc image, a
   Steam folder or a zip archive (some download it for you).
5. **Play.** When the setup checklist is all green, click **Play** in the hub,
   or open the game's app from your Applications folder.

Each installed game adds one app named after the game to your Applications
folder. For Nations Forever it is **TrackMania Nations Forever**, which starts
the game with Competition Patch. Use it to play. Competition Patch 2.0 needs an
internet connection while you play.

To change graphics, resolution and audio, select the game in the hub and click
**Open Launcher** beside **Play** (**Open Ubisoft Connect** for Trackmania
(2020)). It opens the game's own launcher; close the game first. The launcher's
Play button starts the game the same way as the Game app, with Competition
Patch. Earlier releases also added a Settings app, such as **TrackMania
Settings**; the hub removes it when it repairs or renames the Game app.

![The TrackMania Original launcher, opened from the hub with Open Launcher](docs/images/launcher.png)

### Your first launch on Nations or United Forever

- Starting the game takes a while before a window appears. The window can open
  **behind other windows**, so check Mission Control or the Dock.
- The game shows its own **"Network check"** dialog. Click **OK**. The account
  screen comes next.
- The game opens in the display mode chosen in the game's launcher
  (fullscreen or windowed, at the resolution you pick). With more than one
  monitor, fullscreen uses the primary display.

| In game | Main menu |
| --- | --- |
| ![Nations Forever racing on an M1 Pro with the DXVK FPS overlay](docs/images/ingame.png) | ![Nations Forever main menu with Competition Patch and CoreMod loaded](docs/images/menu.png) |

Both screenshots are from an M1 Pro in a 1280x720 window with the DXVK frame
rate overlay enabled (`DXVK_HUD=fps,frametimes`).

## Which games work?

| Title | Status |
| --- | --- |
| Nations Forever (`tmnf`) | 🟢 |
| United Forever (`tmu`) | 🟢 |
| Original (`tm-original`) | 🟢 |
| Sunrise eXtreme (`tm-sunrise-extreme`) | 🟢 |
| TrackMania 2 Canyon (`tm-canyon`) | 🔴 |
| Turbo (`tm-turbo`) | 🔴 |
| Nations ESWC (`tmn-eswc`) | 🟢 |
| TrackMania 2 Stadium (`tm-stadium`) | 🔴 |
| TrackMania 2 Valley (`tm-valley`) | 🔴 |
| TrackMania 2 Lagoon (`tm-lagoon`) | 🔴 |
| Trackmania (2020) (`tm-2020`) | 🟢 |

🟢 **Supported**: the game installs and plays, and changes are developed and
checked against it. 🟠 **Provisional**: the title installs, but graphics, copy
protection, online play and full gameplay have not been tested enough under
Wine to call it supported; no title is provisional today. 🔴 **Unsupported**:
the title is listed for completeness but is not expected to run yet. See [the
hub guide](docs/hub-app.md) for where each game comes from and other details,
and [Trackmania (2020)](docs/tm-2020.md) for the one title that installs
through Ubisoft Connect.
Reports of what works and what doesn't on a supported title are welcome as
[issues](https://github.com/vakesz/TrackMania-MacOS/issues).

Plain TrackMania Sunrise is not listed: its copy protection does not run under
Wine and no clean build exists, so play it as Sunrise eXtreme, which installs
from the same disc. See [why plain Sunrise is not
offered](docs/runtime.md#why-plain-sunrise-is-not-offered).

For unsupported titles, please don't open an issue just to say the title
doesn't work. Issues that help make it work or bring in a proper runtime for
it, and pull requests that add support, are welcome.

## Common questions

**Is it free?** Yes. The hub and this project are free and open source.
Nations Forever is a free game; the other games need your own copy.

**The game window doesn't show up.** Give it a minute, then look in Mission
Control or click the game in the Dock. Windows can open behind others.

**How do I change graphics settings?** Close the game, click **Open Launcher**
in the hub, change what you want, save, close it, then start the game again. A new install starts with conservative settings (Nice shaders,
post-processing and stadium water geometry off, at most six opponents) so it
runs well on any Apple Silicon Mac.

**The first lap on a new track stutters.** The renderer builds its shader cache
the first time it sees a track, and later visits are smoother. See
[runtime fixes and troubleshooting](docs/runtime.md).

**Where are my saves and replays?** For Nations Forever, in
`~/Library/TrackManiaMacOS/saves/tmnf/TmForever`. Other titles keep theirs in
`saves/<id>` in the same folder. Finder hides your `Library` folder: choose
**Go > Go to Folder** in Finder and paste the path. See
[where files go](#where-files-go) for the layout and everything else.

**How do I uninstall?** In the hub, select the game, click the **⋯** button
(or open the **Game** menu) and choose **Uninstall…**. The dialog lists what
it removes for that game: its Wine prefix, its Game app, its
launcher files, its downloaded installer and its logs. Choose **Remove Game,
Keep Saves** to keep your saves, or **Remove Everything Including Saves** to
also delete the game's saves folder. The runtime and the downloads other games share are always kept.

**How do I free disk space?** Open the hub's Settings (**TrackMania Mac >
Settings**, or Cmd-comma) and its **Storage** tab. **Clear Downloads**
removes the downloaded installers and archives, which are downloaded again
when needed. **Remove Old Runtimes** removes Wine runtimes of earlier releases
that no installed game uses. **Clear Logs** removes the logs no game is
writing. They wait until no game or install is running.

**How do I play in a window or without sound?** In the hub's Settings, open
**Games**, choose the game, then its display mode (full screen or a
window size), resolution (full screen only), frame rate preset (D9VK renderer
only), sound and x87 acceleration. The resolution and frame rate presets need
the game's apps updated first. Quit the game first; the change applies the next
time it starts and stays when you update the apps.

**The game stopped starting after I updated the hub.** Apps installed by an
earlier release keep using that release's runtime. Open the hub, select the
game and choose **Repair Game App** (or **Install or Repair**
for a downloaded game). **Install Shared Platform** updates the app as well.

**Something went wrong.** In the hub, select the game, click **⋯ > Create
diagnostics report** (also in the **Game** menu) and attach the zip, which is
written to the logs folder (**⋯ > Open Logs Folder**, or **Game > Open Logs
Folder**), when you
[open an issue](https://github.com/vakesz/TrackMania-MacOS/issues). It holds
the checks, your setup state and recent logs for that game, with your home
folder and user name removed. The report is offered once the game's prefix
exists.

---

## For advanced users

Everything below is optional. The hub app above is all you need to play.

You'll need the Xcode command-line tools for `make`. Close any running
TrackMania session before you install or update.

A source checkout needs Python 3.12 or newer; the released app bundles its own.
The checkout looks for `python3.12`, `python3.13` or `python3.14` on `PATH`,
then a uv-managed 3.12 (`uv python find 3.12`), then `python3`, and stops with
"install Python 3.12 or newer" if none is recent enough.

### Install from a source checkout

From the repository root, this installs a game with the runtime chosen by
`RUNTIME`. The `make` targets act on the title in `TRACKMANIA_MAC_TITLE`
(default `tmnf`, Nations Forever); `./src/shell/cli/trackmania-mac titles` lists
the titles. From a checkout with your real home folder, any title command
moves an existing install from an earlier release first, unless
`TRACKMANIA_MAC_ROOT`, `TRACKMANIA_MAC_PREFIX` or `TRACKMANIA_MAC_USERDATA` is
set (see [moving from an earlier release](#moving-from-an-earlier-release)):

```sh
make install                  # auto: a local build if present, else download
make install RUNTIME=download # always the prebuilt release runtime
make install RUNTIME=build    # compile the runtime here, then install it
```

`make setup` takes the same `RUNTIME` choice. `build` has the prerequisites
listed under [Build the runtime yourself](#build-the-runtime-yourself). An
already installed runtime is never replaced.

To install from an archive you already downloaded instead, point the installer
at it and give the checksum from the release:

```sh
version="$(. src/shell/lib/version.sh && trackmania_mac_project_version .)"
TRACKMANIA_MAC_RUNTIME_ARCHIVE="$HOME/Downloads/trackmania-mac-${version}-runtime.tar.xz" \
TRACKMANIA_MAC_RUNTIME_SHA256="<checksum from the release>" make install
```

If macOS refuses to open the game after a manual download, the archive picked up
a quarantine flag in the browser. Clear it, then install:

```sh
version="$(. src/shell/lib/version.sh && trackmania_mac_project_version .)"
xattr -dr com.apple.quarantine "$HOME/Downloads/trackmania-mac-${version}-runtime.tar.xz"
```

Archives that `make install` fetches with `curl` are not quarantined, so this
step is only for a browser download.

The installed apps go in `/Applications` when it is writable, otherwise in
`~/Applications`. They use their installed support files, not the hub bundle or
a source checkout. If the hub installed a launcher earlier, `make install` keeps
that launcher's bundled Python.

### Build the runtime yourself

This compiles the whole runtime from the pinned sources instead of downloading
it, then installs the game. Install [Homebrew](https://brew.sh) and the full
Xcode app, then select Xcode:

```sh
sudo xcode-select --switch /Applications/Xcode.app/Contents/Developer
make build
make install
```

Use a checkout path without spaces for source builds, as required by Wine's
makefiles. Installed games and runtime folders support spaces.

Prerequisites: Apple Silicon, full Xcode, Homebrew and Rosetta 2 (from macOS 15.4
for x87sidecar). What the build does, the cache clone for hub installs and the
deployment target are in [building and releasing](docs/building.md).

### Everyday commands

The `make` targets use the title in `TRACKMANIA_MAC_TITLE` (default `tmnf`). For
example, `TRACKMANIA_MAC_TITLE=tmu make doctor` checks United Forever.

| Command | Action |
| --- | --- |
| `make play` | Start the same game as the app |
| `make diag` | Play with session diagnostics, then report frame rate by game state (follows `TRACKMANIA_MAC_TITLE`) |
| `make report` | Show the report of the last diagnostic session again (follows `TRACKMANIA_MAC_TITLE`) |
| `make configure` | Open the original settings launcher |
| `make doctor` | Check runtime, game, renderer, audio and mod installation |
| `make stop` | Stop Wine processes in this game's prefix |
| `make install` | Install missing files and refresh the app launchers |
| `./src/shell/cli/trackmania-mac play-vanilla` | Run the official game without Competition Patch |
| `./src/shell/cli/trackmania-mac migrate` | Move an install from an earlier release into the data folder (see [moving from an earlier release](#moving-from-an-earlier-release)) |
| `./src/shell/cli/trackmania-mac uninstall` | Remove this game's prefix, apps, launcher, installer and logs after confirmation; add `--include-saves` to remove its saves too |
| `./src/shell/cli/trackmania-mac defaults --window-size 1280x720 --audio off --x87 on` | Change the launch defaults this game's installed apps use (any of the three options) |
| `./src/shell/cli/trackmania-mac rename-apps "My game"` | Rename this game's installed app to "My game"; `--reset` restores the default name |
| `./src/shell/cli/trackmania-mac clean downloads` | Remove cached downloads; `clean runtimes` removes runtimes no installed game uses, `clean logs` logs no game is writing |

To force a fixed windowed size, set `TRACKMANIA_MAC_WINDOW_SIZE=1280x720` (any `WxH`).
That runs the game inside a separate Wine virtual desktop for this session.
Each dimension must be between 1 and 65535. To make it the default of the
installed apps, use `trackmania-mac defaults --window-size 1280x720` or the
hub's Settings. `make install` keeps the defaults the apps record unless you
set one of these variables for it.

Normal quits are quiet; a failed or uncertain session shows an alert with the log
location, and a game that may still be running is never killed automatically. Use
`make stop` to stop the selected prefix. See
[runtime fixes and troubleshooting](docs/runtime.md) for how sessions are supervised.

### Where files go

Everything lives in one folder, `~/Library/TrackManiaMacOS`. Finder hides your
`Library` folder: choose **Go > Go to Folder** and paste the path to open it.

| Files | Location in that folder |
| --- | --- |
| Game and Wine prefix | `games/<id>/prefix` |
| Saves, settings and replays | `saves/<id>`; for Nations Forever `saves/tmnf/TmForever` |
| Runtime | `runtime/<version>` |
| Installed launcher scripts and game icons | `launchers/<id>` and `icons/<id>.icns` |
| Download cache and runtime build clones | `cache` |
| App launch logs and diagnostics reports | `logs` |

`<id>` is the title id from the table above, such as `tmnf` or `tmu`. Older
local installations may still save to `~/Documents/TmForever`; the installer
keeps that existing arrangement. Uninstalling keeps the runtime, the shared
downloads and the saves folder unless you choose to remove saves; saves outside
`saves/<id>`, such as `~/Documents/TmForever`, are never removed.

To choose another game or app folder, set it when installing:

```sh
TRACKMANIA_MAC_ROOT="$HOME/Games/TrackMania" \
TRACKMANIA_MAC_APPS_DIR="$HOME/Applications" make install
```

With `TRACKMANIA_MAC_ROOT` set, saves default to `$TRACKMANIA_MAC_ROOT/UserData`.
`TRACKMANIA_MAC_PREFIX` and `TRACKMANIA_MAC_USERDATA` set those two folders
directly, and `TRACKMANIA_MAC_SUPPORT` and `TRACKMANIA_MAC_CACHE` move the
runtime, launchers and icons, and the download cache. The apps remember these
installation paths. When using commands from the checkout with a custom game
folder, keep the same environment variables set.

Earlier releases named every setting `TMNF_<NAME>`. Those names still work:
each is mapped to `TRACKMANIA_MAC_<NAME>` with a one-line warning on stderr, and
the new name wins when both are set.

### Moving from an earlier release

TrackMania Mac now keeps everything in one folder, `~/Library/TrackManiaMacOS`.
The first time you open the new hub, or run a command, it moves your games,
saves, runtime, downloads and logs there from `~/Games/TMNF` and the `TMNF`
folders in `~/Library`. It also updates your Game app so it keeps working until
your next Update, and removes the Settings app, since the hub opens the game's
launcher now. Folders are moved whole, never copied or
overwritten. If a game is running, a folder is on another disk, or a folder
already exists in both places, nothing is moved: the hub says why and what to
do, and your current apps keep working. If the move is interrupted, the hub
finishes it the next time it opens. Old folders are removed only once they are
empty. Saves that an older install keeps in `~/Documents/TmForever` stay where
they are, and so do folders you chose yourself.

You may notice a few side effects of the new app identity: macOS asks for
notification permission for the hub again, Launchpad may briefly show two
TrackMania Mac entries, and a converted Game app may ask for privacy
permissions again. The hub's own settings carry over. From a checkout,
`./src/shell/cli/trackmania-mac migrate` does the same move.

### Diagnostic overrides

`TRACKMANIA_MAC_X87=off make play` uses stock Rosetta math for a comparison.
`TRACKMANIA_MAC_AUDIO=off make play` disables sound. A new install enables both audio
and the patched translator. These temporary overrides change neither saved game
settings nor the defaults of the installed apps. `make install` replaces the game's Creative OpenAL with OpenAL Soft;
`TRACKMANIA_MAC_OPENAL=creative make install` puts the original back and keeps it on
later installs.

### How it works

The runtime is a patched Wine build with D9VK (Direct3D 9 to Vulkan), MoltenVK
(Vulkan to Metal) and x87sidecar, an x87 translator that preserves the game's
24-bit floating-point precision under Rosetta. The native hub bundles its own
Python runtime, so it needs no developer tools. See
[runtime fixes and troubleshooting](docs/runtime.md) for the patches.

### Development

`make check` runs shell checks, Ruff, mypy, Python tests, the CLI integration
test, SwiftLint and the Swift hub tests. Build, packaging, signing and release steps are in
[docs/building.md](docs/building.md); patch details are in
[docs/runtime.md](docs/runtime.md); official installer and server links with
hashes are in [docs/download-links.md](docs/download-links.md); contribution rules are in
[.github/CONTRIBUTING.md](.github/CONTRIBUTING.md). The project website lives in
[`website/`](website) and deploys to GitHub Pages on every push to `main` that
changes it.

## License

This project's own scripts, tests and build tooling use the MIT license; see
[LICENSE](LICENSE). Patches to Wine, D9VK and x87sidecar and bundled third-party
code retain their upstream licenses, and each runtime archive carries their
notices in its `licenses` directory next to the corresponding source archive
(see [licenses/README.md](licenses/README.md)). The license does not cover the
TrackMania games, Competition Patch, CoreMod, Ubisoft Connect, Openplanet, DirectX or Apple software.
OpenAL Soft (LGPL 2.1 or later) is downloaded from its official release during
installation, not bundled; its license is installed next to it in the game
directory.

## Acknowledgements

This runtime is thin glue over other people's hard work. With gratitude to:

- [Wine](https://www.winehq.org) for the Windows compatibility layer everything here is built on.
- [DXVK](https://github.com/doitsujin/dxvk) and the [d9vk fork](https://github.com/Sikarugir-App/d9vk) that turn the game's Direct3D 9 calls into Vulkan.
- [MoltenVK](https://github.com/KhronosGroup/MoltenVK) for running Vulkan on Apple's Metal.
- [OpenAL Soft](https://openal-soft.org) for the game's audio mixing.
- Apple's Rosetta 2 for translating the game's x86 code on Apple Silicon.
- [athei](https://github.com/athei)'s [x87sidecar](https://github.com/athei/x87sidecar) and cooperative Wine handshake, which keep the Forever games' 24-bit x87 math intact under Rosetta.
- [donadigo](https://donadigo.com)'s TrackMania Competition Patch, and [tomashu](https://tomashu.pages.dev)'s TMLoader and CoreMod, which make online play current.
- GnuTLS, Nettle, GMP, libtasn1, libunistring, FreeType and mingw-w64, which the runtime links or is built with.
- [Trackmania2020-MacOS](https://github.com/V-Roman-V/Trackmania2020-MacOS) for the Trackmania (2020) support: its Wine patches, DXVK patches, Ubisoft Connect idle helper, sign-in workaround and how to set up Connect under Wine. Those parts keep its licenses; see [licenses/README.md](licenses/README.md).
- [MetalSharp](https://github.com/metalsharp/MetalSharp) for working out the sign-in workaround, and [Openplanet](https://openplanet.dev) for its plugin platform.
- Nadeo and Ubisoft for the TrackMania games.

Trademarks and game content belong to their owners. This is an unofficial community project, not affiliated with Nadeo or Ubisoft.
