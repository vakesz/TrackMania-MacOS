# Licenses

## What the project licence covers

The project's scripts, tests and build tooling use the MIT license in the
[LICENSE](../LICENSE) file. The patches to Wine, D9VK and x87sidecar keep the
licenses of the upstream projects they modify. Runtime archives include
third-party notices and are published alongside the corresponding source
archive. In a runtime archive, `licenses/trackmania-mac.txt` is the project license, the
files in this directory are under `licenses/toolchain/`, and the notices
collected from each pinned upstream source tree are under `licenses/<component>/`.

The license does not cover the TrackMania games, the Competition Patch bundle,
DirectX or Apple software.

## Compiler runtime notices

D9VK statically links MinGW's C/C++ runtime support. These notices accompany
that code in the runtime archive. The compiler version used for each build is
recorded in `build-info.json`.

- `mingw-w64.txt`: COPYING shipped with Homebrew's mingw-w64 14.0.0.
- `winpthreads.txt`: [mingw-w64 14.0.0 winpthreads COPYING](https://github.com/mingw-w64/mingw-w64/blob/v14.0.0/mingw-w64-libraries/winpthreads/COPYING).
- `GCC-RUNTIME.txt`: [GCC 16.2 runtime library exception](https://github.com/gcc-mirror/gcc/blob/releases/gcc-16.2.0/COPYING.RUNTIME).
- `GPL-3.0.txt`: [GCC 16.2 COPYING3](https://github.com/gcc-mirror/gcc/blob/releases/gcc-16.2.0/COPYING3).

The build also collects the licenses and notices from each bundled library's
pinned source tree. Review compiler runtime notices when updating the toolchain.

## Code and patches from Trackmania2020-MacOS

The Trackmania (2020) support uses code and patches from
[Trackmania2020-MacOS](https://github.com/V-Roman-V/Trackmania2020-MacOS). That
project splits its license: scripts, tests and tools are MIT, and patches keep the
license of the code they change. The same split applies here:

- MIT, under the notice in `Trackmania2020-MacOS.txt`: `src/c/connect-idle.c` and
  the probes ported from that project.
- LGPL-2.1-or-later, the license of Wine: `patches/wine/0013` to `0018`.
- zlib, the license of DXVK: `patches/dxvk-x32` and `patches/dxvk-x64`.

`Trackmania2020-MacOS.txt` is that project's notice, copied unchanged.
