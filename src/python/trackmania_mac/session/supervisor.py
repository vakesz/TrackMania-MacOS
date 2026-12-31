#!/usr/bin/env python3
"""Host supervision for src/c/session.c. Wine output is inherited, not captured.

run requires the operation_guard token and FD. stop deliberately takes no
operation lock: it is explicit permission to stop the selected owned prefix.
Only a validated native exit or redirect result permits automatic prefix
cleanup. run exits with REDIRECTED after a redirect, so the caller can start
the play session in the same, still locked, prefix.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, UTC
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

from trackmania_mac import markers
from trackmania_mac.guard import operation_guard
from trackmania_mac.guard.child_wait import ChildWait
from trackmania_mac.guard.managed_paths import check_prefix, safe_path


POLL_SECONDS = 0.05
# How long the helper may take to end by itself after its final result.
HELPER_EXIT_SECONDS = 0.25
# How long a process may take to end once it is told to.
KILL_SECONDS = 1.0
# Exit status of run after the helper stopped a --redirect process and the
# prefix was shut down. Distinct from target status 0/1, errors (2), timeouts
# (124) and signals (128+n).
REDIRECTED = 3
REDIRECT_EXCEPT = re.compile(r"/[A-Za-z0-9_]{1,64}")
# Settings launchers that look the GPU up in GfxDevicePerfs.txt by PCI ID, where
# Apple GPUs are not listed, and the Nvidia device ID each one is told (the
# wined3d renderers read it from these keys; D9VK from config/dxvk.conf, which
# must list the same IDs): a GeForce 8800 GT for the 2008 TMF launcher, whose
# benchmark never completes under Rosetta, and a GeForce 7800 GTX, the fastest
# card in Sunrise's 2005 list, so its launcher does not benchmark on first start.
LAUNCHER_GPU_SPOOF = {
    "TmForeverLauncher.exe": "0x0611",
    "TmSunriseLauncher.exe": "0x0091",
}
EXCEPTION_STATUSES = {
    0x80000003,
    0x80000004,
    0xC0000005,
    0xC000001D,
    0xC000008C,
    0xC000008D,
    0xC000008E,
    0xC000008F,
    0xC0000090,
    0xC0000091,
    0xC0000092,
    0xC0000093,
    0xC0000094,
    0xC0000095,
    0xC0000096,
    0xC00000FD,
    0xC0000374,
    0xC0000409,
    0xE06D7363,
}


def _log(message):
    print("session: " + message, file=sys.stderr, flush=True)


def read_result(path):
    """The helper's last published state (src/c/session.c), None before the first.

    ValueError for anything else: a final result permits stopping the prefix.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        result = json.loads(stream.read().decode("utf-8"))
    if type(result) is dict:
        state = result.get("state")
        ended = result.get("cleanup") is True
        if (
            state in ("starting", "running")
            or (state == "redirected" and ended)
            or (state == "exited" and ended and type(result.get("exit_code")) is int)
            or (state in ("failed", "uncertain") and type(result.get("reason")) is str)
        ):
            return result
    raise ValueError("Invalid native result")


def _owned_prefix(prefix):
    check_prefix(str(prefix))
    prefix = safe_path(str(prefix))
    info = prefix.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError(f"Unsafe Wine prefix: {prefix}")
    return prefix


def _runtime(wine, prefix):
    wine = Path(wine)
    if not wine.is_absolute():
        raise ValueError("Wine must be an absolute path")
    # Derive from the supplied runtime, not PATH or a wine symlink's target.
    server = wine.with_name("wineserver")
    for binary in (wine, server):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError(f"Runtime executable missing: {binary}")
    env = dict(os.environ, WINEPREFIX=str(prefix))
    env.pop(operation_guard.TOKEN, None)
    return wine, server, env


USER_REG_HEADER = "WINE REGISTRY Version 2"
USER_REG_LIMIT = 16 * 1024 * 1024


def _read_user_reg(prefix):
    """The text of <prefix>/user.reg; raise if it is not the plain file Wine writes."""
    fd = os.open(prefix / "user.reg", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_size > USER_REG_LIMIT
        ):
            raise ValueError("Unexpected user.reg")
        raw = stream.read(USER_REG_LIMIT + 1)
    if len(raw) > USER_REG_LIMIT:
        raise ValueError("Unexpected user.reg")
    text = raw.decode("utf-8")
    if text.split("\n", 1)[0] != USER_REG_HEADER:
        raise ValueError("Unrecognized user.reg format")
    return text


def _settled_user_reg(prefix):
    """user.reg, only if it is the registry's current state; otherwise None.

    A running wineserver keeps the registry in memory and writes user.reg
    lazily, so the file can lag the live registry. It is trusted only when the
    same lock probe the operation guard uses finds no wineserver for this
    prefix both before and after the read. A server that starts afterwards
    loads exactly this file. Any doubt, including an unreadable or unrecognized
    file, gives None and the caller keeps its registry writes.
    """
    try:
        operation_guard.check_inactive(prefix)
        text = _read_user_reg(prefix)
        operation_guard.check_inactive(prefix)
    except (OSError, ValueError, RuntimeError):
        return None
    return text


# A registry write is (key, name, kind, data); a kind of None deletes the value.


def _reg_args(key, name, kind, data):
    if kind is None:
        return ["reg", "delete", key, "/v", name, "/f"]
    return ["reg", "add", key, "/v", name, "/t", kind, "/d", data, "/f"]


def _user_reg_expectation(key, name, kind, data):
    """The user.reg lines an HKCU write leaves.

    Wine writes `[Key\\\\Path] <timestamp>` for a key (backslashes doubled, case as
    created), then `"Name"="text"` for REG_SZ and `"Name"=dword:%08x` for
    REG_DWORD.
    """
    header = "[" + key.removeprefix("HKCU\\").replace("\\", "\\\\") + "]"
    literal = f'"{data}"' if kind == "REG_SZ" else f"dword:{int(data, 16):08x}"
    return header, f'"{name}"=', literal


def _user_reg_has(lines, header, name, literal):
    """True only for exactly one such key holding exactly one such value."""
    inside = False
    keys = values = 0
    for line in lines:
        if line.startswith("["):
            inside = line == header or line.startswith(header + " ")
            keys += inside
        elif inside and line.startswith(name):
            if line != name + literal:
                return False
            values += 1
    return keys == 1 and values == 1


RETINA_ON = (r"HKCU\Software\Wine\Mac Driver", "RetinaMode", "REG_SZ", "y")

# The hub set RetinaMode: only then may "off" remove it again.
RETINA_MARKER = markers.RETINA


def _retina_marked(prefix):
    try:
        return stat.S_ISREG(os.lstat(prefix / RETINA_MARKER).st_mode)
    except OSError:
        return False


def _retina_plan(prefix, retina):
    """The registry write for RETINA, or None, and what to do with the marker after it.

    The Mac driver reads RetinaMode only from this key, never per program, and
    expects every process in the prefix to agree (dlls/winemac.drv/macdrv_main.c).
    The hub owns the value only when it wrote it, which the prefix's
    RETINA_MARKER records:

    - "on" asks for "y" (_unapplied drops it when user.reg has it); the marker
      is created only once this launch actually wrote it.
    - "off" with the marker removes RetinaMode while it is still exactly "y"
      and then the marker. A value the user changed since is left as it is
      and only the marker goes. Without the marker, or when user.reg cannot be
      trusted, nothing changes.

    The marker action is "create", "remove" or None.
    """
    if retina == "on":
        return RETINA_ON, "create"
    if retina == "off" and _retina_marked(prefix):
        text = _settled_user_reg(prefix)
        if text is None:
            return None, None
        if _user_reg_has(text.split("\n"), *_user_reg_expectation(*RETINA_ON)):
            return (*RETINA_ON[:2], None, None), "remove"
        return None, "remove"
    return None, None


def _update_retina_marker(prefix, action):
    """Create or remove RETINA_MARKER; a failure is logged, the launch goes on."""
    path = prefix / RETINA_MARKER
    try:
        if action == "create":
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        elif action == "remove" and _retina_marked(prefix):
            os.unlink(path)
    except OSError as error:
        _log(f"cannot {action} the Retina mode marker: {error}")


def _unapplied(prefix, preparation):
    """Drop the writes whose value user.reg already holds, exactly."""
    text = _settled_user_reg(prefix) if preparation else None
    if text is None:
        return preparation
    lines = text.split("\n")
    return [
        write
        for write in preparation
        if write[2] is None or not _user_reg_has(lines, *_user_reg_expectation(*write))
    ]


def _timeout(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Timeout must be finite and greater than zero")
    return value


@contextmanager
def _signals():
    interrupted: list[int] = []
    handlers: dict = {}

    def interrupt(signum, frame):
        if not interrupted:
            interrupted.append(signum)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            handlers[signum] = signal.signal(signum, interrupt)
        yield interrupted
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


def _check_interrupt(interrupted):
    if interrupted:
        raise InterruptedError(interrupted[0], f"Interrupted by signal {interrupted[0]}")


def _wait(process, deadline, interrupted, error_label="Cleanup deadline expired"):
    while True:
        _check_interrupt(interrupted)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(error_label)
        status = process.poll()
        if status is not None:
            return status
        time.sleep(min(POLL_SECONDS, remaining))


def _terminate(process):
    """Stop only this host PID. Never signal a process group or Windows job."""
    if process.poll() is not None:
        return True
    # Report retained results before the operation guard's two-second SIGKILL.
    try:
        process.terminate()
        try:
            process.wait(timeout=KILL_SECONDS / 2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=KILL_SECONDS / 2)
    except (subprocess.TimeoutExpired, ProcessLookupError):
        return process.poll() is not None
    return True


def _wineserver(server, option, env, deadline, interrupted, error_label="Cleanup deadline expired"):
    process = subprocess.Popen(
        [str(server), option],
        env=env,
        close_fds=True,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
    )
    try:
        status = _wait(process, deadline, interrupted, error_label)
    finally:
        if process.poll() is None:
            # A timed-out command is not permission to kill other host PIDs.
            process.kill()
            try:
                process.wait(timeout=KILL_SECONDS)
            except subprocess.TimeoutExpired:
                _log(f"wineserver {option} PID {process.pid} has not ended")
    # Wine returns 1 for both -k and -w when no server exists in some
    # lifestyles of the pinned runtime (documented success is 0; the
    # lock probe after a cleanup still confirms shutdown before counting success).
    if status not in (0, 1):
        raise ValueError(f"wineserver {option} failed with status {status}")


def _cleanup(server, env, deadline, interrupted):
    for option in ("-k", "-w"):
        _check_interrupt(interrupted)
        if time.monotonic() >= deadline:
            raise TimeoutError("Cleanup deadline expired")
        _wineserver(server, option, env, deadline, interrupted)


def _validate_run_args(command, settings, watch, redirect, redirect_except, cwd, desktop):
    """Raise ValueError for arguments run() cannot honour."""
    if not command or not str(command[0]):
        raise ValueError("run requires an executable")
    if settings and PureWindowsPath(command[0]).name in ("", ".", ".."):
        raise ValueError("Settings requires an executable basename")
    if len(watch) > 8:
        raise ValueError("At most eight watch paths are supported")
    if redirect is not None and not str(redirect):
        raise ValueError("Redirect requires an executable path")
    if redirect_except and redirect is None:
        raise ValueError("Redirect exceptions require a redirect path")
    if len(redirect_except) > 8:
        raise ValueError("At most eight redirect exceptions are supported")
    for switch in redirect_except:
        if not REDIRECT_EXCEPT.fullmatch(switch):
            raise ValueError(f"Redirect exceptions must be /switch names: {switch!r}")
    if cwd is not None and not Path(cwd).is_dir():
        raise ValueError(f"The working directory is not a folder: {cwd}")
    if desktop is not None:
        if not re.fullmatch(r"[0-9]{1,5}x[0-9]{1,5}", desktop) or not all(
            0 < int(size) <= 65535 for size in desktop.split("x")
        ):
            raise ValueError("Desktop must be WIDTHxHEIGHT with dimensions 1..65535")


def _preparation(command, audio, retina_write, settings):
    """The registry writes before a launch: audio, Retina, then the launcher's own."""
    preparation = []
    if audio is not None:
        driver = "coreaudio" if audio == "on" else ""
        preparation.append((r"HKCU\Software\Wine\Drivers", "Audio", "REG_SZ", driver))
    if retina_write is not None:
        preparation.append(retina_write)
    if settings:
        basename = PureWindowsPath(command[0]).name
        if basename in LAUNCHER_GPU_SPOOF:
            key = f"HKCU\\Software\\Wine\\AppDefaults\\{basename}\\Direct3D"
            preparation += [
                (key, "VideoPciVendorID", "REG_DWORD", "0x10de"),
                (key, "VideoPciDeviceID", "REG_DWORD", LAUNCHER_GPU_SPOOF[basename]),
            ]
        elif basename == "TmNationsESWCLauncher.exe":
            # Nadeo's update server still answers this launcher with a
            # promo page, which the launcher opens in the browser each
            # time it asks. It asks when its last check is in the
            # future or older than the period, so a past date
            # (2020-01-01 as a FILETIME) with the longest period, 68
            # years, keeps it from asking.
            key = r"HKCU\Software\Nadeo\TmNations"
            preparation += [
                (key, "Launcher_CheckPeriodSeconds", "REG_DWORD", "0x7fffffff"),
                (key, "Launcher_CheckLastDate1", "REG_DWORD", "0x01d5c036"),
                (key, "Launcher_CheckLastDate2", "REG_DWORD", "0x69050000"),
            ]
    return preparation


def _prepare(wine, env, unapplied, startup_deadline, interrupted):
    """Run each registry write in turn, within the startup deadline; raise on any failure."""
    for write in unapplied:
        _check_interrupt(interrupted)
        if time.monotonic() >= startup_deadline:
            raise TimeoutError("Wine preparation deadline expired")
        process = subprocess.Popen(
            [str(wine), *_reg_args(*write)],
            env=env,
            close_fds=True,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
        )
        try:
            status = _wait(
                process, startup_deadline, interrupted, "Wine preparation deadline expired"
            )
        finally:
            if process.poll() is None:
                if not _terminate(process):
                    # A Wine process that refuses to die cannot be
                    # trusted to stop racing the next registry write
                    # into the same prefix; stop preparation instead
                    # of piling a second client onto it.
                    _log(f"preparation PID {process.pid} has not ended; refusing to continue setup")
                    raise RuntimeError("Wine preparation process could not be stopped")
        if status:
            raise ValueError(f"Wine preparation failed with status {status}")


def _let_helper_end(helper_host, waiter, interrupted, cleanup_timeout):
    """Wait a moment for the helper, which exits right after its final result.

    Shutting the wineserver down while the helper is still leaving takes about
    half a second longer. Best effort: a helper that stays is left to the cleanup,
    which keeps nearly all of its time however short that is.
    """
    deadline = time.monotonic() + min(HELPER_EXIT_SECONDS, cleanup_timeout / 10)
    while helper_host.poll() is None:
        _check_interrupt(interrupted)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        waiter.wait(remaining)


def _supervise(
    helper_host,
    result_path,
    server,
    env,
    prefix,
    startup_deadline,
    cleanup_timeout,
    interrupted,
    waiter,
):
    """Follow the native result until the target exits or is redirected.

    Returns 0/1 for the target's exit or REDIRECTED; raises on any other outcome.
    """
    running = False
    seen_result = False
    while True:
        _check_interrupt(interrupted)
        host_status = helper_host.poll()
        result = read_result(result_path)
        if result is not None:
            seen_result = True
            state = result["state"]
            if state == "running":
                running = True
            elif state == "starting" and running:
                raise ValueError("Native session regressed to starting")
            elif state in ("exited", "redirected"):
                if state == "redirected":
                    _log("redirected; stopping the prefix for the play session")
                else:
                    code = result["exit_code"]
                    label = "exception status" if code in EXCEPTION_STATUSES else "target status"
                    _log(f"{label} 0x{code:08x} ({code})")
                deadline = time.monotonic() + cleanup_timeout
                _let_helper_end(helper_host, waiter, interrupted, cleanup_timeout)
                _cleanup(server, env, deadline, interrupted)
                # Prefix shutdown can change the host exit status. The
                # native result, not that host status, identifies game exit.
                _wait(helper_host, deadline, interrupted, "Helper has not ended after cleanup")
                operation_guard.check_inactive(prefix)
                _check_interrupt(interrupted)
                if time.monotonic() >= deadline:
                    raise TimeoutError("Cleanup deadline expired")
                if state == "redirected":
                    return REDIRECTED
                return 1 if code else 0
            elif state in ("failed", "uncertain"):
                message = "{}: {}; prefix left running; use explicit stop if needed".format(
                    state, result["reason"]
                )
                if result["reason"] == "startup_timeout":
                    raise TimeoutError(message)
                raise ValueError(message)
        elif seen_result:
            raise ValueError("Native session result disappeared")
        if not running and time.monotonic() >= startup_deadline:
            raise TimeoutError(
                "Startup deadline expired; prefix left running; use explicit stop if needed"
            )
        if host_status is not None:
            raise ValueError(
                f"Helper ended with status {host_status} without a final native result"
            )
        if running:
            # The rest of the session: the result's folder, the helper's exit
            # and a signal each end this wait at once.
            waiter.wait()
        else:
            time.sleep(POLL_SECONDS)


def run(
    prefix,
    wine,
    helper,
    command,
    watch=(),
    desktop=None,
    startup_timeout=300,
    cleanup_timeout=15,
    audio=None,
    settings=False,
    redirect=None,
    redirect_except=(),
    cwd=None,
    retina=None,
):
    """Return 0/1 for a confirmed target exit; raise on supervision failure.

    cwd is the working directory of the Wine process that starts the target
    (its Windows current directory), usually the game folder. Only that child
    gets it: this process is started from a neutral folder, because `python -m`
    puts its working directory first on sys.path and a game folder is writable
    by the game and by third-party files laid over it.

    With redirect, a process of that executable started inside the session is
    stopped unless one of its arguments starts with a redirect_except switch;
    the prefix is then shut down and run returns REDIRECTED.
    Optional audio/settings registry writes share the native startup deadline.
    retina "on" sets the Wine Mac driver's RetinaMode; "off" removes it only
    when the hub set it and writes nothing otherwise (_retina_plan). When either
    changed the registry, the prefix's wineserver is waited for before the
    launch, so no Wine process the registry write started keeps the old value.
    main() maps failures to CLI dispositions. Call on the main thread because
    run and stop temporarily handle SIGINT, SIGTERM and SIGHUP.
    """
    startup_timeout = _timeout(startup_timeout)
    cleanup_timeout = _timeout(cleanup_timeout)
    if startup_timeout > 0xFFFFFFFE / 1000:
        raise ValueError("Startup timeout exceeds the native millisecond range")
    _validate_run_args(command, settings, watch, redirect, redirect_except, cwd, desktop)
    operation_guard.held(prefix)
    prefix = _owned_prefix(prefix)
    wine, server, env = _runtime(wine, prefix)
    if not Path(helper).is_file():
        raise ValueError(f"Native session helper is missing: {helper}")
    home = Path.home().resolve()
    # held() checks the prefix parent even when a temporary prefix needs its
    # private result directory elsewhere. Keep all results beneath home.
    result_parent = prefix.parent if home in prefix.parents else home
    _log(
        f"{datetime.now(UTC).isoformat()} prefix={prefix!s} runtime={wine!s} executable={str(command[0])!r}"
    )
    helper_host = None
    with _signals() as interrupted:
        directory = Path(
            tempfile.mkdtemp(prefix="." + prefix.name + ".session-", dir=str(result_parent))
        )
        result_path = directory / "result.json"
        try:
            startup_deadline = time.monotonic() + startup_timeout
            retina_write, retina_marker = _retina_plan(prefix, retina)
            preparation = _preparation(command, audio, retina_write, settings)
            unapplied = _unapplied(prefix, preparation)
            _prepare(wine, env, unapplied, startup_deadline, interrupted)
            retina_written = retina_write in unapplied
            # Every registry write above succeeded, or run() has raised. The
            # marker follows the registry before the wait, which can fail.
            if retina_marker == "create" and retina_written:
                _update_retina_marker(prefix, "create")
            elif retina_marker == "remove" and (retina_write is None or retina_written):
                _update_retina_marker(prefix, "remove")
            if retina_written:
                _wineserver(
                    server,
                    "-w",
                    env,
                    startup_deadline,
                    interrupted,
                    "Wine preparation deadline expired",
                )
            _check_interrupt(interrupted)
            remaining = startup_deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Startup deadline expired before native launch")
            args = [
                str(wine),
                str(helper),
                "--result",
                str(result_path),
                "--startup-ms",
                str(math.ceil(remaining * 1000)),
            ]
            for path in watch:
                args.extend(["--watch", str(path)])
            if redirect is not None:
                args.extend(["--redirect", str(redirect)])
                for switch in redirect_except:
                    args.extend(["--redirect-except", switch])
            if desktop is not None:
                args.extend(["--desktop", desktop])
            args.extend(["--"] + [str(arg) for arg in command])
            _check_interrupt(interrupted)
            helper_host = subprocess.Popen(
                args,
                env=env,
                cwd=None if cwd is None else str(cwd),
                close_fds=True,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                umask=0o077,
            )
            waiter = ChildWait(helper_host.pid, directory)
            try:
                return _supervise(
                    helper_host,
                    result_path,
                    server,
                    env,
                    prefix,
                    startup_deadline,
                    cleanup_timeout,
                    interrupted,
                    waiter,
                )
            finally:
                waiter.close()
        finally:
            ended = helper_host is None
            try:
                if helper_host is not None:
                    ended = _terminate(helper_host)
            finally:
                if ended:
                    shutil.rmtree(directory)
                else:
                    # ended is False only when helper_host is set.
                    pid = helper_host.pid  # type: ignore[union-attr]
                    _log(f"helper PID {pid} has not ended; retained result directory {directory}")
            _check_interrupt(interrupted)


def stop(prefix, wine, cleanup_timeout=15):
    """Explicitly stop an owned prefix, even while another operation holds it."""
    cleanup_timeout = _timeout(cleanup_timeout)
    prefix = _owned_prefix(prefix)
    wine, server, env = _runtime(wine, prefix)
    _log(f"{datetime.now(UTC).isoformat()} explicit stop prefix={prefix!s} runtime={wine!s}")
    with _signals() as interrupted:
        try:
            attached = operation_guard.attached(prefix)
        except (OSError, ValueError, RuntimeError) as error:
            _log(f"cannot list the prefix's processes: {error}")
            attached = set()
        deadline = time.monotonic() + cleanup_timeout
        _cleanup(server, env, deadline, interrupted)
        operation_guard.check_inactive(prefix)
        _check_interrupt(interrupted)
        if time.monotonic() >= deadline:
            raise TimeoutError("Cleanup deadline expired")
        # wineserver can exit before its clients do. Ubisoft Connect then kept its
        # Dock and menu bar icons, with nothing left that could close it.
        # A session started since then is not ours to end.
        if attached:
            operation_guard.reap(prefix, only=attached)
        _check_interrupt(interrupted)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    launch = actions.add_parser("run")
    halt = actions.add_parser("stop")
    for action in (launch, halt):
        action.add_argument("--prefix", required=True)
        action.add_argument("--wine", required=True)
        action.add_argument("--cleanup-timeout", type=float, default=15)
    launch.add_argument("--helper", required=True)
    launch.add_argument("--watch", action="append", default=[])
    launch.add_argument("--desktop")
    launch.add_argument("--audio", choices=("on", "off"))
    launch.add_argument("--retina", choices=("on", "off"))
    launch.add_argument("--settings", action="store_true")
    launch.add_argument("--redirect")
    launch.add_argument("--redirect-except", action="append", default=[])
    launch.add_argument("--startup-timeout", type=float, default=300)
    launch.add_argument("--cwd")
    launch.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.action == "stop":
            return stop(args.prefix, args.wine, args.cleanup_timeout)
        if not args.command or args.command[0] != "--":
            raise ValueError("Separate the executable and its arguments with --")
        return run(
            args.prefix,
            args.wine,
            args.helper,
            args.command[1:],
            args.watch,
            args.desktop,
            args.startup_timeout,
            args.cleanup_timeout,
            args.audio,
            args.settings,
            args.redirect,
            args.redirect_except,
            args.cwd,
            args.retina,
        )
    except InterruptedError as error:
        _log(error.args[1] if len(error.args) > 1 else str(error))
        return 128 + error.errno  # type: ignore[operator]  # _check_interrupt always sets errno
    except (TimeoutError, subprocess.TimeoutExpired) as error:
        _log(str(error))
        return 124
    except (OSError, ValueError, RuntimeError) as error:
        _log(str(error))
        return 2


if __name__ == "__main__":
    sys.exit(main())
