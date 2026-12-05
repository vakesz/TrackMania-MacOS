# Runtime fixes

The runtime and its patches are shared by every title the hub installs. Some
sections below apply only to Nations and United Forever, because they depend on
`TmForever.exe`, the Competition Patch or a pinned Creative OpenAL library; each
of those says so on an "Applies to" line. The Wine, D9VK and x87sidecar patches,
the renderer settings and the session helper apply to all titles.

All active patches live under `patches/`. The build applies them in filename
order to the exact revisions in `config/sources.json`.

| Patch | Purpose | Regression coverage |
| --- | --- | --- |
| Wine 0001 | Lower legacy `texm3x3` instructions without changing eye-vector magnitude | Separate SPIR-V translation regression; Wine GPU path still needs qualification |
| Wine 0002 | Isolate multimedia timer state from the shared winmm lock | Direct multimedia-timer concurrency, reentry, cancellation and restart probe |
| Wine 0005 | Avoid a wineserver round trip for empty alertable yields on Darwin while preserving APC delivery | 32-bit and 64-bit alertable-wait probes |
| Wine 0006 | Accept legacy HLSL function targets used by Nations Forever materials | Shader probes |
| Wine 0007 | Honor the legacy D3DX compiler flag | Shader probes; material appearance requires a manual game check |
| Wine 0008 | Start x87sidecar through a cooperative per-process handshake | 32-bit and 64-bit precision probes |
| Wine 0009 | Disable audio capture on macOS, so the game never opens a microphone | Audio probes |
| Wine 0010 | Preserve certificate rejection errors and report WinHTTP secure-failure callbacks | Sync/async local TLS controls and rejection cases in isolated DLL overlays, both architectures |
| Wine 0011 | Preserve unignored certificate errors and prevent reuse under a different validation policy | Combined-error, pool-policy and fault-injected lifetime checks, both modes/architectures |
| Wine 0012 | Compile SM2/SM3 loops bounded by an int uniform to `rep i#`, with the uniform in an integer register the game sets, so the car-skin vertex shader compiles | Shader probes |
| D9VK 0003 | Correct promoted volume-texture destination slice stride | Manual GPU volume red/green and packed-format readback probe; no automated test |
| D9VK 0004 | Preserve the eye vector in `texm3x3vspec` | Manual GPU volume/cube reflection check; no automated test |
| MoltenVK 0001 | Reuse the dependency sources supplied in a source release | Source archive preparation |
| x87sidecar 0001 | Scoped PC24/PC53 arithmetic and float-store rounding within a binary64-backed implementation, ported to 052944f | Bit-exact numeric, allocator, host-state and interruption probes |
| x87sidecar 0002 | Skip the scoped FPCR write when the guest rounds to nearest and the host FPCR already gives the same results | The same probes in all translator modes |
| x87sidecar 0003 | Skip the f32 operand check for values loaded from a 32-bit float | The same probes in all translator modes |
| x87sidecar 0004 | Run PC24 IR runs in native single precision, falling back to the exact body on any out-of-range value | The same probes with the fast bodies on and off (`X87_PC24_RUNS=0`) |
| x87sidecar 0005 | In those single-precision bodies, read a register still in its 80-bit slot directly when it holds a normal f32 value or a zero, and give runs with one arithmetic operation a fast body too | `test_pc24_slot_reads` (every 80-bit encoding class read from a slot, against exact-rational results) in all translator modes |
| x87sidecar 0006 | Add a PC24 switch (`TEST_PC24=1`) to upstream's cross-reply exactness test, so `fild m64` values kept exact through those single-precision bodies are checked | `test_x87_cross_reply_exact` under PC24 in all translator modes |

The filename gaps are intentional. D9VK's two build patches were superseded by
the pinned upstream update. Rejected experiments are not included in releases.

The shader-profile probe also checks VS 1.1 declaration lengths; the former two
failures were in the test parser. It has 38 profile cases against the tested
Wine compilers and native SDK 30, including a vs_2_0 loop bounded by an
int uniform, the form used by the car-skin light loops. That case checks for
`rep` on the uniform's INT4 register and native's `{n, 0, 1, 0}` default. Explicit
effect-target selection is corrected, but Wine's existing FX2 PixelShader
assignment emission still blocks full effect output. That limitation is not
hidden by the profile or GPU tests.

## Numeric limits

Applies to: every title, because x87sidecar is on by default for all of them
(`TRACKMANIA_MAC_X87=off` turns it off). The physics checks use `TmForever.exe`, so they
cover the Forever games only.

Since 0b7c5e5 the translator keeps x87 registers in their native 80-bit layout
between translated runs and converts a slot to binary64 only where an
instruction reads it as binary64. Arithmetic inside a run is binary64-backed.
The verified PC24/PC53 rounding and float-store fixes do not provide general
80-bit arithmetic or exponent retention. Patch 0004's single-precision bodies
only run when every value is exactly an f32 and every result stays in the f32
range; anything else continues in the exact binary64 body, so they compute
the same results.
Since 052944f an `fild m64` value that a run only stores with `fistp m64` or
leaves on the stack keeps its integer bits in place of a binary64 value; 0004's
bodies narrow and widen those bits exactly or leave for the exact body, so the
integer still comes out bit for bit. Patch 0006 makes upstream's test check that
under PC24.
Patch 0005 reads a slot that holds anything other than a normal f32 value or a
zero through the exact body as well. A possible follow-up would write the
80-bit value straight into the slot when a run ends its reply, instead of
leaving binary64 for the reply-end conversion (about 36 instructions on the
hottest ESWC block); it changes the exact body and is not done.
In the ESWC replay benchmark 0005 left the average unchanged (68.2 fps
before and after, 1280x960, Cpu/Gpu synchro 3 Frames); frame times were
slightly smoother (worst frame 25 ms against 31 ms).
PC64 remains an approximation; extreme underflow/overflow chains, full x87
status-word exceptions and unmasked traps are not qualified. A value lost from
the internal representation cannot be recovered by rounding its final store.

Full80 state is a separate architecture project. Each additional game still
needs physics/replay validation; stock Rosetta is a comparison, not an assumed
full80 correctness fallback. Scoped helper tests preserve FPCR and NZCV and
retain/accumulate FPSR sticky flags. Signal-storm results establish stability
against that sample's unstressed baseline, not complete context equivalence.

## Settings that matter

`config/dxvk.conf` enables asynchronous shader compilation, dynamic-buffer
caching and device-local constants, and limits the frame queue to one frame.
Direct buffer mapping is already enabled by the pinned D9VK default. There is
no forced presentation interval, so the game's vsync setting applies unless the
hub's Frame rate preset sets one (see [Display presets](#display-presets)). Shader
caches persist in the Wine prefix. Diagnostics are off during ordinary play.

Async compilation can skip draws whose pipelines are not ready, temporarily
omitting geometry or effects instead of blocking the render thread. Dynamic-buffer
caching requests host-cached memory for host-visible buffers and drops their
device-local requirement. Device-local constants request a Vulkan memory property,
not dedicated VRAM on Apple Silicon's unified memory. Neither flag establishes
what memory type MoltenVK will choose or proves that this game runs faster.
The remaining tuning overrides are retained pending controlled frame-time and
visual comparisons, including the latency/throughput tradeoff of a one-frame queue.

With the D9VK renderer, wined3d runs with `renderer=gdi` (its no-3D adapter).
Nations Forever and its launcher call `DirectDrawCreateEx` during startup, and Wine's
ddraw would otherwise create a wined3d OpenGL adapter that nothing renders
with. That GL context work, spread over the main thread and the network-check
splash thread, crashed about half of all launches under Rosetta. The 32-bit
thread resumed in 64-bit mode at a 32-bit function entry, or the reverse in
Wine's syscall thunk, always right after the GL vendor probe. Ten launches with
the no-3D adapter showed no crash, and the game only needs ddraw for its 2D
startup windows. Set `WINE_D3D_CONFIG` to add other wined3d options; the
renderer setting is prepended.

The game and launcher use Wine's patched `d3dx9_30`, `d3dx9_31` and `d3dx9_43`
compilers, including when CoreMod redirects shader compilation from one to
another. `d3dx9_43` loads `d3dx9_31` for the legacy-compiler flag CoreMod uses,
and Microsoft's DirectX installer replaces `d3dx9_31` with a native copy. That
installer can replace Wine DLLs, and `wineboot --update` does not put them back,
so installation copies the three files from the runtime into the prefix
explicitly and Play overrides them to the Wine copies. Other d3dx9 versions stay
as the installer left them. CoreMod 1.0.12 ships its own `d3dx9_31` and
`d3dx9_43` copies; the by-name overrides still route both to Wine's builtins.

Prefix setup skips optional Mono and Gecko downloads. DirectX setup treats
.NET as unavailable because the games use the native components. Setup also points
the Windows profile folders (Desktop, Downloads, Music, Pictures, Videos) into
the prefix instead of the real macOS home, and keeps Documents on the game's
own UserData, so the game never trips a macOS privacy prompt for folders it does
not use. The game's old installer can hang while exiting under WoW64/Rosetta.
Installation waits for its log to confirm successful installation and
deinitialization, then allows ten seconds for shutdown before stopping that
prefix. A partial installation does not qualify for this workaround and is
retried on the next install.

The same shutdown weakness can leave a game process alive after you quit,
holding the Wine virtual desktop on screen as a black window. `src/c/session.c`
runs inside the selected prefix and tracks retained Windows process handles,
exact executable file identities, job accounting and prefix-local snapshots.
It does not search the host process list by executable name.

Audio and launcher-specific registry setup share the host's 300-second startup
budget. Once a watched process is observed, there is no race-duration deadline.
Settings sessions watch both launcher and game paths. Virtual desktops have
unique session names. Without a virtual desktop, Wine starts its own
`explorer.exe /desktop` for the first game window inside the session's job; the
helper accepts only the runtime's exact explorer image started by a watched
process, and asks it to close after the game exits. Unknown descendants,
incomplete observations or a stuck desktop produce an uncertain result rather
than a job-wide kill.

After the last watched process exits, the helper waits two seconds for a
handoff before reporting. It skips that wait only when the launch root has
exited, the job has no active process, a fresh job accounting read matches every
process it observed, and nothing is unrecognized. A failed accounting query,
desktop close, or live job process keeps the full wait.

For a title with the Competition Patch, a settings session also names the
game's own `TmForever.exe` for redirection. When the launcher starts that file,
the helper reads the new process's command line from its PEB (Wine has no
`ProcessCommandLineInformation`). Unless an argument starts with `/bench` or
`/list_benchs`, the launcher's benchmark switches, it stops the process, gives
the launcher the two-second window to exit, and reports `redirected` if every
job process is still recognized. The supervisor then shuts the prefix down as
after a normal exit, and `configure`, still holding the prefix lock, runs `play`.
So the launcher's Play gets Competition Patch and CoreMod as the Game app does.
A command line that cannot be read leaves the game running as before. Wine does
not honour Image File Execution Options `Debugger`, and ModLoader starts its own
copy of `TmForever.exe`, a different file, so it is never redirected.

Wine's console host is recognized only by native System32 path/file identity,
byte equality with the bundled reference, and a retained parent in the same
job. Only its completed zero-status lifecycle is exempt from unknown-child
handling; a namesake or modified image is not trusted as infrastructure.

Wine's `services.exe` starts some services on demand, outside the job, while a
game runs, such as `lsass.exe` seen during a United Forever session. Such a process
is recognized only when its image is in native System32 and byte-equal to the
runtime's own copy, and its retained parent is the verified `services.exe` that
was already running when the session started. Anything else still running
outside the job makes the result uncertain, as before. Rules:
`src/c/session_infrastructure.h`.

`src/python/trackmania_mac/session/supervisor.py` preserves the reported unsigned Windows exit status before
cleanup. A validated completed session permits bounded, prefix-specific
wineserver shutdown; `stop` is the explicit user-authorized version of that
operation. Timeout or interruption before completion terminates only the host
helper, leaving a possible game alive. Use `make stop` if the window remains.
Known exception-status exits are reported as such, not inferred from a timeout.

Controlled Wine fixtures exercise these handoffs and cleanup rules. They do not
replace qualification with the real TMLoader, original launcher and game.

CoreAudio is enabled. The audio probes check device enumeration and
DirectSound playback cursor progress for stereo and mono buffers, plus 3D
buffer/listener state updates and deferred commits.
These are API and timing checks, not proof of audible output or correct positional
mixing. Listen in game to verify those. x87sidecar runs
with FMA contraction and fast rounding disabled. It uses cooperative attachment;
no system Rosetta files, privileged service or debugger entitlement is needed.

### Competition Patch and CoreMod downloads

Applies to: Nations and United Forever. Competition Patch 2.0.1, CoreMod 1.0.12
and the TmForever 2.12.0-compat program are each downloaded from their own
upstream zip, pinned by zip SHA-256 and main-file SHA-256 in `config/pins.json`
(keys `tmcomp_*`, `coremod_*` and `tmforever_*`). Competition Patch comes from
donadigo.com; CoreMod and TmForever come from tomashu.pages.dev, TMLoader's
product servers.

The TMLoader 1.0.3 bundle supplies only the TMLoader app files (`TMLoader.exe`,
`sciter.dll`, `ShimRun.exe` and `ui/`). Its bundled `database/TmForever/products/`
is skipped, and the installer writes TMLoader's `description.yaml` files at
product and version level itself.

Cached downloads are named `ModLoader-<Slug>-<version>.zip`, for example
`ModLoader-CompetitionPatch-2.0.1.zip`, `ModLoader-CoreMod-1.0.12.zip` and
`ModLoader-TmForever-2.12.0-compat.zip`. `clean downloads` and the storage view
know them.

An existing 1.5.3 install upgrades through the normal update step, which
replaces the whole ModLoader directory atomically. Mods or profiles added inside
the TMLoader directory are lost, as before. Saves and the game install are not
touched. `doctor` and `status` also print the CoreMod version.

Competition Patch 2.0 validates finished runs with an online server, so playing
needs a working internet connection.

### OpenAL

Applies to: Nations and United Forever. Only a title whose registry entry sets
`creative_openal_sha256` gets this replacement.

Both games play their sound through `OpenAL32.dll` in the game directory. They ship
Creative's OpenAL router with its `wrap_oal.dll` software mixer, which on macOS 27
keeps a real-time thread busy for much of a core and lowers race frame rates.
Both ship the same Creative `OpenAL32.dll`, so both entries pin the same hash.
`make install` replaces it with OpenAL Soft's official 32-bit `soft_oal.dll`
(pinned version and SHA-256), keeps the original as `OpenAL32.creative.dll` and
puts OpenAL Soft's license beside it as `OpenAL32.COPYING.txt`. OpenAL Soft runs
with its defaults: its resampler and HRTF settings change its own mixing cost by
a few percent of one core at most, on its own thread. An `%AppData%\alsoft.ini` in
the prefix still applies. Wine's CoreAudio driver reports every output device as
speakers, so OpenAL Soft's automatic HRTF never turns on for headphones; for
binaural sound on headphones, put `stereo-encoding = hrtf` under `[general]` in
the prefix user's `AppData/Roaming/alsoft.ini`.

`TRACKMANIA_MAC_OPENAL=creative make install` restores Creative's library; later installs
and updates keep that choice until `TRACKMANIA_MAC_OPENAL=soft make install`. A different
`OpenAL32.dll` placed there by the user is left unchanged. Only a library
whose hash the title registry pins (`creative_openal_sha256`) is replaced; other
titles keep the OpenAL they ship.

### Launcher and first launch

Applies to: Nations and United Forever. Both start `TmForeverLauncher.exe` and
`TmForever.exe`.

The original graphics launcher receives a known Nvidia PCI identity (GeForce
8800 GT) for that executable only. The wined3d renderers read it from the
launcher's per-application registry keys; D9VK reads it from the
`[TmForeverLauncher.exe]` section of `config/dxvk.conf`. The launcher looks the
GPU up in `GfxDevicePerfs.txt` by PCI ID. Apple GPUs are not listed, so without
the spoof it starts `TmForever.exe /bench`, which does not complete under
Rosetta, and its older adapter probing could crash. The game keeps its actual
renderer identity. The launcher runs with the same environment as the game, so
a benchmark started from it inherits the D9VK settings and x87sidecar. Its Play
button is redirected to Play (see the session section above).

Sunrise eXtreme's 2005 launcher, `TmSunriseLauncher.exe`, does the same lookup.
Its benchmark completes, but it would open "Your video card performance has not
been found" on first start, so that launcher is told it has a GeForce 7800 GTX
(`10DE 0091`), the fastest card in its list, the same two ways:
`LAUNCHER_GPU_SPOOF` in `trackmania_mac/session/supervisor.py` and the
`[TmSunriseLauncher.exe]` section of `config/dxvk.conf`, which must agree.

The first launch shows the game's own "Network check" dialog, which confirms the
peer-to-peer firewall test, followed by the account screen. Both are the
game's normal first-run behavior and are remembered in the SystemConfig.
Windows opened by the game are ordinary macOS windows; check behind other
windows if a launch seems silent.

### Display mode, icons and initial settings

Applies to: every title, except that the initial settings file
(`config/game-settings.json` and `Default.SystemConfig.Gbx`) is seeded only for
Nations and United Forever, the titles with `TmForever.exe` as `game_exe`, and
for titles whose registry entry sets `game_system_config` (Nations ESWC,
Sunrise eXtreme and TrackMania Original, see
[Nations ESWC settings](#nations-eswc-settings)).

By default the launcher runs the game directly, so it uses the display mode set
in TrackMania Settings (fullscreen or windowed, at the chosen resolution).
`TRACKMANIA_MAC_WINDOW_SIZE=WxH` instead runs it inside an explorer virtual desktop of
that size; the desktop's title bar shrinks the drawable below the requested
height, which clips the bottom of the game's fixed-size menu, so the direct
launch is the default. Fullscreen uses the primary display; on multiple monitors
set the game's resolution to the primary's.

### Display presets

Applies to: every title for the frame rate with the D9VK renderer; for the
resolution, the Forever titles and titles whose registry entry sets a
`game_system_config` (Nations ESWC, Sunrise eXtreme, TrackMania Original).

The hub's Resolution and Frame rate presets (`TRACKMANIA_MAC_RESOLUTION` and
`TRACKMANIA_MAC_FRAME_RATE`, see `docs/hub-app.md`) are applied by
`play_target` in `src/shell/lib/commands/play.sh`, under the prefix lock it
already holds. Each step only warns when it fails, and the game still starts.
At their default, `game`, nothing is written: no settings file, no Retina
mode and no D9VK config of its own.

Resolution. The Wine Mac driver never changes the display mode, so the one
full-screen size that fills the screen is the display's own. With
`native` or `retina` and full screen, Play (not the Settings app) runs
`trackmania_mac.install.display_config`, which reads the main display's
current mode from CoreGraphics, in points for `native` and pixels for
`retina`. It writes that size as ScreenSizeFS and sets FullScreen in chunk
0x0B013001 of the title's `Default.SystemConfig.Gbx`: the text file in the
game folder for `game_system_config`, or the Forever file in the saves folder
(`<user_subdir>/Config`). The field order is GBX.NET's CSystemConfigDisplay.

- It walks every chunk by its length and refuses a file it does not fully
  understand: another header, a compressed body (`BUCR`), a chunk without the
  skip marker, lengths that do not add up, a missing or repeated display
  chunk, or bytes after the end. A refused file is not written.
- Every other byte stays the same; in the text format the two chunk lengths
  that cover the changed values are recomputed. Sunrise eXtreme's registered
  key and the master-server login in the same file are never changed, printed
  or logged.
- The first write keeps the original as
  `Default.SystemConfig.Gbx.trackmania-mac-backup` beside it and never replaces
  an existing backup. The new file is written beside it and renamed into place.
- While the preset is not `game`, it replaces the full-screen size the game
  or TrackMania Settings chose at every start.

`retina` also sets `RetinaMode` to `y` in `HKCU\Software\Wine\Mac Driver`
(the supervisor's `--retina on`). Only when that launch actually wrote the
value does it create the marker `.trackmania-mac-retina` in the prefix, so a
`RetinaMode` the user set stays theirs. Any other choice (`--retina off`)
removes `RetinaMode` only when the marker is there and the value is still
exactly `y`, and then removes the marker; a value the user changed since is
left as it is (only the marker goes), and without the marker nothing is
written. The Mac driver reads this
value only from that key and expects every process in the prefix to agree, so
after a change the supervisor waits for the prefix's wineserver to exit before
it starts the game.

Frame rate. With the D9VK renderer, a value other than `game` makes Play use
`.trackmania-mac-dxvk.conf` in the prefix, written by
`trackmania_mac.session.dxvk_config` from `config/dxvk.conf` with these lines
before its first `[executable]` section:

| Preset | Options |
| --- | --- |
| `display` | `d3d9.presentInterval = 1` |
| `60` | `d3d9.presentInterval = 1`, `d3d9.maxFrameRate = 60` |
| `unlimited` | `d3d9.presentInterval = 0` |

A `DXVK_CONFIG_FILE` set in the environment wins, with a warning. Whether
`display` reaches 120 Hz on a ProMotion display depends on MoltenVK and the
Mac driver and has not been measured.

The two apps carry the game's own icon, extracted at install time from the
installed `TmForever.exe` by `src/python/trackmania_mac/app/icon.py` using Python's standard library,
sips and iconutil. Malformed or unsupported icons fall back to generic app artwork
without blocking installation. Nothing of Nadeo's is stored in this repository.

`config/game-settings.json` describes the initial graphics preset.
`src/python/trackmania_mac/build/game_profile.py` generates only display and opponent chunks in a GBX
SystemConfig file, with no player profile, account or network fields. Existing
profiles are never replaced. The chunk formats are documented by
[GBX.NET](https://github.com/BigBang1112/gbx-net/tree/master/Src/GBX.NET/Engines/System).
The generator names documented fields and labels unknown ones; the TMF shader
quality field is inferred from the later display layout. It validates required
types, integer encoding limits and preset enum ranges, not every setting the
game may accept. Offline tests check chunk structure and unchanged default bytes.

### Nations ESWC settings

Applies to: titles whose registry entry sets `game_system_config` (TrackMania
Nations ESWC, Sunrise eXtreme and TrackMania Original today). The measurements
below are Nations ESWC's; the others get the same seed.

Nations ESWC reads its settings from `Default.SystemConfig.Gbx` in its game
folder, not from Documents. No installer ships the file; the settings launcher
writes it the first time it runs. It is the 2006 text GBX format, not the
Forever engine's binary one, so the Forever seed above does not apply.

After the NX_COMPAT step, install runs
`python -m trackmania_mac.install.system_config seed GAME_DIR config/game-settings.json`,
which writes a 252-byte file when the game folder has none. It holds only the
display node: the width and height from `config/game-settings.json` (1280x720),
windowed, Cpu/Gpu synchro set to "3 Frames", and the chunk `b01300d` with the
tokens `1 True 0 3 3 3 3 3`. It never contains the
per-install key (chunk `b005012`), and the game fills every other setting with
its own default. An existing file, folder or symlink of that name is left as it
is, so a file the launcher or the player wrote always wins. The file is written
to a temporary file and hard-linked into place, so it is complete or absent. A
seed that fails only warns: the game then starts with its own defaults.

3 Frames, because it measured faster and smoother than the game's default,
Immediate, in a scratch install: about 55 fps with stalls under Immediate,
against about 68 fps and smooth play under 3 Frames, with the worst frame at
31 ms. Windowed,
because fullscreen changes the display mode, which blanked a second monitor in
testing; TrackMania Settings can still switch to fullscreen. This is the game's
own windowed mode, not the explorer virtual desktop that
`TRACKMANIA_MAC_WINDOW_SIZE` selects.

The `b01300d` chunk is there because, with only the first two chunks, the
first start of a fresh install drew the stadium untextured (white), and the game
then rewrote the file with `b01300d` holding `1 False 0 3 3 3 3 3`. After the
player chose PC3 in the settings launcher, the file held `1 True 0 3 3 3 3 3`,
the stadium was textured, and the game's benchmark file reported "Custom
quality: Yes, Preset: None, Shader quality: PC3, Textures quality: PC3". Only
the second token differed between the two states; what each token means is not
known. PC2 shader quality draws the stadium untextured in this community build
because it lacks the PC2 shader files, which is a known limit.

On a scratch copy of an installed prefix, the game started with the 252-byte
seed, rewrote the file in full (1192 bytes) and kept `b01300d` as
`1 True 0 3 3 3 3 3`. The first start of a fresh install with this seed has not
been looked at yet.

### Nations ESWC launcher promo page

Applies to: TrackMania Nations ESWC, settings sessions only (`--settings`).

The settings launcher, `TmNationsESWCLauncher.exe`, asks
`game.trackmanianations.com/patch/getlauncherparams.php` for launcher
parameters. The server still answers, with a check period of 172800 seconds and
a promo page for TrackMania United. On each answer the launcher opens that page
in the browser, through Wine's winebrowser, and stores the period, the time of
the check and the link under `HKCU\Software\Nadeo\TmNations`.

The launcher asks the server when the stored last check is in the future or
older than the stored period. Otherwise it does not contact the server and opens
nothing. The last check is a FILETIME split into `Launcher_CheckLastDate1`
(high) and `Launcher_CheckLastDate2` (low); the period,
`Launcher_CheckPeriodSeconds`, is a signed 32-bit number of seconds.

A settings session for the launcher therefore writes three REG_DWORD values
before it starts: `Launcher_CheckPeriodSeconds` = `0x7fffffff` (about 68 years),
`Launcher_CheckLastDate1` = `0x01d5c036` and `Launcher_CheckLastDate2` =
`0x69050000` (2020-01-01 as the last check). Values user.reg already holds are
not written again, as with the Forever launcher's graphics-card spoof. Without
`--settings` nothing is written.

On a scratch copy of an installed prefix with a logging stand-in for the
browser, the launcher started winebrowser with the promo address when the date
was stale and the server's period was stored. With the seed applied it did not
start winebrowser within 45 seconds, and the three values stayed as seeded. The
launcher opened the page on the previous runtime as well.

## Account creation over TLS 1.0

Applies to: Nations and United Forever.

TrackMania Nations and United Forever create accounts through WinINet.
The game calls `HttpOpenRequestA` with `INTERNET_FLAG_SECURE` and the
ignore-certificate flags `0x80F000`. On certificate errors 12045, 12037 or
12038 it adds `0xF380` to `INTERNET_OPTION_SECURITY_FLAGS` and retries. The
requests go to `nations.trackmaniaforever.com` and `united.trackmaniaforever.com`
under `/online_game/request.php`.

Those servers accept TLS 1.0 only, with AES-128/256-CBC-SHA and DHE-RSA-AES-SHA
ciphers. Their certificates are self-signed, RSA-1024, SHA-1 and expired. Windows
turns TLS 1.0 off by default, so players there must re-enable it. The runtime
needs no workaround because Wine's WinINet uses GnuTLS, which still negotiates
TLS 1.0 and SHA-1 certificates here.

An offline test keeps it that way. It serves the expired, untrusted test
certificate on loopback with TLS 1.0 and those ciphers only, then runs a WinINet
probe (`tests/inet_legacy.c`) that repeats the game's flags and retry. The probe
must get HTTP 200, and the server must have negotiated TLS 1.0:

```sh
TRACKMANIA_MAC_TEST_RUNTIME=/absolute/path/to/runtime \
  uv run --frozen --group test pytest -q tests/test_network_runtime.py
```

`make smoke` runs the same check in the selected prefix. Both skip with a reason
when the local OpenSSL cannot serve TLS 1.0.

When you bump Wine or GnuTLS, run this test before release. A failure means the
new build dropped TLS 1.0, SHA-1 signatures or one of the ciphers, which breaks
account creation. Check the Wine `secur32` and `schannel` GnuTLS priority string
and the GnuTLS build options first.

## Setups without a launch option

Applies to: titles whose registry entry sets `source_patch` (TrackMania Nations
ESWC and Sunrise eXtreme today).

The official Nations ESWC setup ("TrackMania Nations ESWC 0.1.7.5", Inno Setup
5.1.4) has to be clicked through. Its own licence page turns Next off until you
accept, so a silent run stops at once (its log says "Failed to proceed to next
wizard page; aborting."). Its last page has one option, "Launch TrackMania Nations
ESWC", ticked by default. It starts `TmNationsESWCLauncher.exe` from the official
0.1.7.5 build, which is protected by StarForce and cannot run under Wine. The game
is not finished at that point either: the 1.7.9 update, the community build and the
steps after it come once the setup has closed.

So install runs a modified copy of Nadeo's setup, not the download itself. The copy
differs in one byte: the flags of the setup's only [Run] entry go from `0x14`
(`postinstall`, `skipifsilent`) to `0x34`, which adds `skipifnotsilent`. Inno Setup
then leaves that entry out of an install you click through, so the last page shows
its text and Finish, with no option to start anything. The licence page, the folder
page and the rest of the setup are unchanged.

`python -m trackmania_mac.install.setup_patch apply SETUP COPY` writes the copy. It
reads the setup's header, decompresses its first block and checks the block's
SHA-256 (`header_sha256`) and the byte it changes. It then writes every byte of the
download up to its offset table, the header again with the changed block stored
uncompressed, and a new offset table that points at it. The copy must have the
registry's `sha256_after`. The module refuses anything it does not recognise, and
then writes nothing: a download without the pinned hash, an unknown offset table or
Inno Setup data version, a damaged block, a different header, a different byte or a
different result.

The download in the cache is unchanged and keeps its pinned hash; the module only
reads it. The copy goes into a `TmNationsESWC_Setup.inner` folder next to the
download and is removed when the setup ends, whether it finished, failed or was
cancelled. If install is killed outright, the next install removes the folder before
it writes a new copy. If the copy cannot be written, install stops and no setup runs.
After the setup closes, install still stops every Wine process in the prefix.

innoextract reads the copy and its file checksums pass, and Setup 5.1.4 under Wine
loads the rebuilt header and starts its wizard. You still accept the setup's
licence agreement, but the game's licence may not allow changing its setup. The
registry holds only the offset and the old and new value of the one byte.

Sunrise eXtreme installs from the Sunrise disc, whose setup ("TrackMania Sunrise
1.4.6", Inno Setup data 5.0.4) has the same option on its last page: "Launch
TrackMania Sunrise", which starts the disc's `TmSunriseLauncher.exe`, protected
by StarForce. Its only [Run] entry has the same flags, `0x14`, so the copy
changes the same way, one byte to `0x34`. Setup data 5.0.4 has the same layout
as 5.1.2 for everything the module reads. There is no download to pin, so the
registry's `source_patch` also holds the disc setup's own size and SHA-256
(`setup_size`, `setup_sha256`). The import checks the size, then the hash, of
the setup it found (on the mounted disc image, in the disc folder, or the `.exe`
you chose); hashing the 531 MB setup takes a few seconds. When it matches, the
copy goes into a `<setup name>.inner` folder in the title's cache folder (a
disc image is mounted read-only) and runs instead, and the folder is removed
when the setup ends, as for Nations ESWC. Another setup, from a different
printing or language, runs unchanged with one line saying that its last page
may offer to start the game: leave that unticked. Setup stops every Wine process
in the prefix when it closes anyway. If the copy cannot be written, the import
warns and also runs the setup unchanged. innoextract reads the Sunrise copy and
its file checksums pass.

## Memory protection flag

Applies to: titles whose registry entry sets `nx_compat` (TrackMania Nations
ESWC, Sunrise eXtreme and TrackMania Original today).

Wine's PE loader turns on `force_exec_prot` as soon as any loaded module lacks
the `IMAGE_DLLCHARACTERISTICS_NX_COMPAT` flag (0x0100 in `DllCharacteristics`):
it then maps all readable memory as executable. Under Rosetta, every write to
executable memory goes through Rosetta's exception handler, which watches for
self-modifying code. D9VK rewrites its large mapped vertex buffers every frame,
so the game crawls.

Nations ESWC has three such files: `TmNationsESWC.exe` (from the community
build) and `binkw32.dll` and `unicows.dll` (from the official setup). In a
scratch install the menu ran at about 12 fps. With the flag set on all three it
ran at about 200 fps, with no crashes in the menu and short races.

Sunrise eXtreme has six: `TmSunrise.exe` (from the community build),
`TmSunriseLauncher.exe`, `binkw32.dll` and `unicows.dll` (from the retail
setup), and `m4d.dll` and `msvcr71.dll` (from the official updates). In a
scratch install its menu ran at 0.4 fps without the flag and at 160 to 200 fps
with it on all six, so the flag is what makes the title playable.

TrackMania Original has five; see "TrackMania Original" below.

The registry's `nx_compat` field lists the file names. After the overlay or the archive unpack,
install runs `python -m trackmania_mac.install.pe_flags nx-compat GAME_DIR NAME...`,
which sets that one bit in each 32-bit PE file and changes nothing else. It skips
files that already have the flag, and refuses symlinks and anything that is not a
32-bit x86 PE. The title's `game_exe_sha256` is the hash after this step, or after
the executable patch when the title has one (see the next section). A title needs
the field only when a file it ships lacks the flag.

An install made before this step existed has the pinned executable without the
flag. Running install again then runs only the steps after the overlay (this one
and the executable patch): it does not run the official updates or the overlay
again. The updates that did finish are recorded by checksum in
`drive_c/trackmania-mac-updates.done` in the prefix, so a repeated install never
runs an official updater twice. A retail import with pinned updates (Sunrise
eXtreme) records them in the same file, and importing the setup again finishes
a retail install in the same way.

## Executable patches

Applies to: titles whose registry entry sets `game_exe_patch` (Nations ESWC and
TrackMania Original today).

A title can have one patch for its game executable. It is a file under
`config/exe-patches/<title id>/`, which ships in the launcher payload, and it
adds one code section to the executable and writes 5-byte jumps into it, over
the game's own bytes. It holds only our own code and the bytes it replaces.
After the NX_COMPAT step, install runs
`python -m trackmania_mac.install.exe_patch apply GAME_DIR`. It patches only an
executable whose SHA-256 is the entry's `sha256_before`, and writes the result
only when its SHA-256 is `game_exe_sha256`. An install that stopped before the
patch is finished by running install or update again: `exe_patch stage` tells
how far the executable got, and only the steps after the overlay run.
Reinstalling the game is the only way back to the unpatched executable. It works
for the direct download (`online`) and for an archive import (`archive`). Each
patch has a builder under `src/python/trackmania_mac/build/` that CI runs with
`--check`. Making a patch meant disassembling the game's executable, and install
changes that executable on your Mac; the game's licence may not allow either.
The repository holds only our own code and the few bytes of the game that a
patch checks before it writes anything.

Nations ESWC's patch is described next, TrackMania Original's under
"TrackMania Original" above.

### Nations ESWC particle speed patch

During the replay benchmark on an M1 Pro, about 58% of the Nations ESWC game
thread's time went to one function, 0x80ff40 in `TmNationsESWC.exe`. For every
particle of smoke, dust or sparks it builds a quad of four vertices that faces the
camera and writes it into a Direct3D vertex buffer. It is x87 code, which Rosetta
runs far slower than SSE code: x87sidecar turns each vertex into about 2,000 Arm
instructions. The game ran at about 66 fps there.

Install replaces the function's particle loop with SSE2 code that gives the same
bits:

- The loop runs with the x87 control word at 24-bit precision and rounding toward
  zero (the function sets the rounding itself). With MXCSR set to round toward
  zero, a single-precision SSE add or multiply whose result is stored gives the
  same bits, because rounding toward zero twice gives the same result as once.
- Only two values stay in an x87 register across two operations (size times
  aspect, and the first sum of the x coordinate). They differ from single
  precision only when they overflow or underflow.
- The colour conversion (`fistp` to 16 bits) becomes `cvttps2dq` with the x87
  result for values out of range (0x8000). Texture coordinates are copied as an
  x87 load and store copies them, which turns a signalling NaN into a quiet one.
- Before writing a particle, the new code checks for a NaN in the position or the
  scaled vectors, and for those overflow and underflow cases. Such a particle goes
  through the original x87 code instead. When the game's control word is not at
  24-bit precision, every particle does.

The patch file, `config/exe-patches/tmn-eswc/sse-particles.json`, adds a section
`.sse` at the end of the image, which can be read and run but not written, and
writes a 5-byte jump into it at each of the function's two loop heads (0x810685
and 0x810d17). Apart from those 10 bytes, the file only grows a section header and
its section count and image size change. It holds our compiled code and the 10
bytes of the game it expects at the loop heads, and no other game code.

The shared flow is above: `exe_patch apply` runs after the NX_COMPAT step.

The code is `src/c/eswc-sse-particles/billboards.c` and `entry.s`.
`python -m trackmania_mac.build.sse_particles_builder` compiles the C file to
`billboards.s` with the pinned compiler (i686-w64-mingw32-gcc 16.2.0) and assembles
both, without a linker, with the pinned assembler (binutils 2.47) into the patch
file. The committed patch is the authority; it was reproduced byte for byte locally
with those versions. CI runs the builder with `--check`: it checks the committed
code (its hash, no x87 instruction, no absolute address, jumps only within it or to
the three places in the game) and that the sources still assemble, but CI's older
binutils encodes some instructions differently, so CI does not compare the bytes.

To check the patch against the game's own loop, run
`python3 -m trackmania_mac.probes.eswc_sse_gate` with the game installed and closed.
It maps the installed executable without running it and compares the patch with
the x87 loop under stock Rosetta (exact x87) and under x87sidecar, on game-like
particles and on edge cases (subnormal, huge, infinite and NaN values, colours
outside 0 to 1, texture indices out of range), under 24-bit precision and other
control words. In 30,000 calls with 1,124,136 particles, 327,892 of them handed to
the x87 code, the patch gave the same vertices and loop state as the x87 loop under
stock Rosetta in every call, and under x87sidecar the particles it computes matched
stock Rosetta. Under x87sidecar, the x87 loop itself differs from stock Rosetta on
some edge cases (never on the game-like particles), and so do the particles the
patch hands to it. A particle took about 2.7 µs with the x87 loop under
x87sidecar and about 15 ns with the patch.

The replay benchmark was run in the game with a prototype build of the same C
code, linked instead of assembled (executable SHA-256 `a6ab62b0...`): the average
went from 66 fps to 144 to 173 fps, the warm minimum was 50 fps, and the particles
looked the same. The shipped build (`822def66...`) differs only in how the code is
encoded, and passed the same harness run above; it has not been benchmarked in the
game.

This patch holds only our own code and the 10 bytes of the game that it checks
before it writes anything.

## Saves in the game folder

Applies to: titles whose registry entry sets `game_save_dirs` (TrackMania
Nations ESWC, Sunrise eXtreme and TrackMania Original today).

Nations ESWC keeps profiles, scores, its own tracks and replays under
`GameData` in its game folder, inside the Wine prefix, not in Windows
Documents. An uninstall that keeps saves removes the prefix, so these folders
would go with it. `game_save_dirs` lists them relative to the game folder. Each
one is kept at the same path in the title's saves folder, under its
`user_subdir`, and the game folder holds an absolute symlink to it. For
example, `GameData/Profiles` is kept in
`saves/tmn-eswc/TmNationsESWC/GameData/Profiles`.

Sunrise eXtreme keeps the same folders under `GameData`, so its entry lists the
same paths, kept under `saves/tm-sunrise-extreme/TrackMania`. TrackMania
Original lists the same paths too, kept under `saves/tm-original/TrackMania`.
None of the files the import unpacks fall under these folders.

Install or import (after the game is installed), Play (before Wine starts) and an
uninstall that keeps saves (once it is confirmed, before it removes anything) run
`python -m trackmania_mac.install.game_saves link GAME_DIR USERDATA`. A missing
folder is created in the saves folder and linked. Files the game folder
already holds there are moved into the saves folder, one entry at a time, with
a rename that never replaces anything. When the saves folder already has an
entry of the same name, it stays, and the game folder's copy moves to
`<user_subdir>/Recovered from game folder/<path>`, numbered when that name is
taken. A run that stops halfway is finished by the next one. Names are matched
ignoring case; a folder holding two entries whose names differ only in case
(possible on a case-sensitive volume) is left alone with a warning.

A folder is left as it is, with a warning, when it is a file, when it links
somewhere else that still exists, when a symlink sits on the way to it in
either folder, or when the saves folder is on another volume (the move would
have to copy). Install and Play still finish. Doctor runs the same tool with
`check`, which only reads, and warns about each folder that is not linked yet,
including a link whose saves folder is missing or reached through a symlink.
An uninstall that keeps saves refuses to remove a prefix whose game folder
still holds files in one of these folders, under any spelling of its name,
including through a symlink that leads elsewhere inside the prefix.

## TrackMania Original

Applies to: TrackMania Original (`tm-original`).

Status: supported.

The official TrackMania Original builds, including 1.5.2 from the retail disc,
protect `TmOriginal.exe`, `tmo.dll` and `tmo.exe` with StarForce, which Wine
cannot run, so the hub does not install from the disc. It installs from a
community repack instead: the "TrackMania Win10 Community Repack", a zip of an
already installed game folder that you download yourself (see
`docs/download-links.md` for where it is offered and its size and hash). The
registry's installer kind for it is `archive`.

How the import works:

- You pick the zip in the hub, or pass it with `--source`. The hub reads it in
  place and never copies it to the cache. It checks the file's size and SHA-256
  against the registry (`source_size`, `source_sha256`) and refuses any other
  file.
- It unpacks the folder named by `source_archive.root` into the game folder,
  with the same entry checks as the overlay tool (no symlinks, no encrypted
  entries, only stored or deflate compression). It skips the paths in
  `source_archive.skip`, ignores the ones in `source_archive.ignore`, and never
  writes under a save folder (the title's `game_save_dirs`).
- The size and the left-over check run before the track pack downloads
  (`game_archive check`), so a wrong zip costs no download. The hash is checked
  by the unpack.
- Then the files in `nx_compat` get the memory protection flag (see "Memory
  protection flag"), the game executable is patched (see "Startup patch"
  below), the settings file is seeded and the result is checked against the
  title's `game_exe_sha256`. What the hub leaves out is listed below.
- The import runs no setup program and no update, so nothing in it needs Wine
  until the game is started.

What is in the zip and what the hub leaves out:

- `TMORIGINAL.EXE` has only `.text`, `.rdata`, `.data` and `.rsrc` sections,
  with no StarForce sections, and imports only system DLLs, `m4d.dll` and
  `d3d9.dll`. It is the "Online Patch v2" executable of a community patch
  (GreffMASTER, 2023), which points the master server at `game.trackmania.com`.
- `GameData` is 4,843 loose files, already unpacked from the StarForce
  containers.
- The repack's dgVoodoo2 files (`d3d9.dll`, `DDraw.dll`, `dgVoodooCpl.exe`,
  `dgVoodoo.conf`) are skipped so that D9VK renders, as for Sunrise eXtreme.
- The StarForce leftovers are skipped: `tmo.dll`, `tmo.exe`, `tmo.drv`
  (UPX-packed), `tmo.msg`, `tmo.dat`, `tmo.01.dat` to `tmo.15.dat` (encrypted
  containers) and their `.sffs.xml` manifests.
- The Inno Setup uninstaller `unins000.*` is skipped.
- `Default.SystemConfig.Gbx` is skipped, because it holds the repacker's player
  key and a 4K display setting. Install seeds a file of its own instead (see
  "Player key and settings").
- The repacker's `BOB` profile, scores and autosave replays are skipped.
- `READFIRST.txt` sits outside the game folder in the zip and is ignored.

Five files get the memory protection flag: `TMORIGINAL.EXE`,
`TmOriginalLauncher.exe`, `m4d.dll`, `msvcr71.dll` and `unicows.dll`. The
title's `game_exe_sha256` is the hash of `TMORIGINAL.EXE` after the flag and the
startup patch.

The save folders are the same list as for Sunrise eXtreme, kept under
`saves/tm-original/TrackMania` (see "Saves in the game folder").

The import can also add about 24,700 community tracks (the registry's
`track_pack`, a RAR4 archive pinned by hash), into
`GameData/Tracks/Challenges/Downloaded`. See "Community tracks" below for how
it is unpacked.

### Startup patch

The repack's `TMORIGINAL.EXE` stopped at start with MSVC's "abnormal program
termination" (also reported on Windows). Whoever removed StarForce from the
executable put a stub into the int3 padding at 0x410a70 to 0x410a7f:

    call 0x410700    ; logs the Version registry value
    call 0x4136c0    ; logs from globals
    jmp  malloc

`WinMain` calls it as `push 0x38; call 0x410a70` in place of `malloc(0x38)`. It
never sets `ecx` (`this`), so the first call, the Version-registry routine at
0x410700, runs on a garbage object and crashes at 0x41BE86 (a null wide-string
buffer, then the abnormal termination). The proper path, 0x410a40, loads
`ecx = [0xB85DC0]` and is a callback at `[0xB875D0]`, so the stub is a leftover
of the removal and not a call the game needs.

The patch (`config/exe-patches/tm-original/skip-version-log.json`) adds a `.tmo`
section whose only code is `jmp 0x410a75`, and replaces the first call at
0x410a70 with a jump into it. The stub then runs the second call and `malloc` as
before, and the first call never runs. The executable's SHA-256 is
828a8518711825ae425c3e95ae4cbf7ff5de679738d31c1d5aebb47855834255 before the
patch and 0933d3b0db8a0c6599b59a774222d202110cdb1d2b06fb91b0fc1e9be53b8776
after it (`game_exe_sha256`). The launcher's quick bench ran the same
executable, so the patch fixes it as well. The mechanism is the one in
"Executable patches" below; the code is one jump, written by
`python -m trackmania_mac.build.tmo_version_call_builder`, which needs no
compiler.

### Player key and settings

The game asks for a player key (`requires_serial`). The repack ships none, so
the hub shows a key item in the title's state and keeps Play off until the game
has one, as for Sunrise eXtreme. Enter it with Register Player Key, which opens
the Settings app, and the game's launcher stores it in `Default.SystemConfig.Gbx`
in the game folder (`cd_key_in_system_config`).

After the executable patch, install seeds that file when the game folder has none
(`game_system_config`, the same text GBX as in "Nations ESWC settings"). The seed
has no key, so Play stays off until one is registered, and it never replaces a
file that holds one. The repack's own copy is skipped, so it never carries its
owner's key.

## Sunrise eXtreme without StarForce

Applies to: TrackMania Sunrise eXtreme (`tm-sunrise-extreme`).

The retail Sunrise disc and both official eXtreme updates ship the game
protected by StarForce, which Wine cannot run. After the import runs the disc's
setup and the updates, it unpacks a community build over the game folder (the
registry's `overlay`, a zip pinned by hash, see `docs/download-links.md`): a
`TmSunrise.exe` without StarForce and decrypted game files. The build's own
`d3d9.dll`, a generic Direct3D 9 proxy, is skipped so that D9VK renders, and
the StarForce files are removed. The overlay tool reads zip archives with the
same checks as tar: it refuses symlinks (also those recorded in a zip entry's
Unix attributes), encrypted entries and compression other than stored or
deflate. The six files then get the memory protection flag (see above).

The game asks for a player key in its launcher, like United Forever, and keeps
the registered key in `Default.SystemConfig.Gbx` in the game folder. The import
seeds that file when the game folder has none, as for Nations ESWC
(`game_system_config`, `trackmania_mac.install.system_config`): windowed, at
the size in `config/game-settings.json`, and with no key. Neither the disc's
setup, the two updates nor the community build ships one. The launcher then
writes the key into it, and the seed never replaces an existing file, so a
registered key is never overwritten. An uninstall removes the file with the
prefix even when saves are kept, so the key has to be registered again after a
new install.

Full screen and windowed mode are chosen in the game launcher. In full screen
the game removes its window's title bar and frame and asks for the display
mode, which the Wine mac driver does not change, so full screen at a resolution
below the screen's shows as an undecorated window of that size at the top left
of the screen. In windowed mode the game never changes its window style, so the
window keeps a normal title bar, but the window is always 640x480: the game
sizes it once when it starts and never resizes it. On an M1 Pro a race ran at
about 110 to 160 fps in a 640x480 window.

### Community tracks

The imports of Sunrise eXtreme and TrackMania Original can also add community
tracks (the registry's `track_pack`: about 9,000 for Sunrise eXtreme and about
24,700 for TrackMania Original, a zip or a RAR4 archive pinned by hash, see
`docs/download-links.md`).
`trackmania_mac.install.track_pack` unpacks them after the save folders are
linked, through the one link the title's `into` folder must be (the link
`trackmania_mac.install.game_saves` made), into the saves folder. It reads the
zip (or the RAR, see below) with the same entry checks as the overlay and
unpacks only the files under
the pack's root folder whose names end with its suffix, in any case. It never
replaces a file or a name that differs only in case, writes each file under a
temporary name and renames it into place, and never follows a symlink inside
the saves folder. A track whose own path cannot be written (a symlink or file
where one of its folders goes, a name the volume refuses) is skipped with a
warning instead of stopping the pack. When it is done it writes `.trackmania-mac-track-pack`, holding the pack's
SHA-256, in that folder, and an import that finds the marker neither downloads
nor unpacks the pack again, so deleted tracks stay deleted. On an M1 Pro the
pack unpacks in about 5 seconds to 88 MB.

A RAR pack (TrackMania Original's) is recognised by its first bytes, which must
be `Rar!\x1a\x07\x00` (RAR4); the size and SHA-256 are checked before that.
`/usr/bin/bsdtar -c -f - --format pax -P @-` then reads the already-checked
file and rewrites it as a tar in an unlinked temporary file, without changing
names, and links stay links. That file is capped at 16 times the archive's size
plus 2048 bytes for each of up to 100,000 entries. The tar then gets the same
checks as a zip: only files and folders, no `..`, absolute paths or
backslashes, never overwriting, each file written under a temporary name and
renamed into place, and the marker file at the end. RAR5 is refused, and
overlays stay zip or tar.

The pinned hash fixes which bytes arrive, not what they contain. The tracks
are files players made, which the 2005 game reads under Wine as your user:
the same trust as any track the game downloads itself.

## Why plain Sunrise is not offered

TrackMania Sunrise 1.4.6, the retail game, protects its executable with
StarForce, which needs a Windows kernel driver. Wine cannot load kernel
drivers, so the game stops at the protection check.

A search on 2026-11-28 found no official or community build of Sunrise 1.4.6
without StarForce. archive.org's own copy of the Sunrise disc
(https://archive.org/details/TMSunrise) says that a crack is needed on Windows 7
and later, and the only other builds are no-CD cracks on crack sites. This
project pins no crack for Sunrise. TrackMania Original installs from a
community repack that no longer contains StarForce (see "TrackMania Original"
above).

Sunrise eXtreme is the free official update of the same game. It keeps
Sunrise's Island, Bay and Coast environments, tracks and modes and adds more,
it installs from the same Sunrise disc, and a community build without StarForce,
pinned by hash, exists for it (the overlay above). So the hub offers only
eXtreme. What you give up is the exact 1.4.6 version and network play with
plain Sunrise 1.4.6 players, whose official servers are offline anyway.

Plain Sunrise was briefly in the hub as an unsupported title (#58) and was
removed before any release, so no install needs to move.

## Troubleshooting

Start with `make doctor`, which checks the title in `TRACKMANIA_MAC_TITLE` (default
`tmnf`); for example, `TRACKMANIA_MAC_TITLE=tmu make doctor`. In the hub, **⋯ > Create
diagnostics report** bundles the same checks with recent logs for the selected
game. The app logs are in the `logs` folder of `~/Library/TrackManiaMacOS`:
`play.log` and `configure.log` for Nations Forever. Other titles write
`<title>-play.log` and `<title>-configure.log` there, so titles never share a log.

`src/python/trackmania_mac/app/launch.py` serializes app log writers and rotates completed logs at
launch, keeping three backups. Active or surviving writers retain direct file
descriptors and can exceed the 2 MiB rotation threshold.

Prefix-changing commands and launches take an installation lock and refuse
an already-active selected prefix. Close the game and Settings before running
diagnostics that execute a Windows probe. A missing or unmanaged prefix is
reported without initializing it. These guards serialize commands from this
launcher; external Wine invocations do not participate in its operation lock.

- If settings need changing, close the game and open **TrackMania Settings**.
- If x87sidecar's compatibility probe fails, the game still runs on stock
  Rosetta, which can be substantially slower on this game's math workload.
  x87sidecar supports Rosetta from macOS 15.4 on; macOS 14 through 15.3 ship
  an older Rosetta it can't hook, so update macOS. If a newer macOS update
  breaks the probe, rebuild against a newer x87sidecar. `TRACKMANIA_MAC_X87=off` skips
  the sidecar entirely.
- If sound is missing, check the game's audio settings and macOS output device.
  Run `./src/shell/tools/probes/smoke-audio.sh` from a source checkout to test Wine playback.
- If textures are wrong after installing other DLLs, rerun `make install`.
  Keep the bundled D9VK and patched Wine D3DX compilers together.
- For frame-time observation, use `DXVK_HUD=fps,frametimes make play`. Compare
  warmed laps on the same track and resolution. Loading time and menu FPS are
  not race benchmarks.
- For a frame-rate report by game state, play with `make diag` and read the
  report it prints when the game exits (`make report` shows it again,
  `PYTHONPATH=src/python python3 -m trackmania_mac.session.report --list` lists earlier
  sessions). The session goes to `play.log` in the logs folder with Wine's
  `+fps` channel, about one line a second, and `trackmania_mac.session.monitor` adds window
  focus, power state and the busiest threads every five seconds. A small helper,
  `src/c/game-state.c`, reads the game's own state
  (menu, race, finish, replay and others) and the current map's name from its
  memory, so the report also groups races by map; MinGW builds it on
  first use (`brew install mingw-w64`). It knows the layout of Nations Forever 2.11.26,
  which the Competition Patch build shares; with another build, or without
  MinGW, the state is reported as unknown. `TRACKMANIA_MAC_DIAG=on` enables the same
  logging for any launch from a checkout.
- Avoid verbose Wine traces and MoltenVK performance logging during ordinary
  play. Earlier diagnostic runs reduced menu performance severely.

The local investigation established correct textures and audible game sound.
The user reported smoother gameplay with the patched translator. The probes
verify arithmetic and API behavior; they are not whole-game FPS benchmarks.
Performance also depends on the Mac, Rosetta build, track and graphics settings.
