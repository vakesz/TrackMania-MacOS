# Download links

Installers for the TrackMania games the hub installs, with where each one comes from and
how far it is trusted, kept for reference when adding or checking a title.

Adapted from
[ModTMNF's DownloadLinks.md](https://github.com/pixeltris/ModTMNF/blob/master/ModTMNF/Analysis/Docs/DownloadLinks.md)
(MIT, pixeltris). Many of these hosts are old and may go offline; check
archive.org if a link is dead. Hashes were taken from the original files.
Dates are YYYY-MM-DD.

The registry (`config/titles/*.json`) is the source of truth for URLs, sizes and
hashes; this page records origin and trust. What each community repack or overlay
contains is in [runtime fixes](runtime.md).

## Game installers

### TrackMania Nations ESWC (TMN)

- Website: http://eswc.trackmanianations.com
- Installer: http://download.nvidia.com/downloads_emea/Trackmania_Nations/TmNationsESWC_Setup.exe
  - Version 0.1.7.5 (`TmNationsESWC.exe`, 2006-01-26)
  - MD5 `25DD8F408085DBCCED1A4C1757C4080A`
  - SHA-1 `7B004BCE8C4CFD10B1997E9FF514C4388B0B9CF1`
  - SHA-256 `30873AB16E9F81645495002AA4C0416858DB91A67F314E26E6533D5FE906095B`
- Official patches, needed for online play:
  https://community.pcgamingwiki.com/files/file/1348-trackmania-nations-eswc-175-to-179-179-to-180
  - `tmnationseswc_175_to_179_setup.exe`
    - MD5 `E850B3C67A72B4FF8EFB1FAB8A655063`
    - SHA-1 `502AE12133C5030817A7DA875349756C3278E3E4`
    - SHA-256 `8F42E6B0F9058360CE497363CBCBC022FD9D4385A84606DB9B0D65A2ABCDB5F7`
    - Mirror used by the hub:
      https://archive.org/download/tm-nations-eswc-setup/tmnationseswc_175_to_179_setup.exe
      (19194902 bytes)
- The game is protected by StarForce DRM (3.07.012.005), which needs kernel
  drivers that Wine cannot run. Every official build (0.1.7.5, 1.7.9, 1.8.0) is
  protected, and the game data is encrypted inside `tmn.dat`. The hub therefore
  installs the community build below over the official one. It is unofficial,
  third-party and of unknown origin, and is trusted only through the pinned
  hashes.
- Community StarForce-free build:
  https://archive.org/download/tm-nations-eswc-setup/Win10Patch.tar.gz
  - Version 1.8.0, 67468269 bytes
  - SHA-256 `B2EC4F34A0FC1009175792F9F2E3130BDF242379235A1AD4C50019117EBB7460`
  - Contains an unpacked `TmNationsESWC.exe`, SHA-256
    `381213323695BA9E3C3E19BEAFD6E063F3A155C1034838B317C40187915B2560`
    (matches ModTMNF's DownloadLinks.md), and about 1,200 decrypted GameData
    and Resource files.
  - The hub unpacks it over the game folder, then removes `tmn.exe`, `tmn.dll`
    and `tmn.dat`.
  - After unpacking, the hub sets the NX_COMPAT flag on `TmNationsESWC.exe`,
    `binkw32.dll` and `unicows.dll` (see "Memory protection flag" in
    [runtime fixes](runtime.md)), which gives the executable SHA-256
    `3D5FE22A4EEFF7D0C7B11AAFC0CCBF5610ADAC1DA79260FEEDBF60AB12593764`. It then
    adds the particle patch (see "Nations ESWC particle speed patch" in
    [runtime fixes](runtime.md)). The installed executable's SHA-256 is therefore
    `822DEF6627F020035EF0819CF9F85493E952A2EFB450D23770B330311AD8109D`, not the
    archive's `381213...2560`.
  - Like every Windows program in a Wine prefix, the game can read and write
    your files through Wine's Z: drive. The pinned hash is the only check on
    this unofficial executable.

### TrackMania Nations Forever (TMNF)

- Website: https://www.trackmaniaforever.com
- Installer: https://nadeo-download.cdn.ubi.com/trackmaniaforever/tmnationsforever_setup.exe
  - Version 2.11.26 (`TmForever.exe`, 2011-01-28)
  - MD5 `2A36D70989F94BA9369993749FF20640`
  - SHA-1 `23388798D5C90AD4A233B4CD7E9FCAFD69756978`
  - SHA-256 `2F659138ED4409DA404970841E18F03D29921BEAF6A424824C8312DDB20F6355`
  - Changelog: http://www.tm-forum.com/viewtopic.php?t=19288

### TrackMania United Forever (TMUF)

- Player portal (stats, download link): https://player.trackmania.com
- Steam store: https://store.steampowered.com/app/7200/Trackmania_United_Forever
- Installer: http://files.trackmaniaforever.com/tmunitedforever_setup.exe
  - The hub fetches this over http because the vendor offers no https for it.
    Integrity comes from the pinned SHA-256 and size below, not from the
    transport: a hostile endpoint can withhold the file or waste bandwidth,
    but a substituted file fails the hash check and is not run.
  - Version 2.11.26 (`TmForever.exe`, 2010-03-15)
  - MD5 `B9D749B4718B480C1F76196DB90970BD`
  - SHA-1 `C5E45181D9BFD96254616EC3C8C896DBDE7D3B23`
  - SHA-256 `F8A4D09C64D65BE271C0346F5B0E41529CB25EB8C605D4602D0F34F27FB1355F`
  - Changelog: http://www.tm-forum.com/viewtopic.php?t=19288
### TrackMania Sunrise eXtreme (TMSX)

Not a Stadium game, listed here because the hub pins its disc image, updates
and community build. The hub installs Sunrise from the Sunrise disc
(`TmSunriseSetup.exe`, installs to `TrackMania Sunrise`): a copy it downloads
(below), or your own disc image through `trackmania-mac import`. It knows one retail setup,
"TrackMania Sunrise 1.4.6" (Inno Setup data 5.0.4), 531070585 bytes, SHA-256
`32915279F744B68B4AB545890CD10B3D22A1C66AFC08C6389F73F9EA35B2169B`, and runs a
copy of it without its last page's option to start the game (the title's
`source_patch`); any other setup runs unchanged.

- The disc image the hub downloads when you install Sunrise eXtreme (the
  title's `source_url`) is `TM-Sunrise.iso` from a copy of the Sunrise disc on
  archive.org (https://archive.org/details/TMSunrise):
  https://archive.org/download/TMSunrise/TM-Sunrise.iso
  - 713338880 bytes
  - SHA-1 `99E7BFC5474ABF5C00C24C34270EA781494FAAA1`
  - SHA-256 `0347B2CAAB9D77155D89E5AF278152B8F8349C17E92C5AD0B22B9DBC728AE667`
  - A third-party upload, downloaded only when you install the game from the
    hub (or run `trackmania-mac import --download`), and trusted only
    through its pinned hash. It holds the known retail `TmSunriseSetup.exe`
    above. The hub deletes it after a successful import. The game still needs
    a CD key.

- eXtreme was a free expansion update for Sunrise. The official updates are no
  longer on a Nadeo host. The hub downloads them from a community mirror on
  archive.org (https://archive.org/details/tm-sunrise-extreme-update), which is
  unofficial and trusted only through the pinned hashes:
  - `TmSunriseExtreme_update.exe`, "TrackMania Sunrise Extreme 1.5.0" (Inno
    Setup, setup data 5.1.2):
    https://archive.org/download/tm-sunrise-extreme-update/TmSunriseExtreme_update.exe
    - 417826835 bytes
    - SHA-1 `F3D59B269A6AEF167BA095548AD424C3425E5EEF`
    - SHA-256 `179E8D5D2437FF25D92A5FE840BD798DF7B5522F7189A4A48E1B7FDA8E097844`
    - Its setup script reads the Sunrise install from the `TmSunrise_is1`
      uninstall key and expects Sunrise version 0.1.4.6. A retail disc with an
      older build may first need an official Sunrise patch; this has not been
      checked.
  - `TmSunriseExtreme_150_to_151.exe`, "TrackMania Sunrise 1.5.1" (Inno Setup,
    setup data 5.1.10):
    https://archive.org/download/tm-sunrise-extreme-update/TmSunriseExtreme_150_to_151.exe
    - 21567628 bytes
    - SHA-1 `605DB655F6F7AF025DD8709C155CC80205660677`
    - SHA-256 `9E456A76C39F9E528E831512A94C640E58C266190A5BDB6820E2E2A0D70A0F21`
  - Both ship `tms.exe`, `tms.dll` and `tms.dat` or `tms.msg`: the game is
    protected by StarForce, which Wine cannot run. Both run with the silent
    Inno Setup switches after the retail setup.
- The same archive.org item has `TrackmaniaSunriseExtreme_Win10Patch.zip`
  (135814066 bytes, SHA-256
  `DE3EC4CCE962BA2D1283BB37FB7458C53BE684355FADAF79BCAB597D3411F883`), which
  the hub unpacks over the game folder after the updates (the title's
  `overlay`). It is an unofficial build of unknown origin, trusted only through
  its pinned hash. What it contains and what the hub skips is in
  [runtime fixes](runtime.md#sunrise-extreme-without-starforce).
- The track pack the import offers (the title's `track_pack`) is
  `CustomChallengesTMSX.zip` from another archive.org item:
  https://archive.org/download/tmsx-portable/CustomChallengesTMSX.zip
  - 70062938 bytes
  - SHA-1 `1CF08AA3218A80378B597ABFD45B796765516E1F`
  - SHA-256 `3C34C28B4DD195064663B85D40457880164FA354DDE02691E20334A92BAB3ABF`
  - Tracks made by players and shared on TM Track Exchange, archived by a third
    party. It is unofficial and trusted only through its pinned hash.
  - 9,116 entries. The hub unpacks only the 8,975 `.Challenge.Gbx` files (any
    case) under `Downloaded/`, keeping their folders such as `RACE/Island/TOP500`,
    into the saves folder's `GameData/Tracks/Challenges/Downloaded`. It skips the
    other files there (web pages, videos) and the `www.trackmania-design.de`
    folder.
- Plain Sunrise is not in the hub: see "Why plain Sunrise is not offered" in
  [runtime fixes](runtime.md).

### TrackMania Original (TMO)

Not a Stadium game, listed here because the hub pins its game archive and
track pack. The hub downloads the repack for you from archive.org (the
title's `source_url`).

- Game archive, "TrackMania Win10 Community Repack". The origin is
  https://www.myabandonware.com/game/trackmania-gcf, which the hub links (the
  title's `link_url`). The hub downloads it from a copy in the archive.org item
  `trackmania-original-win10-community-repack`:
  https://archive.org/download/trackmania-original-win10-community-repack/TrackMania_Win_EN_Win10-Community-Repack.zip
  - `TrackMania_Win_EN_Win10-Community-Repack.zip`, 428723317 bytes
  - SHA-256 `123d63fc4e68c631314c3782ec4e7b030e07dc4260f2e0ff5c73cbc874cf214a`
    (the title's `source_sha256` and `source_size`)
  - It is a zip of an already installed game folder, made by a community
    repacker. It is unofficial, and the archive.org copy is a third-party
    upload trusted only through its pinned hash.
  - What the repack contains and what the hub leaves out is in
    [runtime fixes](runtime.md#trackmania-original).
- Not used by the hub: the retail disc image and the cracks in the archive.org
  items `TMORIGINAL` (https://archive.org/details/TMORIGINAL), `trackmania-original`
  and `tmarc`, which hold only StarForce-protected retail files or a crack of them.
- tmarc installers (`TrackmaniaSetup.exe` 1.0, `TrackMania_PowerUp_Setup.exe` 1.2.5,
  `tmoriginal_frompowerup_setup.exe` 1.5.0, `tmo_150_to_152_cd.exe` 1.5.2): every
  executable is StarForce-protected, so they are not usable.
- The track pack the import offers (the title's `track_pack`) is
  `TrackMania Original Exchange tracks.zip`, in the same archive.org item as
  the repack:
  https://archive.org/download/trackmania-original-win10-community-repack/TrackMania%20Original%20Exchange%20tracks.zip
  - 100777607 bytes
  - SHA-256 `d4ab3249425bf728aaefa933aeb3f11aa861eebd28d6d8ec7556e85f432ed33b`
  - A faithful repack as a zip of the earlier RAR from the archive.org item
    `track-mania-original-exchange-tracks`, with names stored as NFC UTF-8.
    The root folder is "TrackMania Original Exchange tracks". It is unofficial
    and trusted only through its pinned hash. The hub keeps it as
    `TrackMania-Original-Exchange-tracks.zip` in its cache.
  - 25322 entries, 24698 of them `.Challenge.Gbx` files; 11 of those have
    names that start with a dot and are skipped. The hub unpacks the other
    24687 into the saves folder's `GameData/Tracks/Challenges/Downloaded` and
    skips the rest. The tracks it unpacks are about 129 MB.
- See [TrackMania Original](runtime.md#trackmania-original) for what the import does.

## Unpinned downloads

Trackmania (2020) installs two programs whose vendors publish a "latest" file
that changes without notice, so the registry and `config/pins.json` cannot pin a
hash for them. They are the only downloads in the hub that are not pinned.
Everything else on this page is trusted only through a pinned size and hash.

The hub checks these two before it runs them. The download must come over https,
and every redirect too, from a host on a short list in
`src/python/trackmania_mac/install/unpinned.py`; the file must be a Windows
program; and, for a vendor that signs its installer, its Authenticode signature
must verify and name the expected publisher. A file that fails any check is not
run. The check is in `src/python/trackmania_mac/install/authenticode.py`:

- It needs exactly one signer, a SHA-256 or stronger image hash that matches the
  file, a valid RSA signature, and a signer whose certificate allows code signing
  and whose organisation is on the expected list.
- Ubisoft's signing certificate is valid for only a few days, so the time that
  counts is the RFC 3161 timestamp. The timestamp must be signed by a certificate
  that allows time stamping, cover this signature, and fall inside the signing
  certificate's validity.
- The signer and the timestamp authority must both chain to a pinned root at the
  time of the timestamp. The root, Microsoft Identity Verification Root
  Certificate Authority 2020, is not in macOS's trust store, so the hub carries it
  as `config/trust/microsoft-identity-verification-root-2020.cer`. It comes from
  https://www.microsoft.com/pkiops/certs/Microsoft%20Identity%20Verification%20Root%20Certificate%20Authority%202020.crt
  and its SHA-256 is
  `5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270`.
- Revocation is not checked.

- Ubisoft Connect installer: https://static3.cdn.ubi.com/orbit/launcher_installer/UbisoftConnectInstaller.exe
  - From Ubisoft; the hub installs it silently into the title's own Wine prefix.
  - Why unpinned: Ubisoft replaces this file with each Connect release, and a
    pinned hash would stop the install within weeks.
  - Expected signer: `UBISOFT ENTERTAINMENT INC.` (organisation), issued through
    Microsoft Trusted Signing: Microsoft ID Verified CS AOC CA 03, then Microsoft
    ID Verified Code Signing PCA 2021, then the pinned root above.
- Openplanet installer: https://cdn.openplanet.dev/builds/next/OpenplanetNext_VERSION.exe
  - Which VERSION is current is read from https://openplanet.dev/download/next.
    That page is only parsed, never run, and `openplanet.dev` is allowed for it
    alone.
  - Why unpinned: Openplanet ships a new build for most game updates, and the hub
    refreshes it before Play, so the hash cannot be known in advance.
  - Not signed: the installer has no Authenticode signature, so it is trusted
    only through https, the host list and the "Windows program" check. This is a
    labelled exception in `tests/test_supply_chain.py`. The residual risk is
    accepted: whoever compromises `cdn.openplanet.dev` (or a certificate
    authority for it) before a refresh gets unsigned code run in Wine, in
    exchange for the hub being able to refresh Openplanet at all, since its
    builds are unannounced and a pinned hash would stop the refresh within
    weeks.
  - Only installed when you leave "Also install Openplanet" on.
- The game itself is not downloaded by the hub. Ubisoft Connect downloads and
  updates it from Ubisoft's servers; **Check Download Server** tests whether your
  network reaches them (see [Trackmania (2020)](tm-2020.md#troubleshooting)).
- The hub never reads `~/Documents` while installing. Settings, maps and replays of
  an install made by Trackmania2020-MacOS are copied only while its install is
  moved into the hub's folder.
