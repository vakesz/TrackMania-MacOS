# TrackMania Mac hub app

The hub installs and launches a collection of TrackMania titles on Apple
Silicon; the [Titles](#titles) table lists them. The GitHub Release download is
one self-contained native application: `TrackMania-Mac-<version>.app.zip`
containing `TrackMania Mac.app`. It embeds a SwiftUI user interface,
shell/Python launcher payload, a relocatable CPython runtime and the title
registry. It does not embed Wine, DirectX, game files or the app wrappers.

After installing a title, the hub creates one installed app for it, named after
the game. For Nations Forever it is **TrackMania Nations Forever**, which
launches the game with Competition Patch and CoreMod. The hub opens it through
macOS; it does not replace it.

The game's own launcher (graphics, audio, player key) opens only from the hub:
the button beside Play reads "Open Launcher" ("Open Ubisoft Connect" for
Trackmania (2020)) and runs `trackmania-mac hub run TITLE launcher`, described
in [Opening the launcher](#opening-the-launcher). There is no separate Settings
app in Applications. For a title with Competition Patch, the launcher's Play
button starts the game the same way as the Game app (see `docs/runtime.md`).
For titles that need a serial (`requiresSerial`), the hub replaces that button
with "Register Player Key", which opens the same launcher, and notes that the key
is entered there before pressing Play. Once a title's `cdKey` item (below) is
ready, the key is registered and the plain "Open Launcher" button comes back.

Earlier releases installed a second app, the Settings app (for Nations Forever
"TrackMania Settings", for Trackmania (2020) "Ubisoft Connect"). Repair (the
`app` action), the move of an earlier release's files and Rename App remove it
when it is ours: our marker and one of the title's earlier Settings bundle
identifiers (the registry's `legacy_bundle_ids_settings`, at the name in
`legacy_settings_app_name`), not a symlink, owned by the user. Anything else at
that path is left in place with a warning.

A title with `cd_key_in_nadeo_ini` in its registry entry (United Forever)
also carries a `cdKey` item in `state` once its game files are installed. It is
ready when the game launcher has registered a key, which writes a non-empty
`Config/pkey.dat` in the title's user folder, or when the `[TmForever]` section
of the game folder's `Nadeo.ini` has an `InstallKey` that is not empty,
`%CDKEY%` or `Ask` (Steam copies). The snapshot never includes the key. While it
is not ready, the hub shows Play disabled with "CD key required". When the title
has `cdKeyHelp` (the registry's optional `cd_key_help_url`, https only, allowed
only with a `cd_key_*` field), the hub adds a link to it. United Forever points
to [tmuf-cd-key.md](tmuf-cd-key.md), which explains how Steam owners get the key;
Sunrise eXtreme has none, so it shows the label alone.
The hub refreshes by itself, so pressing Refresh is not needed after
registering a key: it reloads the snapshot whenever the app becomes active
(not while an action or move is running, and at most every couple of seconds),
and after "Register Player Key" opens the launcher it also polls every few
seconds, for up to 15 minutes, until the key is ready. Titles without the item,
such as Nations Forever, are never gated. The gate is
in the hub only; the Game app and `trackmania-mac play` don't check the key.

A title with `cd_key_in_system_config` (Sunrise eXtreme and TrackMania
Original) carries the same `cdKey` item. Its launcher stores the registered key in the text
`Default.SystemConfig.Gbx` in the game folder, as the third value of the
settings chunk 0x0B005012, which is empty until a key is registered. The item
is ready when that value is not empty. The hub reads the file only to check
this, never through a symlink, and the snapshot never includes the key. The
only installer step that writes this file is the keyless settings seed, and only
when the file is missing, so a registered key is never replaced.

## Backend contract

The Swift interface is an adapter over four shell commands:

```sh
trackmania-mac hub snapshot
trackmania-mac hub run TITLE ACTION [--source ABSOLUTE_PATH] [--runtime download|build] [--include-saves]
    [--openplanet on|off]
trackmania-mac hub run TITLE set-defaults [--window-size fullscreen|WxH] [--audio on|off] [--x87 on|off]
    [--resolution game|native|retina] [--frame-rate game|display|60|unlimited]
trackmania-mac hub run TITLE rename-apps --app-name=NAME | --reset-app-name
trackmania-mac hub run TITLE launcher
trackmania-mac hub run TITLE import --source ABSOLUTE_PATH [--track-pack on|off]
trackmania-mac hub run TITLE install-download
trackmania-mac hub migrate
trackmania-mac hub clean downloads|runtimes|logs
```

`snapshot` is read-only and returns one versioned JSON document describing every
registered title, its install state, app paths and currently available actions.
It never starts Wine. `run` validates the title, action and optional source path,
then starts the normal CLI/installer in a fresh process with `TRACKMANIA_MAC_TITLE` set
before title-dependent paths are calculated. This prevents one title from using
another title's prefix or game path. The `install` and `install-platform`
actions are the ones that can carry `runtimeChoice: true`, and only they accept
`--runtime`; it is the only way `run` sets `TRACKMANIA_MAC_RUNTIME_SOURCE`,
which is never inherited from the hub's environment. Only `install` accepts
`--openplanet on|off`, and only for a title with the Openplanet component; it is the
only way `run` sets `TRACKMANIA_MAC_OPENPLANET`, which is never inherited from the
hub's environment either (see [Trackmania (2020)](#trackmania-2020)). Only the `uninstall`
action accepts `--include-saves`, and only `set-defaults` accepts
`--window-size`, `--audio`, `--x87`, `--resolution` and `--frame-rate` (see
[Settings](#settings)), and only
`rename-apps` accepts `--app-name` or `--reset-app-name`, exactly one of them
(see [App names](#app-names)). Only `import` accepts `--track-pack`, and only
for a title with a track pack (see [Retail import](#retail-import)); it is the
only way `run` sets `TRACKMANIA_MAC_TRACK_PACK`, which is never inherited from
the hub's environment and is off when the flag is left out. `install-download`
takes no flags: it runs `trackmania-mac import --download` (the older
`--download-disc` still works) with the track pack on (see [Retail import](#retail-import)). `migrate` and
`clean` are the commands that are not per title. `launcher` takes no flags and
returns as soon as the game's launcher has been started (see
[Opening the launcher](#opening-the-launcher)).

`run`, `migrate` and `clean` print plain progress lines on stdout. They exit
with status 0 when done, 75 while a game or another TrackMania task is running,
and 1 when they refuse or fail; a refusal ends with one stderr line that starts
with `error: ` followed by a sentence that says why. A usage error (an unknown
or abbreviated flag, a missing argument) is a refusal too.

### Snapshot reference

`tests/fixtures/hub/snapshot.json` is a complete example. The Python tests
check that it keeps the shape the backend emits, and the Swift tests decode it.
After a change to the snapshot's shape, regenerate it with
`UPDATE_HUB_FIXTURE=1 uv run --frozen --group test pytest -q tests/test_hub_backend.py -k fixture`.

The document's top-level keys:

- `schema`: `3`. The hub refuses any other value.
- `hubVersion`: the release version, or `""` when it cannot be read.
- `migration`: see [Moving from an earlier release](#moving-from-an-earlier-release).
- `storage`: what the Settings window can clean (see [Storage](#storage)), or
  `null`.
- `controllers`: `{"devices": [{"name", "vendorId", "productId", "transport"}], "error"}` (see
  [Controllers](#controllers)).
- `titles`: one entry per title, described below.
- `error`: present only when registry files could not be read; it names them.

Every title entry has the same keys, including an entry whose title could not
be probed and the placeholder for a registry file that could not be read. Those
two carry `error`, empty `state`, `locations` and `includes`, no actions
and `null` for the other live fields.

- `id`, `name`, `shortName`: the registry's id, full name and short name.
- `status`, `releaseDate`, `notes`, `link`, `cdKeyHelp`, `installerNote`,
  `requiresSerial`, `sourceSize`, `trackPack`, `includes`: described in
  [Titles](#titles) and at the top of this page.
- `engine`: the registry's engine name, shown on the title's page.
- `kind`: the installer kind: `online`, `online-retail`, `online-trial`,
  `steam-copy`, `disk-image`, `archive` or `ubisoft-connect`.
- `launcher`: `{"label"}` once the Game app is ready, else `null`. `label` names the
  button that opens the game's launcher: `"Open Launcher"`, or `"Open "` and the
  registry's `launcher_label` when it has one (`"Open Ubisoft Connect"` for
  Trackmania (2020)). See [Opening the launcher](#opening-the-launcher).
- `installNotice`: `{"text", "url"}` or `null`. A notice the hub shows once, before an
  install starts (see [Trackmania (2020)](#trackmania-2020)). `url` may be `null`.
- `openplanet`: `{"enabled": bool}` for a title that offers Openplanet, else `null`.
  `enabled` is the player's current choice.
- `icon`, `iconSource`, `locations`: described above.
- `sessionActive`: `true` only while Wine's server lock for the title's prefix
  is held; it shows **Stop Game**.
- `error`: `null`, or why the entry could not be read or probed.
- `state`: probe name to `{"ready": bool, "note": text}` (`note` is left out
  when empty) for `runtime`, `prefix`, `directx`, `renderer`, `game`,
  `gameApp` and, once the game files are in place for a title
  with a CD key, `cdKey`. A title of kind `ubisoft-connect` has no `directx` and no
  `renderer`; it has `connect` and, with the Openplanet choice on, `openplanet`
  instead (see [Trackmania (2020)](#trackmania-2020)).
- `apps`: `{"game"}`, the path of the installed Game app (an empty string in an
  error entry).
- `removal`: what **Uninstall…** removes (see
  [Uninstalling a title](#uninstalling-a-title)).
- `launchOptions`, `appNames`: see [Game defaults](#game-defaults) and
  [App names](#app-names); `null` until the Game app is installed, and always `null` for
  kind `ubisoft-connect`.
- `actions`: the actions offered now, in order.

Each action is `{"id", "label", "primary", "kind", "runtimeChoice", "openplanetChoice"}`. `primary`
marks the one the hub shows as its main button. `kind` groups it in the
**⋯** menu: `install`, `import` or `apps` (setup), `verify` or `maintenance`,
and `destructive`. A client places an unknown kind with setup.
`runtimeChoice` is `true` for `install` and `install-platform` while the
runtime is not installed; the hub then asks whether to download or build it and
passes `--runtime`. `openplanetChoice` is `true` for the `install` action of a title
that offers Openplanet; the hub then shows an "Also install Openplanet" checkbox in
the install sheet and passes `--openplanet`. The action ids are `install`, `update`,
`install-platform`, `install-apps`, `install-download`, `import`, `openplanet`,
`check-download`, `doctor`, `diagnostics`, `stop` and `uninstall`. `set-defaults` and `rename-apps` are
never listed; `run` accepts them when the title's `launchOptions` or
`appNames` say they can be changed.

Each title entry carries `icon` (an absolute path or `null`) and `iconSource`
(`"game"`, `"bundled"` or `null`). The icon is chosen in this order: the `.icns`
extracted from the locally installed game executable
(`icons/<id>.icns` in the data folder, `~/Library/TrackManiaMacOS`; never
redistributed),
then the project's own artwork as a PNG, then as an SVG (`assets/titles/<id>`).
A title whose registry entry sets `game_icon` to `false` (TrackMania Original,
whose executable icon is a white logo on transparency) never uses the extracted
icon, even when one is cached, and its Game app uses the project's
artwork too.
Clients should load either format; `iconSource` only says whether the art is the
game's own. Each title also installs its own launcher support directory,
`launchers/<id>` in the data folder, so installing one title's apps never
changes what another title's apps launch.

The apps run only the Python bundled in that launcher (`python/bin/python3`),
never another `python3`. Apps installed from a source checkout have none, so
they show an alert and exit, as does opening the game's launcher. `gameApp` is
then not ready, with a note saying the launcher files are incomplete.

An app's launcher records the runtime it starts, `runtime/<version>` in the
data folder, so apps installed by an earlier release keep that release's
runtime after the hub is updated. Setting up the shared platform again puts
this release's D9VK into the prefix, which that runtime no longer matches, so
the apps could not start the game. `gameApp` is then not ready either, with a
note that names both runtime versions. A launcher that
records a runtime outside the versioned folders, or whose settings cannot be
read, is not checked this way. **Install Shared Platform** (`install-platform`)
reinstalls a title's installed apps itself once the prefix is set up, and
Play and **Run Checks** name the mismatch instead of reporting D9VK as missing.

In both cases an imported title offers `install-apps` labelled **Repair Game
App**; an online title's **Install or Repair** reinstalls the app as well.
**Uninstall…** stays available. While `gameApp` is not ready, `launcher` is
`null` and the hub offers no way to open the game's launcher.

## Opening the launcher

`trackmania-mac hub run TITLE launcher` opens the title's original launcher
(the Nadeo settings launcher, or Ubisoft Connect for Trackmania (2020)). It runs
the installed launcher's own `trackmania-mac configure` with the launcher's
bundled Python, the way the Settings app of an earlier release did, so it uses
the runtime and settings the Game app uses. It starts the launcher in its own
session, detached from the hub, and exits 0 at once with "Opening LABEL."; the
launcher's output goes to the title's configure log (`configure.log` for
Nations Forever, `<id>-configure.log` for the others). When the launcher cannot
start (for example a game or another task holds the prefix), it shows an alert,
as the Game app does.

It refuses, before starting anything, when the Game app is not ready (the
snapshot's `launcher` is `null`) and while files of an earlier release wait to
be moved. When the title's launcher is already open (its configure log is
locked), it prints "LABEL is already open." and exits 0. It takes no flags.

For a title that needs a serial, the hub starts the key watch described at the
top of this page when it opens the launcher.

Each title entry also carries `locations`, the folders the hub can show or
open. `userdata` is the title's saves folder:

```json
"locations": {
  "root": "/Users/me/Library/TrackManiaMacOS/games/tmnf",
  "prefix": "/Users/me/Library/TrackManiaMacOS/games/tmnf/prefix",
  "gameDir": "/Users/me/Library/TrackManiaMacOS/games/tmnf/prefix/drive_c/Program Files (x86)/TmNationsForever",
  "userdata": "/Users/me/Library/TrackManiaMacOS/saves/tmnf",
  "logs": "/Users/me/Library/TrackManiaMacOS/logs"
}
```

The hub's **Show in Finder** item (in the **⋯** menu, the **Game** menu and a
sidebar row's context menu) opens the game folder (`gameDir`, else
`prefix`, else `root`) and **Open Logs Folder** opens `logs`. Nothing in the hub
opens the saves folder.

## Uninstalling a title

The snapshot lists an `uninstall` action for every title that left something
behind: its prefix, its Game app (or the Settings app of an earlier release),
its launcher support directory,
or only its saves folder. Each title entry also carries `removal`, the paths an
uninstall would remove, so the confirmation dialog can name them:

```json
"removal": {
  "items": [{"kind": "prefix", "label": "Wine prefix and game files", "path": "/Users/me/Library/TrackManiaMacOS/games/tmnf/prefix"}],
  "saves": "/Users/me/Library/TrackManiaMacOS/saves/tmnf"
}
```

`kind` is one of `prefix`, `game-app`, `settings-app`, `launcher`, `leftover`,
`cache`, `logs` and `icon`; `saves` is `null` when the title has no saves
folder. `leftover` is a folder an interrupted uninstall renamed but did not
finish deleting.
Error entries carry `"removal": null`. The preview only checks what exists; the
full checks run when the action does.

`trackmania-mac hub run TITLE uninstall` runs `trackmania-mac uninstall --yes` for
that title. It
removes the title's prefix, its Game app and any Settings app of an earlier
release (only our own, marked with
`.trackmania-mac-app` or an earlier release's marker, and carrying the title's
current or earlier bundle identifier), its launcher support
directory, its cached installer, its logs and diagnostics reports, its
extracted icon and, last, its `app-name` file (see [App names](#app-names)). It keeps the saves folder, `saves/<id>` in the data
folder, which is the prefix's Windows Documents folder. `--include-saves` removes
only that folder, and only at its default location; save folder names overlap
between titles, so a custom or shared folder is never removed.

A title whose game writes saves inside its game folder lists those folders in
its registry `game_save_dirs` (Nations ESWC). They are kept in the saves folder
and linked from the game folder (see
[Saves in the game folder](runtime.md#saves-in-the-game-folder)), so removing
the prefix removes only the links. An uninstall that keeps saves lists any
files still in those folders as moved to the saves folder first, moves them
only once the removal is confirmed (`--yes` counts), and then refuses ("Saves
are still in the game folder") while files remain there. Files the prefix would
take with it count wherever a symlink inside the prefix leads, and in every
case-spelling of a folder name. `--include-saves` removes them with the prefix.
The snapshot does not change.

An uninstall never removes the Wine runtime, the shared downloads (DirectX,
TMLoader, Competition Patch, CoreMod, OpenAL Soft; [Settings](#settings) can clear them), a title root (`games/<id>`, which holds the title's
operation lock), or another title's files. Every title has its own root and
saves folder, and none holds another's. The action refuses
while the game is running or another operation holds the prefix, and an app
that is not ours or a symlink is reported and kept.

The guard plans and removes in one Python process; the shell only confirms and
prints, and never reads a plan back. Each folder is first renamed to a tombstone
(`.<name>.trackmania-mac-removing.<hex>`) in its own parent folder, so a removal
that stops halfway is finished by the next uninstall. Tombstones are only
recognised where the original folder would be accepted: prefix tombstones in the
title's own root, saves tombstones as `saves/.<id>.trackmania-mac-removing.<hex>`,
launcher tombstones as `launchers/<id>`. Keeping
saves never deletes a saves tombstone: it is renamed back to `saves/<id>` when
that name is free, and kept otherwise; the snapshot then reports it as `saves`. A planned
folder that is itself a mount point is kept ("is a mounted volume; unmount it
first") and left out of `removal`; a prefix or saves folder with a volume
mounted inside it is kept too, naming the mount point, before anything is
renamed. Paths are compared by device and
inode, not by spelling, because APFS is case-insensitive; removal refuses a
path or parent that changed after it was checked, a folder with another volume
mounted inside it, and any path containing a control character. For titles
other than Nations Forever, the download folder `cache/games/<id>` holds no
ownership marker, so only the pinned installer, its partial downloads and its unpacked
staging are removed, and the folder only once it is empty. When
it finishes, the snapshot shows the title as not installed.

## Dock names

The Dock names a Wine program after the app folder in its executable's path, so
every program would show as "wine". Before each Wine start that shows a window
(Play, the settings launcher, a Connect session) the CLI rebuilds
`.trackmania-mac-dock` in the title's prefix and sets `WINE_APP_BUNDLES` to it
for the patched Wine. The folder holds one `<name>.app` per display name, whose
`Contents/MacOS/wine` links to the runtime's Wine loader, and a link per
executable (lowercased, such as `trackmania.exe`) to its app. The game shows
under the title's current Game app name and its launcher under that name
followed by " Launcher", such as "TrackMania Nations Forever Launcher" (so
`rename-apps` applies to both); a
Ubisoft Connect title also names Connect's own programs "Ubisoft Connect", and
a Competition Patch title shows ModLoader as the game. Other programs, such as
installers, keep "wine". The folder is part of the prefix, so uninstalling the
title removes it. If it cannot be built, the CLI warns and the Dock shows
"wine".

## Moving from an earlier release

Earlier releases kept files in `~/Games/TMNF` and in `TMNF` folders under
`~/Library`; everything now lives in `~/Library/TrackManiaMacOS`. The snapshot
is schema 3 and carries a top-level `migration` object that says whether files
still wait to move:

```json
"migration": {
  "state": "pending",
  "reason": null,
  "from": ["/Users/me/Games/TMNF", "/Users/me/Library/Application Support/TMNF"],
  "to": "/Users/me/Library/TrackManiaMacOS",
  "partial": false
}
```

`state` is `none` (nothing to move), `pending` (the hub moves the files now) or
`blocked` (`reason` says why and what to do; nothing was moved). `from` lists
the old folders that still hold something. `partial` is `true` when an earlier
move stopped halfway: the installed apps may not work until it finishes, and the
hub and the command line say so. While `state` is not `none`, every
title has `"actions": []` and `trackmania-mac hub run` refuses, so no action can
install a second copy beside the old one.

The hub runs `trackmania-mac hub migrate` once per launch when the state is
`pending` and shows a full-window progress view in place of the title list.
When the state is `blocked` it shows the reason and a **Try Again** button.
On the command line, `trackmania-mac migrate` does the same move and exits with
status 0 when it is done or nothing needed to move, 75 when a game or another
TrackMania task is running, and 1 when the move is blocked or failed. Title
commands (`install`, `play`, `uninstall` and the others) run the move first and
refuse to continue when it is blocked. The move is skipped only when
`TRACKMANIA_MAC_ROOT`, `TRACKMANIA_MAC_PREFIX` or `TRACKMANIA_MAC_USERDATA` is
set, because those are a location you chose.

The move only renames whole folders, so nothing is copied, overwritten or
deleted inside a saves folder, and every folder exists under exactly one name at
any moment. It checks everything before the first rename: that all folders are
on the same disk, that no game is running, that the target names are free and
that the prefixes carry the project's ownership marker, current or earlier. A
journal in the data folder (`.migration.json`) records each planned rename; a
failure renames everything back, and an interrupted move resumes the next time
the hub or a command runs. Old folders are removed only once they are empty.
Locations you set with `TRACKMANIA_MAC_SUPPORT` or `TRACKMANIA_MAC_CACHE`, and a
prefix without our marker, stay where they are. A prefix from v0.1.0 to v0.3.0
moves too and gets this release's marker; run Install before you play again,
because its Game app is not converted. An old folder you replaced with a link
keeps the link and the emptied folder behind it. The move also converts the
Game app: its marker and bundle identifier (`local.tmnf.*`) become
`local.trackmania-mac.*`, and its executable (the process name) becomes
`TrackManiaMac` in place of `TMNF`; the old ones are still recognised until
then. The app keeps using its launcher's code and runtime version until the
next Update; only the paths it records change. The Settings app of the earlier
release is removed when it is ours (see the top of this page), since the hub
opens the game's launcher now.

## Titles

| Title | Install source | Starts with | Status |
| --- | --- | --- | --- |
| Nations Forever (`tmnf`) | free Nadeo download | Competition Patch and CoreMod | supported |
| United Forever (`tmu`) | pinned official retail installer; asks for a serial key | Competition Patch and CoreMod | supported |
| Trackmania (2020) (`tm-2020`) | Ubisoft Connect, which downloads and updates the game | Ubisoft Connect, then the game | supported |
| Original (`tm-original`) | the community repack zip of the installed game (kind `archive`; the hub downloads it from archive.org, trusted only through its pinned size and hash) and a 101 MB zip pack of about 24,700 community tracks; asks for a serial key | its own game executable | supported |
| Sunrise eXtreme (`tm-sunrise-extreme`) | pinned copy of the Sunrise disc image on archive.org (its setup runs silently), then the pinned official eXtreme 1.5.0 update and 1.5.1 patch, a community StarForce-free build and about 9,000 community tracks; asks for a serial key | its own game executable | supported |
| TrackMania 2 Canyon (`tm-canyon`) | pinned official ManiaPlanet trial | its own game executable | unsupported |
| Turbo (`tm-turbo`) | existing Steam game folder | its own game executable | unsupported |
| Nations ESWC (`tmn-eswc`) | pinned official free installer (you click through its setup), official 1.7.9 update and community StarForce-free 1.8.0 build | its own game executable | supported |
| TrackMania 2 Stadium (`tm-stadium`) | pinned official ManiaPlanet trial | its own game executable | unsupported |
| TrackMania 2 Valley (`tm-valley`) | pinned official ManiaPlanet trial | its own game executable | unsupported |
| TrackMania 2 Lagoon (`tm-lagoon`) | pinned official ManiaPlanet trial | its own game executable | unsupported |

A title with the `online` installer kind (Nations Forever, Nations ESWC)
offers install and, once its prefix exists, update; install also writes the app
wrappers. Each title entry's `status` is one of:

- `supported`: installs and plays; changes are developed and checked against it.
- `provisional`: installs, but its renderer, DRM, online services and complete
  gameplay have not been qualified under Wine.
- `unsupported`: listed for completeness; not expected to run yet.

Clients treat any other value as `unsupported`, and so does the snapshot for an
entry it cannot read. On an unsupported title the hub adds a short note: please
don't open an issue just to say it doesn't work; issues and pull requests that
help it run are welcome.

Each title entry also carries `link`, a related page shown under its notes, as
`{"label": "...", "url": "https://..."}`, or `null`. It comes from the
registry's optional `link_url` (https only) and `link_label` (one line, at most
60 characters), which are set together or not at all. Trackmania (2020) uses it
for the project its support is based on. The hub opens only https links.

Each title entry also carries `installerNote`, text or `null`, from the registry's
optional `installer_note` (one line, at most 300 characters, disk-image and
archive titles only). When present, the hub shows it in an alert with a first button named for the
kind ("Choose Installer…", or "Choose Archive…" for an archive title) and
"Cancel" before the import file picker opens; Cancel stops the import. The hub
picks the label from the title's `kind`, as it does the picker's text.
A title with a downloadable source has no file picker, so it shows no note.

Each title entry also carries `releaseDate`, the title's first release as
`YYYY-MM-DD` (the registry's required `release_date`; `null` only for an entry
that could not be read). The snapshot lists titles oldest release first, ties
broken by id, followed by entries that could not be read. The hub's sidebar
has three sections, each in that order: installed titles, available ones (not
installed, status supported or provisional), and unsupported ones (not
installed, status unsupported or unknown). With nothing selected it selects the
first installed title, else the first supported one.

Each title entry's `sourceSize` is the total size in bytes of the title's pinned
downloads: the installer (for a disk-image title, the disc image it can
download; for an archive title, the game archive it can download), its updates
and its overlay. It is `null` for a title whose installer kind is `archive`
and that has no `source_url`: the player brings that zip, so there is nothing
to download, and its pinned size is not counted.

Each title entry's import action is labelled by installer kind: "Copy from an
Existing Steam Install" for `steam-copy`, "Run a Retail Installer" for
`disk-image` and "Install from a Zip Archive" for `archive`. The native app
shows an archive title's import with a file picker that accepts `.zip` only,
and names the installer kind "Zip archive".

Each title entry's `trackPack` is `{"label", "size"}` for a title whose
registry entry has a `track_pack`, and `null` otherwise. `label` names the
tracks (for example `about 9,000 community tracks`) and `size` is the
download's size in bytes; neither is part of `sourceSize`, because the pack is
optional.

Action labels in the snapshot are Title Case (`Run Checks`, `Install or
Repair`); the hub builds its own status wording around them, such as
`Finished` or `Failed: reason` under an action's name.

Each title entry's `includes` lists short names of what an install adds to the
base game, derived from the registry and `config/pins.json`: the pinned
Competition Patch and CoreMod versions for a title that runs through ModLoader,
`Official patch <game_version>` (or `Official updates`) for a title with
`updates`, the overlay's optional `label` (for example `Build without
StarForce`), and the track pack's label. It is `[]` when there are none. The hub
shows them as badges under the title's status line.

`config/titles/*.json` is the sole authority for title paths, app names and
bundle identifiers; each title's prefix marker is derived from its id. The shell
reads the registry; Swift only renders the machine-readable snapshot.

## Trackmania (2020)

Trackmania (2020) (`tm-2020`, installer kind `ubisoft-connect`) is the one title
the hub does not install itself. The hub installs Ubisoft Connect into the
title's Wine prefix; the player signs in there, and Connect downloads and
updates the game. The player page is [tm-2020.md](tm-2020.md). This section
lists what differs in the contract.

**Launcher.** The title's app is **Trackmania (2020)**; its launcher is Ubisoft
Connect (the registry's `launcher_label`), so the snapshot's `launcher.label` is
`"Open Ubisoft Connect"`. An earlier release's **Ubisoft Connect** app is
removed like any Settings app. Renaming the app is not supported for this kind,
so `appNames` is `null`.

**Install notice.** `installNotice` carries the text of the sign-in notice and a
link to [About the sign-in](tm-2020.md#about-the-sign-in). Before the first
install the hub shows the notice once. It remembers the text it showed, so it
asks again only when the text changes. The command line prints the notice once at
the start of an install instead, because it has no prompt.

**State items.** `directx` and `renderer` are absent: Connect and the game use
DXVK's d3d11 and dxgi, which the runtime provides, not D9VK. In their place:

- `connect` is ready when `UbisoftConnect.exe` is in the prefix.
- `game` is ready when `Trackmania.exe` is in the game folder that Connect
  recorded for the game (`locations.gameDir`). Until then its note says to open
  Ubisoft Connect, sign in and install the game there. When Connect installed the
  game outside the prefix, the note says so and the game is not ready, because the
  hub cannot manage it.
- `openplanet` appears only when the Openplanet choice is on and the game is ready.
  It is ready when the marker in the prefix records the current `Trackmania.exe`
  and `Openplanet.dll` is in the game folder, and its note names the version. It
  never keeps Play off.

**Actions.** `install` (**Install**, or **Install or Repair** once the prefix
exists) carries `runtimeChoice` while the runtime is missing, and `openplanetChoice`.
`openplanet` (**Reinstall Openplanet**, kind `maintenance`) is offered while the
choice is on and the game is ready. `check-download` (**Check Download Server**,
kind `verify`) is always offered. `update`, `install-platform`, `install-apps`,
`import` and `install-download` are not offered: Connect updates the game, and
**Install or Repair** repairs the app. `set-defaults` and `rename-apps` are
refused, with a message that says why, because `launchOptions` and `appNames` are
`null`. `hub run TITLE openplanet` and `hub run TITLE check-download` take no
flags.

**Openplanet choice.** The registry's `openplanet: true` means the title offers
Openplanet. The choice is per install: the install sheet shows "Also install
Openplanet", ticked on a first install and preset to the current choice on
**Install or Repair**, and passes `--openplanet on|off`. Left out, the flag keeps
the current choice, which is on for a first install. The install stores the choice
in the title root (`.trackmania-mac-openplanet-choice`) and the snapshot reports
it as `openplanet.enabled`. While it is off, Play never installs or refreshes
Openplanet and the `openplanet` state item is left out.
Turning it off on **Install or Repair** while Openplanet is installed runs its own
uninstaller, `OpenplanetUninstall.exe /S` in the game's folder, and waits for it
for up to 120 seconds. If there is no uninstaller, the command says to delete
`Openplanet.dll`, `dinput8.dll` and the `Openplanet` folder in the game's folder
yourself, and stops refreshing it.

**Play.** Play starts Ubisoft Connect with the game's launch link
(`uplay://launch/5595/0`), and Connect starts the game. The Connect app opens
Connect without the link. Connect stays running in the menu bar after the game
exits. Play returns at once; a background process keeps the title's lock until
Connect and Wine exit, and **Stop Game** ends it. While it holds the lock, `sessionActive` is `true` and the hub shows **Stop
Game**; every other action returns 75. If Play is pressed while Connect is
already running, the hub does not take the lock again: the command hands the link
to the running Connect. A small helper that ships with the runtime keeps Connect's
window from redrawing behind the game, which would cost a CPU core.

**Openplanet refresh.** With the choice on, each Play checks Openplanet's version
page, and downloads and installs the new version when the game executable changed
or a newer version exists. A network, download or signature failure prints one
warning and Play goes on with what is installed; it never blocks Play. Connect
may update the game when Play starts it, so Openplanet then catches up on the
next Play.

**Downloads that are not pinned.** The Ubisoft Connect installer and Openplanet
have no fixed hash, because both vendors publish "latest" files. They are the
exception to the pinned-hash rule, and are checked as
[download-links.md](download-links.md#unpinned-downloads) describes. Everything
else the hub downloads is still pinned.

**Where files live.** Connect, its sign-in and the game are in the prefix. The
game's settings, maps and replays (the Windows Documents `Trackmania` folder)
are in the title's saves folder, `saves/tm-2020`, which an uninstall keeps unless
you choose to remove saves too. Openplanet's user data lives there too, in
`saves/tm-2020/OpenplanetNext`, linked from the Wine profile, so an uninstall
that keeps saves keeps Openplanet's plugins and settings.
Install never reads `~/Documents`: Documents is copied only while migrating an
install of the earlier project, so people without one never see the macOS
privacy prompt for it.

**Uninstall** removes the prefix, so Connect, its sign-in, the game and
Openplanet's program files go, and keeps the saves folder. **Clean downloads**
removes the cached Connect and Openplanet installers.

**Moving from Trackmania2020-MacOS.** An install made by that project
(`~/Games/TM2020`) is moved into the hub's folder the next time the hub or a
command runs, with the rules in [Moving from an earlier
release](#moving-from-an-earlier-release): the prefix is renamed into
`games/tm-2020/prefix`, so the game is not downloaded again and Connect stays
signed in, and its Documents and Openplanet folders are copied into `saves/tm-2020`.
After a successful move its app, runtime, launcher scripts, cache and logs are
deleted, but only the exact files that project makes; anything else is kept and
listed. The profile's Documents link is pointed at the saves folder, and its other
host-folder links (Desktop, Downloads, Music, Pictures, Videos) become empty
folders. The DXVK cache moves into the prefix. The title then shows **Install or
Repair**, which installs the runtime and the apps; nothing is downloaded again and
there is no new sign-in. If the Windows user name inside the prefix differs from the
current one, the move warns that you may have to sign in again and does not change it.

If the hub already has a `games/tm-2020/prefix`, or the old prefix is on another
disk or carries another ownership marker, the old install is kept where it is and
listed, and nothing else is blocked; the other project's app keeps working with it.
Only the default locations are looked for.

## Retail import

The native app uses macOS's file picker, then passes the chosen absolute path
to the backend. A retail title takes its disc image (`.iso` or `.dmg`), a
folder with the disc's files (a copy, or the mounted disc itself) or the
setup program. The backend mounts an image read-only for the whole import and
runs the one setup program (`*setup*.exe`, any case) at the top of the disc;
it stops when it finds none or more than one, so choose the `.exe` then. The
retail installer runs interactively in that title's managed prefix; choose its
game install location and the hub checks for the expected executable when
setup closes. For Sunrise eXtreme the known Sunrise disc setup runs silently, as a copy
whose last page does not offer to start the game (see "Setups without a launch
option" in `docs/runtime.md`); another setup runs unchanged, clicked through. A Steam copy takes its game folder. Steam copies are copied into the managed prefix
without following symlinks. Serial keys are entered in the game and are never
stored by this project.

A title with installer kind `archive` (TrackMania Original) installs from a zip of
the installed game, not a disc. TrackMania Original pins a copy on archive.org
(`source_url`), so the hub offers `install-download`, described below, and
`trackmania-mac import FILE` still takes a copy you downloaded yourself, which
it reads in place without copying it. Either way it checks the size and SHA-256 against the registry, unpacks the
registry's `source_archive` folder into the game folder, and then sets the
memory protection flag, patches the game executable, seeds the keyless settings
file and checks the executable. It refuses a file of the wrong size, or a game
folder with leftover files, before the track pack downloads. It runs no setup
program and no updates. See "TrackMania Original" in `docs/runtime.md`.

A retail title with pinned official updates in its registry entry (Sunrise
eXtreme) downloads and verifies them before the setup starts, so a failed
download costs no clicks. When the setup closes, the updates run silently in
order, and each one that finishes is recorded in
`drive_c/trackmania-mac-updates.done` in the prefix. An update whose own setup log, left by a run that was stopped, says it
succeeded is recorded without running it again, because an update that is
already in refuses to run. If an update stops, the
game state says the updates are not finished and the hub offers the retail
installer (or "Download and Install") again: choose the same disc or setup
file, and the import skips the setup and runs only the updates that are not
recorded yet.

A retail title may also have an overlay and files to mark with the memory
protection flag (Sunrise eXtreme: a community build without StarForce, then six
files; see `docs/runtime.md`). The import runs them after the updates and then
checks the game executable against the registry's pinned build. Until the
executable is that build, the game state says the remaining install steps are
not finished and the hub offers the retail installer (or "Download and
Install") again; that import skips the setup too and repeats only the steps
after it.

A retail title may also have a track pack (Sunrise eXtreme: about 9,000
community tracks from TM Track Exchange, a 70 MB zip on archive.org pinned by
hash; TrackMania Original: about 24,700 tracks in a 101 MB zip on archive.org, also
pinned by hash; see `docs/download-links.md`). A pack is a zip. For such a title the hub asks after the
file picker, with a checkbox that is checked by default, whether to install the
tracks too, and runs the import with `--track-pack on` or `off`; Cancel stops
the import. The backend downloads the pack with the other downloads before the
setup and, after the game's save folders are linked, unpacks only the track
files into the saves folder that the game folder's `Tracks/Challenges/Downloaded`
links to. It never replaces a file, and it records the pack in that folder, so
importing again does not bring back tracks you deleted; an import of an
installed game with the box checked adds just the pack. A failed download or
unpack is a warning: the game installs without the tracks. The command line
leaves the pack out unless `TRACKMANIA_MAC_TRACK_PACK=on` is set.

A disk-image or archive title whose registry entry pins a copy of its disc
image or game archive (`source_url`, `source_sha256` and `source_size`; Sunrise
eXtreme: the Sunrise disc image on archive.org; TrackMania Original: the
community repack zip on archive.org; see `docs/download-links.md`) gets the
`install-download` action, "Download and Install", instead of import, with no file
picker and no question about the tracks. It runs `trackmania-mac import
--download` with the track pack on: the file downloads and is verified first,
before the other downloads and the setup, and is then imported like a chosen
one. The `source_url` must end in a plain file name, which is the cache name.
It is deleted after a successful import and kept in the cache when the import
fails, so a retry does not download it again. When the game is already
installed and the import would skip the setup or the unpacking, nothing is
downloaded. Storage lists a kept archive as "<Title> game archive". From the command line, `trackmania-mac import` still takes
your own disc image or zip for such a title.

The hub keeps the sequence explicit: it offers shared-platform setup until the
runtime, prefix, DirectX and renderer are ready; it then offers import (or
`install-download`). Once
the game files are present, installing the two macOS app wrappers becomes the
next primary action.

## Diagnostics

The action **Create Diagnostics Report** (`diagnostics`, in the **⋯** menu or
the **Game** menu) is offered for every title, including before a prefix
exists, so a failed first install can still report what went wrong. It writes one zip,
`diagnostics-<id>-<stamp>.zip`, to the logs folder, and the report is meant to
be attached to a bug report. It holds:

- `summary.txt`: the project version, the runtime the title's apps use, the
  title id, macOS version, machine architecture, chip and whether Rosetta is
  present.
- `doctor.txt`: the output of `trackmania-mac doctor` for that title, with its exit
  status. A doctor that fails or runs longer than two minutes is recorded and
  does not stop the report.
- `snapshot.json`: that title's entry from the hub snapshot.
- `logs/`: up to the five most recent logs for that title only, each cut to its
  last 2 MiB. After a failed install the hub saves that install's output as
  the install log (`install.log`, or `<title>-install.log` for other titles),
  which is included the same way.

Every file has the home folder replaced by `~`, the user name by `<user>` and
the Mac's serial number by `<serial>` before it is zipped.

On success the action prints two lines, the second always last:

```text
Report form: https://github.com/vakesz/TrackMania-MacOS/issues/new?template=bug_report.yml&version=…&runtime=…&system=…&doctor=…
Diagnostics report: /Users/me/Library/TrackManiaMacOS/logs/diagnostics-tmnf-20260101-120000.zip
```

The report form link opens the bug report form
(`.github/ISSUE_TEMPLATE/bug_report.yml`) with these fields filled in, each
redacted the same way as the zip:

- `version`: the project version.
- `runtime`: the runtime the title's installed apps use, or `apps not
  installed`.
- `system`: the macOS version and build and the chip.
- `doctor`: the title, then only the doctor's `warning:`, `error:` and
  `Result:` lines and its exit status: at most 15 lines, each cut to 200
  characters. Lines are dropped from the end, with a note that the rest is in
  the report, until the whole link fits in 6,000 characters.

### Report a problem

**Help › Report a Problem…**, and the **Report a Problem…** button on the card
of a failed action, run the `diagnostics` action for that title. When it
finishes, the hub shows the zip in Finder and opens the report form link in
the browser. GitHub can't attach a file through a link, so the form asks the
reporter to drag the zip in. The hub opens only a link to this repository's
`issues/new`. The Help menu item uses the selected title; every title offers
the `diagnostics` action, so a failed first install reports the same way.
**Save diagnostics report…** in Settings writes the same zip without opening
the form.

## Settings

The hub's Settings window (TrackMania Mac › Settings, or Cmd-comma) has four
tabs: **General** (update checks), **Storage** (the space the hub can free and
the logs), **Games** (each game's launch defaults) and **About** (app version,
runtime version, license, funding support notes, project links and notice).
**TrackMania Mac › About TrackMania Mac** opens Settings directly to the About
tab. A title's page sums up its launch defaults and its controllers under
**Game settings**, whose **Change in Settings…** opens the Games tab.

### Storage

The snapshot carries a top-level `storage` object, or `null` when it cannot be
computed. Sizes are in bytes; a size is `null` when it could not be measured
quickly (a large source-build workspace, say).

```json
"storage": {
  "downloads": {"bytes": 1982400580, "items": [{"label": "DirectX June 2010 redistributable", "path": "/Users/me/Library/TrackManiaMacOS/cache/directx_Jun2010_redist.exe", "bytes": 100275120}]},
  "runtimes": {"current": "0.5.0", "items": [{"version": "0.4.3", "path": "/Users/me/Library/TrackManiaMacOS/runtime/0.4.3", "bytes": 639007885}], "inUse": ["0.5.0"], "blocked": null},
  "logs": {"bytes": 294534, "path": "/Users/me/Library/TrackManiaMacOS/logs"},
  "error": null
}
```

`downloads.items` and `runtimes.items` list exactly what the matching `clean`
removes. `error` names a part that could not be listed. `trackmania-mac hub
clean KIND` runs `trackmania-mac clean KIND`, which removes:

- `downloads`: only files the hub knows by name in the downloads folder
  (`cache`): each game's installer with its unfinished downloads and unpacked
  copy, the DirectX, TMLoader, Competition Patch, CoreMod and OpenAL Soft downloads in any version, runtime
  archives, runtime source-build workspaces (`cache/build`) and unpacked
  downloads left for more than an hour. Lock files, the session helper
  (`game-state-*.exe`), disk images being imported and any file it does not
  know stay. Everything removed is downloaded again when an install needs it.
- `runtimes`: folders in `runtime/` that carry a runtime marker and that
  neither this release nor any installed launcher uses. A launcher uses the
  runtime its `config/installation.sh` records, else the one of its own release;
  `inUse` lists them. When a launcher's settings cannot be read, nothing is
  removed and `blocked` says which launcher to reinstall.
- `logs`: every launch log and its rotated copies that no game is writing (its
  `.lock` can be locked), and every diagnostics report. Lock files stay.

Downloads and runtimes are removed holding the app lock and every game's
prefix lock with Wine inactive, so they wait for no install, update or game:
while one runs the command exits with status 75 and removes nothing. Removal
uses the same checks as an uninstall: a folder is renamed to a tombstone and
deleted only while its device and inode still match, a mount point is never
entered, and the data folder, the downloads, runtime, launcher and logs
folders themselves, every game's folders and every runtime in use are never
removed. No `clean` runs while files of an earlier release wait to move.

### Game defaults

Each title entry carries `launchOptions`, the defaults its installed launcher
records in `launchers/<id>/config/installation.sh`, or `null` when the title
has no installed apps:

```json
"launchOptions": {"windowSize": "fullscreen", "audio": "on", "x87": "on", "renderer": "d9vk",
                  "resolution": "game", "frameRate": "game", "editable": true, "reason": null,
                  "resolutionSupported": true, "presetsReady": true}
```

`windowSize` is `"fullscreen"` or `"<width>x<height>"` with each side from 1 to
65535; `audio` and `x87` are `"on"` or `"off"`. `renderer` is shown only: the
hub does not change it. `resolution` and `frameRate` are the display presets
(see [Display presets](#display-presets)). A setting the file does not record
reads as its default. The file is read without running it, and only lines in
the exact form the installer writes are accepted; otherwise `editable` is `false` and `reason`
says to reinstall the apps. A recorded value that is not valid reads as its
default, with `reason` naming it, and the next change replaces it.

`trackmania-mac hub run TITLE set-defaults` with at least one of the flags runs
`trackmania-mac defaults` for that title, which checks the values the way
`play` does and rewrites only those lines. It holds the title's prefix lock and
the app lock, so it exits with status 75 while the game runs. The change
applies the next time the game starts. Installing or updating the apps keeps
the recorded defaults; a `TRACKMANIA_MAC_WINDOW_SIZE`, `_AUDIO`, `_X87`,
`_RENDERER`, `_RESOLUTION` or `_FRAME_RATE` set in the environment of that
install wins. A launcher an earlier release installed records neither preset;
the first change adds the line.

### Display presets

`resolution` is `"game"`, `"native"` or `"retina"`, and `frameRate` is
`"game"`, `"display"`, `"60"` or `"unlimited"`; both default to `"game"`,
which leaves the game as it was before the presets existed. How the game
applies them is in [runtime.md](runtime.md#display-presets).

- `native` and `retina` apply only in full screen. At each start they set the
  game's full-screen resolution to the Mac's main display, in points or, for
  `retina`, in pixels with Wine's Retina mode on.
- `display` follows the display's refresh rate (VSync), `60` also caps the
  frame rate at 60 and `unlimited` turns VSync off. They apply only with the
  D9VK renderer.

`resolutionSupported` is `true` when the title has a settings file the
backend can change: a `game_system_config` in the text format, or the
Forever engine's file in the saves folder. A file that exists counts only when
its header is one the backend understands, so a Forever file the game wrote
with a compressed body is not supported. `presetsReady` is `true` when the
installed launcher's own code applies the presets; an older one ignores them
until Update installs the apps again. `set-defaults` refuses `--resolution`
or `--frame-rate` while `presetsReady` is `false`, and a `--resolution`
other than `game` while `resolutionSupported` is `false`.

In Settings › Games the Display section shows Mode, then Resolution (in full
screen, for a title with `resolutionSupported`), then Frame rate. Both presets
are disabled, with the reason, until the apps are updated, and the frame rate
also with a renderer other than D9VK.

### Controllers

The snapshot carries a top-level `controllers` object, the connected
controllers Wine can pass to the games:

```json
"controllers": {"devices": [{"name": "Xbox Wireless Controller", "vendorId": 1118, "productId": 2835, "transport": "Bluetooth Low Energy"}], "error": null}
```

The runtime's Wine finds controllers only through macOS IOHID and opens a HID
device only when its primary usage is a joystick or a game pad; the backend
lists those devices with `ioreg`, without starting Wine. `vendorId`,
`productId` and `transport` may be `null`. When `ioreg` fails or takes more
than about a second, `devices` is empty and `error` says why. The hub lists
these under **Game settings** and notes when macOS (the GameController
framework) sees more controllers than Wine can open; without the list it shows
the ones macOS sees. **Run Checks** (`doctor`) prints the same list and warns
about prefix settings or a DirectInput DLL in the game folder that keep
controllers from the game.

### App names

Each title entry carries `appNames`, the name of its installed Game app, or
`null` unless the Game app is installed:

```json
"appNames": {"name": "TMU", "default": "TrackMania United Forever", "custom": true,
             "game": "TMU.app", "editable": true, "reason": null}
```

`name` is the Game app's name without `.app` and `default` the registry's.
`custom` is `true` when the title's `app-name` file sets the names, including a
file that is not valid. `editable` follows the same rule as
`launchOptions.editable`, and `reason` says why the app can't be renamed, or
that a recorded name is not valid and should be reset. The snapshot does not
say whether the game is running; the hub disables renaming while it is.

`trackmania-mac hub run TITLE rename-apps --app-name=NAME` runs
`trackmania-mac rename-apps --name=NAME` for that title, which names the Game
app `NAME.app`, after removing a Settings app of an earlier release.
`--reset-app-name` runs `trackmania-mac rename-apps --reset`, which gives it the
registry's name again; a name equal to the registry's (ignoring case) counts as a reset. A name
is trimmed and must be at most 64 characters, must not contain `/`, `:` or
control characters, must not start with a dot and must not end in `.app`. It
can't be a name another title's apps have or would have, or the name of
anything else already in the apps folder. The command holds the title's prefix
lock and the app lock, so it exits with status 75 while the game runs.

The app is moved, not written again, so a Dock item usually keeps working;
then its bundle name and the path the launcher records are updated. The
name is kept in `games/<id>/app-name` in the data folder, one line. Reinstalling
the app or Update writes it under that name, and uninstalling the title
removes the file after the app. A `TRACKMANIA_MAC_APP` set in the environment
ignores the file, and `rename-apps` then refuses to run.

## Packaging and signing

Building, signing, notarizing and releasing the hub app are covered in
[building.md](building.md).
