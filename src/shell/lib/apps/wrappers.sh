#!/bin/bash
# Installed apps contain a small shell entry point; support files live outside the checkout.

# shellcheck source=src/shell/lib/apps/payload.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/apps/payload.sh"
# shellcheck source=src/shell/lib/apps/icons.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/apps/icons.sh"
# shellcheck source=src/shell/lib/plist.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/plist.sh"

# Ownership marker of an app wrapper's Contents (a launcher folder's is in common.sh).
readonly APP_MARKER=.trackmania-mac-app
# The wrapper's executable (CFBundleExecutable), and so its process name.
readonly WRAPPER_EXECUTABLE=TrackManiaMac
# Settings an installed launcher records in config/installation.sh, in order.
readonly LAUNCHER_SETTINGS=(TRACKMANIA_MAC_TITLE TRACKMANIA_MAC_ROOT TRACKMANIA_MAC_PREFIX TRACKMANIA_MAC_USERDATA TRACKMANIA_MAC_SUPPORT TRACKMANIA_MAC_RUNTIME
  TRACKMANIA_MAC_LAUNCHER TRACKMANIA_MAC_APP TRACKMANIA_MAC_WINDOW_SIZE TRACKMANIA_MAC_AUDIO TRACKMANIA_MAC_X87 TRACKMANIA_MAC_RENDERER
  TRACKMANIA_MAC_RESOLUTION TRACKMANIA_MAC_FRAME_RATE)

# publish_file TEMP DEST — atomic rename of a file staged next to DEST.
publish_file() {
  mv -f "$1" "$2" || { rm -f "$1"; die "Cannot write $2"; }
}

# resolve_app_icon — print a temporary .icns for the wrappers: the cached game
# icon (unless the registry sets game_icon false), else the bundled artwork
# converted once, else nothing.
resolve_app_icon() {
  local cache="${TRACKMANIA_MAC_SUPPORT}/icons/${TRACKMANIA_MAC_TITLE}.icns"
  local bundled="${TRACKMANIA_MAC_PROJECT_DIR}/assets/titles/${TRACKMANIA_MAC_TITLE}.png" out
  out="$(mktemp "${TMPDIR:-/tmp}/trackmania-mac-icon.XXXXXX")" || return 0
  if test "${TRACKMANIA_MAC_TITLE_GAME_ICON:-true}" != false && test -f "$cache" && test ! -L "$cache" && cp "$cache" "$out"; then
    printf '%s\n' "$out"
  elif test -f "$bundled" && icon_tool --from-png "$bundled" "$out" 2>/dev/null && test -s "$out"; then
    printf '%s\n' "$out"
  else
    rm -f "$out"
  fi
}

check_app_target() {
  local path="$1" entry
  local contents="${path}/Contents"
  for entry in "$path" "$contents" "${contents}/MacOS" "${contents}/Resources" "${contents}/Info.plist" "${contents}/${APP_MARKER}" \
    "${contents}/${LEGACY_APP_MARKER}" "${contents}/MacOS/${WRAPPER_EXECUTABLE}" \
    "${contents}/MacOS/${LEGACY_WRAPPER_EXECUTABLE}" "${contents}/Resources/AppIcon.icns"; do
    test ! -L "$entry" || die "Refusing a symlink in the managed app: $entry"
  done
  if test -e "$path" && ! has_marker "$contents" "$APP_MARKER" "$LEGACY_APP_MARKER"; then
    # Recognize the previous TMNF launcher when upgrading.
    if ! test -f "${contents}/Info.plist" || ! /usr/libexec/PlistBuddy \
      -c 'Print CFBundleIdentifier' "${contents}/Info.plist" 2>/dev/null | grep -Fxq "$LEGACY_LAUNCHER_APP_ID"; then
      die "An unrelated app already exists: $path"
    fi
  fi
}

# write_app PATH NAME ACTION IDENTIFIER [ICON] [MODULE] [CLI] — MODULE and CLI
# (relative to the launcher) default to this release's; a relinked launcher of an
# earlier release passes its own.
write_app() {
  local path="$1" name="$2" action="$3" identifier="$4" icon="${5:-}"
  local module="${6:-${TRACKMANIA_MAC_PYTHON_PACKAGE}.app.launch}" cli="${7:-src/shell/cli/${TRACKMANIA_MAC_CLI_NAME}}"
  local contents="${path}/Contents" tmp
  check_app_target "$path"
  mkdir -p "${contents}/MacOS" "${contents}/Resources"
  # Re-check what mkdir may have raced with: no managed directory is a symlink.
  for tmp in "$path" "$contents" "${contents}/MacOS" "${contents}/Resources"; do
    test ! -L "$tmp" || die "Refusing a symlink in the managed app: $tmp"
  done
  # A missing icon only costs the Finder artwork.
  if test -n "$icon"; then
    tmp="$(mktemp "${contents}/Resources/.AppIcon.XXXXXX")" || die "Cannot stage the app icon."
    cp "$icon" "$tmp" || { rm -f "$tmp"; die "Cannot stage the app icon."; }
    publish_file "$tmp" "${contents}/Resources/AppIcon.icns"
  else
    rm -f "${contents}/Resources/AppIcon.icns"
    warn "No icon available for $name; using the generic app icon."
  fi
  # Order matters for a wrapper being rewritten: the new executable first, then the
  # Info.plist naming it, then the old executable goes. Stopped anywhere, the plist
  # names an executable that exists.
  tmp="$(mktemp "${contents}/MacOS/.${WRAPPER_EXECUTABLE}.XXXXXX")" || die "Cannot stage the app executable."
  # tmnf keeps play.log/configure.log; other titles get their own so a second title's app
  # neither waits on the first's log lock nor mixes output with it.
  local log_name
  log_name="$(title_log_name "$TRACKMANIA_MAC_TITLE" "$action")"
  # shellcheck disable=SC2016 # Generate shell variables for the app's later invocation.
  {
    printf '#!/bin/bash\n'
    printf '%s\n' 'alert() { /usr/bin/osascript -e "display alert \"TrackMania needs attention\" message \"$1\" as critical"; }'
    printf 'python_bin=%q\n' "${TRACKMANIA_MAC_LAUNCHER}/python/bin/python3"
    # Fail closed: never fall back to a python3 found on PATH.
    printf 'if test ! -x "$python_bin"; then\n'
    printf '  alert "The launcher support files are missing. Reinstall the apps from the TrackMania hub."\n'
    printf '  exit 1\nfi\n'
    printf 'PYTHONPATH=%q "$python_bin" -m %s %q %q %q\n' "${TRACKMANIA_MAC_LAUNCHER}/src/python" "$module" \
      "${TRACKMANIA_MAC_LAUNCHER}/${cli}" "$action" "${TRACKMANIA_MAC_LOG_DIR}/${log_name}"
    printf 'status=$?\nif test "$status" -eq 75; then\n'
    printf '  alert "Another TrackMania session is still finishing. Try again in a moment."\n'
    printf 'elif test "$status" -ne 0; then\n'
    printf '  alert "The session failed or its state is uncertain. The game may still be running. Open ~/Library/TrackManiaMacOS/logs in Finder for the launch log."\n'
    printf 'fi\nexit "$status"\n'
  } >"$tmp"
  chmod +x "$tmp"
  publish_file "$tmp" "${contents}/MacOS/${WRAPPER_EXECUTABLE}"
  tmp="$(mktemp "${contents}/.Info.plist.XXXXXX")" || die "Cannot stage Info.plist."
  cat >"$tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>${WRAPPER_EXECUTABLE}</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIdentifier</key><string>$(xml_escape "$identifier")</string>
  <!-- The wrapper only launches and supervises Wine; Wine shows the game's own
       Dock tile. Hiding the wrapper's tile leaves a single icon in the Dock. -->
  <key>LSUIElement</key><true/>
  <key>CFBundleName</key><string>$(xml_escape "$name")</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$(xml_escape "$TRACKMANIA_MAC_VERSION")</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
</dict></plist>
EOF
  publish_file "$tmp" "${contents}/Info.plist"
  rm -f "${contents}/MacOS/${LEGACY_WRAPPER_EXECUTABLE}"
  touch "${contents}/${APP_MARKER}" "$path"  # Finder refreshes a touched bundle's icon.
  # Only once this release's marker is in place: the app is ours at every instant.
  rm -f "${contents}/${LEGACY_APP_MARKER}"
  say "Installed $path"
}

# launch_setting_value SETTING PREVIOUS — the value install_app records for
# SETTING: the one this command has, unless SETTING is a launch option the
# user did not give and PREVIOUS (the replaced launcher's config) records a
# valid one, which is kept.
launch_setting_value() {
  local setting="$1" previous="$2" kept
  case " ${TRACKMANIA_MAC_LAUNCH_SETTINGS[*]} " in
    *" ${setting} "*) ;;
    *) printf '%s\n' "${!setting}"; return 0 ;;
  esac
  case "$TRACKMANIA_MAC_EXPLICIT_LAUNCH_OPTIONS" in
    *" ${setting} "*) printf '%s\n' "${!setting}"; return 0 ;;
  esac
  if test -n "$previous" && kept="$(launcher_config_value "$previous" "${setting#TRACKMANIA_MAC_}")" \
    && launch_option_valid "$setting" "$kept"; then
    printf '%s\n' "$kept"
  else
    printf '%s\n' "${!setting}"
  fi
}

# keep_launcher_python STAGING — when STAGING has no bundled Python and the
# managed launcher being replaced has a real python/ directory whose interpreter
# is 3.12 or newer, copy it into STAGING.
keep_launcher_python() {
  local staging="$1" live="$TRACKMANIA_MAC_LAUNCHER"
  test ! -x "${staging}/python/bin/python3" || return 0
  test -d "${live}/python" && test ! -L "${live}/python" && test -x "${live}/python/bin/python3" || return 0
  has_marker "$live" "$LAUNCHER_MARKER" "$LEGACY_LAUNCHER_MARKER" || return 0
  if ! "${live}/python/bin/python3" -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1; then
    warn "The launcher's bundled Python is older than 3.12, so it is not kept."
    return 0
  fi
  # A clone where possible, else a copy (see stage_launcher_payload).
  { test "$(umask)" = 0022 && cp -cR "${live}/python" "${staging}/" 2>/dev/null; } \
    || cp -R "${live}/python" "${staging}/" || die "Cannot copy the launcher's bundled Python."
  say "Keeping the launcher's bundled Python."
}

# retire_settings_app — remove the separate Settings app an earlier release
# installed beside the Game app, when it is ours (the check uninstall uses);
# the hub opens the game's launcher instead (`hub run TITLE launcher`). Anything
# else at that path is kept with a warning. Call it holding the app lock.
retire_settings_app() {
  TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
    trackmania_mac_python -m trackmania_mac.guard.uninstall retire-settings-app --root "$TRACKMANIA_MAC_ROOT" \
    "$TRACKMANIA_MAC_APP" \
    || warn "Could not remove the Settings app of an earlier release; remove it from Applications yourself."
}

install_app() {
  local staging setting value cleanup previous=""
  local game_name game_id app_icon
  if test "${TRACKMANIA_MAC_APP_OPERATION_FD+x}" != x; then
    trackmania_mac_python -m trackmania_mac.guard.operation_guard app-run "$TRACKMANIA_MAC_PREFIX" \
      /bin/bash "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" app
    return $?
  fi
  trackmania_mac_python -m trackmania_mac.guard.operation_guard app-held "$TRACKMANIA_MAC_PREFIX" \
    || die "Invalid app operation lock."
  validate_managed_layout || die "Unsafe installation layout."
  trackmania_mac_python -m trackmania_mac.guard.managed_paths app-layout \
    "$TRACKMANIA_MAC_APP" "$TRACKMANIA_MAC_LAUNCHER" \
    || die "The Game app and the launcher need separate, non-overlapping destinations."
  check_app_target "$TRACKMANIA_MAC_APP"
  # Refresh the cached game icon before anything is replaced.
  ensure_title_icon || warn "Could not extract the game icon for $TRACKMANIA_MAC_TITLE; using the bundled artwork."
  is_safe_managed_path "$TRACKMANIA_MAC_LAUNCHER" || die "Unsafe launcher path: $TRACKMANIA_MAC_LAUNCHER"
  if managed_launcher_present; then
    previous="${TRACKMANIA_MAC_LAUNCHER}/config/installation.sh"
  fi
  mkdir -p "$(dirname "$TRACKMANIA_MAC_LAUNCHER")"
  staging="$(mktemp -d "$(dirname "$TRACKMANIA_MAC_LAUNCHER")/.launcher-install.XXXXXX")"
  (
    printf -v cleanup 'rm -rf -- %q' "$staging"
    # shellcheck disable=SC2064
    trap "$cleanup" EXIT
    stage_launcher_payload "$TRACKMANIA_MAC_PROJECT_DIR" "$staging"
    # The wrappers run only the launcher's bundled Python and never another
    # python3. A source checkout has none, so it keeps the one the launcher it
    # replaces already has (copied; the live launcher is never moved for this)
    # when that is a real directory of Python 3.12 or newer.
    keep_launcher_python "$staging"
    if test -x "${staging}/python/bin/python3"; then
      # Only a slower start without it, so a failure does not stop the install.
      compile_payload_sources "$staging" checked-hash \
        || warn "Could not compile the launcher's Python modules; it starts a little slower."
    else
      warn "This copy has no bundled Python, so the Game app it installs cannot start, nor can the hub open the game's launcher. Install the app from the TrackMania Mac hub app instead."
    fi
    # printf %q keeps spaces, apostrophes and shell metacharacters literal.
    for setting in "${LAUNCHER_SETTINGS[@]}"; do
      value="$(launch_setting_value "$setting" "$previous")"
      # shellcheck disable=SC2016 # This text executes later, in the installed launcher.
      printf 'if test -z "${%s:-}"; then export %s=%q; fi\n' "$setting" "$setting" "$value"
    done >"${staging}/config/installation.sh"
    touch "${staging}/${LAUNCHER_MARKER}"
    if test -e "$TRACKMANIA_MAC_LAUNCHER"; then
      has_marker "$TRACKMANIA_MAC_LAUNCHER" "$LAUNCHER_MARKER" "$LEGACY_LAUNCHER_MARKER" \
        || die "Refusing to replace an unmanaged launcher directory."
      # Swap atomically: the old launcher stays roll-backable until the new
      # one is fully in place, so a failed move never leaves the machine
      # without an installed launcher.
      sweep_stale "$(dirname "$TRACKMANIA_MAC_LAUNCHER")" '.launcher-previous.*'
      previous="$(mktemp -d "$(dirname "$TRACKMANIA_MAC_LAUNCHER")/.launcher-previous.XXXXXX")"
      mv "$TRACKMANIA_MAC_LAUNCHER" "$previous/launcher"
    fi
    if ! mv "$staging" "$TRACKMANIA_MAC_LAUNCHER"; then
      if test -n "${previous:-}" && test -d "$previous/launcher"; then
        mv "$previous/launcher" "$TRACKMANIA_MAC_LAUNCHER"
        rm -rf -- "$previous"
        die "Cannot install the launcher support directory."
      fi
      rm -rf -- "$TRACKMANIA_MAC_LAUNCHER"
      die "Cannot install the launcher support directory."
    fi
    rm -rf -- "${previous:-/nonexistent}"
  )
  game_name="$(basename "$TRACKMANIA_MAC_APP" .app)"
  # The bundle identifier lives in the title registry (via trackmania_mac_load_title).
  game_id="$TRACKMANIA_MAC_TITLE_BUNDLE_ID_GAME"
  test -n "$game_id" \
    || die "Title $TRACKMANIA_MAC_TITLE has no bundle identifier in ${TRACKMANIA_MAC_TITLES_DIR}/${TRACKMANIA_MAC_TITLE}.json"
  app_icon="$(resolve_app_icon)"
  # The temporary icon goes when the subshell ends, even if write_app dies.
  (
    if test -n "$app_icon"; then
      # shellcheck disable=SC2064
      trap "rm -f -- $(printf %q "$app_icon")" EXIT
    fi
    write_app "$TRACKMANIA_MAC_APP" "$game_name" play "$game_id" "$app_icon"
  ) || exit 1
  # Only the Game app goes in Applications; the hub opens the game's launcher.
  retire_settings_app
}

# --- Relinking after trackmania-mac migrate -------------------------------------------
# trackmania-mac migrate (src/python/trackmania_mac/guard/relocate.py) moved this title's files and
# runs relink-apps once per title, holding the app lock, with
# TRACKMANIA_MAC_RELOCATION_MAP: tab-separated lines `prefix OLD NEW` (a moved folder),
# `exact OLD NEW` (a folder that maps only as a whole) and `set NAME VALUE` (a
# setting to add when a launcher does not record it). The launcher keeps its own
# code and runtime version until the next Update; only recorded paths change.

# relocated_path VALUE — VALUE's new spelling: an exact entry first, then the
# longest moved folder VALUE is or lies in; VALUE itself when nothing moved.
relocated_path() {
  local value="$1" kind old new best="" best_new=""
  while IFS=$'\t' read -r kind old new; do
    case "$kind" in
      exact)
        if test "$value" = "$old"; then
          printf '%s\n' "$new"
          return 0
        fi
        ;;
      prefix)
        if { test "$value" = "$old" || [[ "$value" == "$old"/* ]]; } && test "${#old}" -gt "${#best}"; then
          best="$old"
          best_new="$new"
        fi
        ;;
    esac
  done <<<"$TRACKMANIA_MAC_RELOCATION_MAP"
  if test -n "$best"; then
    printf '%s%s\n' "$best_new" "${value#"$best"}"
  else
    printf '%s\n' "$value"
  fi
}

# relocated_from PATH — every old spelling of PATH, one per line.
relocated_from() {
  local value="$1" kind old new
  while IFS=$'\t' read -r kind old new; do
    test "$kind" = prefix || continue
    if test "$value" = "$new" || [[ "$value" == "$new"/* ]]; then
      printf '%s%s\n' "$old" "${value#"$new"}"
    fi
  done <<<"$TRACKMANIA_MAC_RELOCATION_MAP"
}

# shell_word_value WORD — print the value of one word as `printf %q` writes it
# (plain characters, backslash escapes, '' and $'...' with octal escapes),
# decoded without running anything. Fails on anything else: unquoted ; $( `
# spaces or quotes, and any control character in the value.
shell_word_value() {
  local word="$1" out="" char code LC_ALL=C backslash="\\" quote="'"
  # Outside quotes %q escapes every shell metacharacter except ~, and # after the
  # first character, so only these stand bare.
  local plain="^[^][[:space:][:cntrl:]${backslash}${backslash}${quote}\"\$\`;&|<>(){}*?!]"
  if test "$word" = "''"; then
    printf '\n'
    return 0
  fi
  test -n "$word" || return 1
  while test -n "$word"; do
    char="${word:0:1}"
    if test "$char" = "$backslash"; then
      test "${#word}" -ge 2 || return 1
      out="${out}${word:1:1}"
      word="${word:2}"
    elif test "${word:0:2}" = "\$'"; then
      word="${word:2}"
      while :; do
        test -n "$word" || return 1
        char="${word:0:1}"
        if test "$char" = "$quote"; then
          word="${word:1}"
          break
        elif test "$char" = "$backslash"; then
          if [[ "$word" =~ ^\\([0-7]{1,3}) ]]; then
            code="${BASH_REMATCH[1]}"
            test "$((8#$code))" -ge 32 || return 1
            printf -v char '%b' "\\0${code}"
            word="${word:$((1 + ${#code}))}"
          elif test "${word:1:1}" = "$backslash" || test "${word:1:1}" = "$quote"; then
            char="${word:1:1}"
            word="${word:2}"
          else
            return 1
          fi
          out="${out}${char}"
        else
          # Inside $'...' everything but a control character is literal.
          [[ "$char" != [[:cntrl:]] ]] || return 1
          out="${out}${char}"
          word="${word:1}"
        fi
      done
    elif [[ "$char" =~ $plain ]] && { test "$char" != "#" || test "$word" != "$1"; }; then
      out="${out}${char}"
      word="${word:1}"
    else
      return 1
    fi
  done
  [[ "$out" != *[[:cntrl:]]* ]] || return 1
  printf '%s\n' "$out"
}

# The form of one setting line install_app writes; group 3 is one %q word.
readonly LAUNCHER_SETTING_LINE='^if test -z "\$\{([A-Z0-9_]+):-\}"; then export ([A-Z0-9_]+)=(.+); fi$'

# launcher_config_settings FILE — print the settings of an installed launcher's
# config/installation.sh as NAME<tab>VALUE lines, values decoded and never run.
# Fails unless FILE is a plain file whose every line is blank, a comment or a
# setting exactly as install_app writes it.
launcher_config_settings() {
  # C: a value may hold part of a UTF-8 character raw and the rest as octal.
  local file="$1" line value LC_ALL=C
  test -f "$file" && test ! -L "$file" || return 1
  while IFS= read -r line || test -n "$line"; do
    case "$line" in ''|'#'*) continue ;; esac
    [[ "$line" =~ $LAUNCHER_SETTING_LINE ]] && test "${BASH_REMATCH[1]}" = "${BASH_REMATCH[2]}" || return 1
    value="$(shell_word_value "${BASH_REMATCH[3]}")" || return 1
    printf '%s\t%s\n' "${BASH_REMATCH[1]}" "$value"
  done <"$file"
}

# launcher_config_dialect SETTINGS — the prefix the launcher's release names its
# settings with (this release's or an earlier one's), from its *TITLE line.
launcher_config_dialect() {
  local name value
  while IFS=$'\t' read -r name value; do
    case "$name" in
      TRACKMANIA_MAC_TITLE) printf 'TRACKMANIA_MAC_\n'; return 0 ;;
      "${LEGACY_ENV_PREFIX}TITLE") printf '%s\n' "$LEGACY_ENV_PREFIX"; return 0 ;;
    esac
  done <<<"$1"
  return 1
}

# launcher_config_value FILE KEY — the value FILE records for KEY (a setting
# name without its prefix, such as AUDIO); fails when it records none or the
# file is not in the expected form.
launcher_config_value() {
  local settings dialect name value
  settings="$(launcher_config_settings "$1")" || return 1
  dialect="$(launcher_config_dialect "$settings")" || return 1
  while IFS=$'\t' read -r name value; do
    if test "$name" = "${dialect}$2"; then
      printf '%s\n' "$value"
      return 0
    fi
  done <<<"$settings"
  return 1
}

# update_launcher_config FILE KEY VALUE [KEY VALUE ...] — record each KEY (a
# setting name without its prefix) as VALUE in an installed launcher's config,
# in the launcher's own dialect: its line is replaced, or added when missing.
# Every other line stays as it is. Fails, changing nothing, unless the file is
# in the form launcher_config_settings accepts.
update_launcher_config() {
  local file="$1" settings dialect line name tmp index LC_ALL=C
  local -a keys=() values=() written=()
  shift
  while test "$#" -ge 2; do
    keys+=("$1")
    values+=("$2")
    written+=("")
    shift 2
  done
  settings="$(launcher_config_settings "$file")" || return 1
  dialect="$(launcher_config_dialect "$settings")" || return 1
  tmp="$(mktemp "$(dirname "$file")/.installation.XXXXXX")" || die "Cannot stage $file"
  # shellcheck disable=SC2094 # $tmp is a new file beside $file, published afterwards.
  while IFS= read -r line || test -n "$line"; do
    if [[ "$line" =~ $LAUNCHER_SETTING_LINE ]]; then
      name="${BASH_REMATCH[1]}"
      for ((index = 0; index < ${#keys[@]}; index++)); do
        if test "$name" = "${dialect}${keys[index]}"; then
          # shellcheck disable=SC2016 # This text executes later, in the installed launcher.
          printf 'if test -z "${%s:-}"; then export %s=%q; fi\n' "$name" "$name" "${values[index]}"
          written[index]=1
          continue 2
        fi
      done
    fi
    printf '%s\n' "$line"
  done <"$file" >"$tmp"
  for ((index = 0; index < ${#keys[@]}; index++)); do
    test -z "${written[index]}" || continue
    name="${dialect}${keys[index]}"
    # shellcheck disable=SC2016 # This text executes later, in the installed launcher.
    printf 'if test -z "${%s:-}"; then export %s=%q; fi\n' "$name" "$name" "${values[index]}" >>"$tmp"
  done
  publish_file "$tmp" "$file"
}

# relink_launcher_config FILE — rewrite the recorded paths that moved. Every line
# must be blank, a comment, or a setting exactly as install_app writes it, with a
# value that is one %q word; the value is decoded, never run. Anything else and
# the launcher is left alone for a reinstall (status 1).
relink_launcher_config() {
  local file="$1" line name value mapped kind key extra tmp changed=0 dialect="" LC_ALL=C
  local recorded=" "
  test -f "$file" && test ! -L "$file" || return 0
  tmp="$(mktemp "$(dirname "$file")/.installation.XXXXXX")" || die "Cannot stage $file"
  # shellcheck disable=SC2094 # $tmp is a new file beside $file, published afterwards.
  while IFS= read -r line || test -n "$line"; do
    case "$line" in
      ''|'#'*)
        printf '%s\n' "$line"
        continue
        ;;
    esac
    if ! [[ "$line" =~ $LAUNCHER_SETTING_LINE ]] || test "${BASH_REMATCH[1]}" != "${BASH_REMATCH[2]}" \
      || ! value="$(shell_word_value "${BASH_REMATCH[3]}")"; then
      rm -f "$tmp"
      warn "Leaving the launcher in $(dirname "$(dirname "$file")") unchanged: its settings are not in the expected form. Reinstall the apps from the hub."
      return 1
    fi
    name="${BASH_REMATCH[1]}"
    recorded="${recorded}${name} "
    case "$name" in *_TITLE) dialect="${name%TITLE}" ;; esac
    mapped="$(relocated_path "$value")"
    if test "$mapped" != "$value"; then
      changed=1
      # shellcheck disable=SC2016 # This text executes later, in the installed launcher.
      printf 'if test -z "${%s:-}"; then export %s=%q; fi\n' "$name" "$name" "$mapped"
    else
      printf '%s\n' "$line"
    fi
  done <"$file" >"$tmp"
  # Settings the launcher must gain, named in its own release's dialect.
  while IFS=$'\t' read -r kind key extra; do
    test "$kind" = set && test -n "$dialect" || continue
    [[ "$key" =~ ^[A-Z0-9_]+$ ]] || continue
    case "$recorded" in *" ${dialect}${key} "*) continue ;; esac
    changed=1
    # shellcheck disable=SC2016 # This text executes later, in the installed launcher.
    printf 'if test -z "${%s:-}"; then export %s=%q; fi\n' "${dialect}${key}" "${dialect}${key}" "$extra" >>"$tmp"
  done <<<"$TRACKMANIA_MAC_RELOCATION_MAP"
  if test "$changed" = 1; then
    publish_file "$tmp" "$file"
    say "Updated $file"
  else
    rm -f "$tmp"
  fi
}

# launcher_version DIR — the release an installed launcher came from.
launcher_version() {
  local version=""
  if test -f "$1/VERSION"; then
    IFS= read -r version <"$1/VERSION" || true
  elif test -f "$1/pyproject.toml"; then
    version="$(trackmania_mac_project_version "$1" 2>/dev/null)" || version=""
  fi
  printf '%s\n' "${version:-$TRACKMANIA_MAC_VERSION}"
}

# launcher_entry_points DIR — "MODULE<tab>CLI" of the release layout DIR contains:
# a launcher keeps its own code until the next Update, whichever release wrote it.
launcher_entry_points() {
  local dir="$1" package cli
  for package in "$TRACKMANIA_MAC_PYTHON_PACKAGE" "$LEGACY_PYTHON_PACKAGE"; do
    for cli in "$TRACKMANIA_MAC_CLI_NAME" "$LEGACY_CLI_NAME"; do
      if test -f "${dir}/src/python/${package}/app/launch.py" && test -f "${dir}/src/shell/cli/${cli}"; then
        printf '%s.app.launch\tsrc/shell/cli/%s\n' "$package" "$cli"
        return 0
      fi
    done
  done
  return 1
}

# relink_wrapper APP ACTION IDENTIFIER MODULE CLI — point one of our wrappers that
# uses this title's (moved) launcher at its new folder and the new log folder.
relink_wrapper() {
  local app="$1" action="$2" identifier="$3" module="$4" cli="$5" legacy_identifier="${6:-}"
  local contents entry candidate found="" line python current executable
  contents="${app}/Contents"
  test -e "$app" || test -L "$app" || return 0
  current="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "${contents}/Info.plist" 2>/dev/null)" || current=""
  # The executable the plist names: this release's or an earlier one's, never another.
  executable="$(/usr/libexec/PlistBuddy -c 'Print CFBundleExecutable' "${contents}/Info.plist" 2>/dev/null)" \
    || executable=""
  case "$executable" in
    "$WRAPPER_EXECUTABLE"|"$LEGACY_WRAPPER_EXECUTABLE") ;;
    *) executable="" ;;
  esac
  entry="${contents}/MacOS/${executable:-${LEGACY_WRAPPER_EXECUTABLE}}"
  if test -L "$app" || ! has_marker "$contents" "$APP_MARKER" "$LEGACY_APP_MARKER" \
    || test ! -f "$entry" || test -L "$entry" \
    || { test "$current" != "$identifier" && { test -z "$legacy_identifier" || test "$current" != "$legacy_identifier"; }; }; then
    warn "Leaving $app unchanged: it is not an app this hub installed for $TRACKMANIA_MAC_TITLE_NAME."
    return 0
  fi
  # The Python the wrapper runs, decoded: the locale that wrote it chose the quoting.
  line="$(grep -m 1 '^python_bin=' "$entry")" || line=""
  python="$(shell_word_value "${line#python_bin=}")" || python=""
  while IFS= read -r candidate; do
    if test -n "$python" && test "$python" = "${candidate}/python/bin/python3"; then
      found="$candidate"
      break
    fi
  done < <(relocated_from "$TRACKMANIA_MAC_LAUNCHER"; printf '%s\n' "$TRACKMANIA_MAC_LAUNCHER")
  if test -z "$found"; then
    warn "Leaving $app unchanged: it uses another launcher. Reinstall the apps from the hub."
    return 0
  fi
  # Nothing to do once it already names this launcher, the new log folder, this
  # release's bundle identifier, marker and executable; otherwise write_app converts them.
  if test "$found" = "$TRACKMANIA_MAC_LAUNCHER" && grep -Fq "$(printf '%q' "$TRACKMANIA_MAC_LOG_DIR")/" "$entry" \
    && test "$current" = "$identifier" && test ! -e "${contents}/${LEGACY_APP_MARKER}" \
    && test "$executable" = "$WRAPPER_EXECUTABLE" && test ! -e "${contents}/MacOS/${LEGACY_WRAPPER_EXECUTABLE}"; then
    return 0
  fi
  rewrite_wrapper "$app" "$action" "$identifier" "$module" "$cli"
}

# rewrite_wrapper APP ACTION IDENTIFIER MODULE CLI — write one of our wrappers
# again in place, named after its folder, for this title's launcher at the
# release it came from (MODULE and CLI from launcher_entry_points), keeping its icon.
rewrite_wrapper() {
  local app="$1" action="$2" identifier="$3" module="$4" cli="$5" icon=""
  local artwork="${1}/Contents/Resources/AppIcon.icns"
  if test -f "$artwork" && test ! -L "$artwork"; then
    icon="$(mktemp "${TMPDIR:-/tmp}/trackmania-mac-icon.XXXXXX")" || icon=""
    test -z "$icon" || cp "$artwork" "$icon" || icon=""
  fi
  (
    if test -n "$icon"; then
      # shellcheck disable=SC2064
      trap "rm -f -- $(printf %q "$icon")" EXIT
    fi
    TRACKMANIA_MAC_VERSION="$(launcher_version "$TRACKMANIA_MAC_LAUNCHER")" \
      write_app "$app" "$(basename "$app" .app)" "$action" "$identifier" "$icon" "$module" "$cli"
  ) || exit 1
}

# relink_apps — the relink-apps command. Per title: the launcher's recorded
# paths, then its Game app wrapper; the Settings app an earlier release
# installed is removed. A later per-title conversion step belongs here.
relink_apps() {
  local entry_points module cli
  test -n "${TRACKMANIA_MAC_RELOCATION_MAP:-}" || die "relink-apps only runs inside trackmania-mac migrate."
  trackmania_mac_python -m trackmania_mac.guard.operation_guard app-lock-held - || die "Invalid app operation lock."
  # Whatever state the launcher is in: the hub opens the game's launcher now.
  retire_settings_app
  test -d "$TRACKMANIA_MAC_LAUNCHER" && test ! -L "$TRACKMANIA_MAC_LAUNCHER" \
    && has_marker "$TRACKMANIA_MAC_LAUNCHER" "$LAUNCHER_MARKER" "$LEGACY_LAUNCHER_MARKER" || return 0
  relink_launcher_config "${TRACKMANIA_MAC_LAUNCHER}/config/installation.sh" || return 0
  if ! entry_points="$(launcher_entry_points "$TRACKMANIA_MAC_LAUNCHER")"; then
    warn "The $TRACKMANIA_MAC_TITLE_NAME apps are from a release too old to update in place; reinstall them from the hub."
    return 0
  fi
  IFS=$'\t' read -r module cli <<<"$entry_points"
  # Old wrappers become this release's: bundle identifier and marker included.
  relink_wrapper "$TRACKMANIA_MAC_APP" play "$TRACKMANIA_MAC_TITLE_BUNDLE_ID_GAME" "$module" "$cli" \
    "$TRACKMANIA_MAC_TITLE_LEGACY_BUNDLE_ID_GAME"
}

# --- Game defaults -------------------------------------------------------------
# trackmania-mac defaults [--window-size fullscreen|WxH] [--audio on|off] [--x87 on|off]
#   [--resolution game|native|retina] [--frame-rate game|display|60|unlimited]
# records new launch options in this title's installed launcher. The hub's
# Settings window runs it through `hub run TITLE set-defaults`.

# parse_launcher_defaults ARGS — set the launch options the arguments name and
# list them in LAUNCHER_DEFAULTS as "KEY VALUE" pairs (KEY without its prefix).
LAUNCHER_DEFAULTS=()
parse_launcher_defaults() {
  local flag key seen=" "
  LAUNCHER_DEFAULTS=()
  while test "$#" -gt 0; do
    flag="$1"
    case "$flag" in
      --window-size) key=WINDOW_SIZE ;;
      --audio) key=AUDIO ;;
      --x87) key=X87 ;;
      --resolution) key=RESOLUTION ;;
      --frame-rate) key=FRAME_RATE ;;
      *) die "Unknown option: $flag (use --window-size, --audio, --x87, --resolution and --frame-rate)" ;;
    esac
    test "$#" -ge 2 || die "$flag needs a value."
    case "$seen" in *" $key "*) die "Give $flag only once." ;; esac
    seen="${seen}${key} "
    printf -v "TRACKMANIA_MAC_${key}" '%s' "$2"
    LAUNCHER_DEFAULTS+=("$key" "$2")
    shift 2
  done
  test "${#LAUNCHER_DEFAULTS[@]}" -gt 0 || die "Choose at least one of --window-size, --audio, --x87, --resolution and --frame-rate."
}

# launcher_defaults ARGS — the defaults command, holding the prefix lock (so a
# running game blocks it) and the app lock install_app takes.
launcher_defaults() {
  local config="${TRACKMANIA_MAC_LAUNCHER}/config/installation.sh" index label
  if test "${TRACKMANIA_MAC_APP_OPERATION_FD+x}" != x; then
    trackmania_mac_python -m trackmania_mac.guard.operation_guard app-run "$TRACKMANIA_MAC_PREFIX" \
      /bin/bash "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults "$@"
    return $?
  fi
  trackmania_mac_python -m trackmania_mac.guard.operation_guard app-held "$TRACKMANIA_MAC_PREFIX" \
    || die "Invalid app operation lock."
  parse_launcher_defaults "$@"
  validate_launch_options
  if test -L "$TRACKMANIA_MAC_LAUNCHER" || ! test -d "$TRACKMANIA_MAC_LAUNCHER" \
    || ! has_marker "$TRACKMANIA_MAC_LAUNCHER" "$LAUNCHER_MARKER" "$LEGACY_LAUNCHER_MARKER" \
    || ! test -f "$config"; then
    die "The $TRACKMANIA_MAC_TITLE_NAME apps are not installed. Install them from the hub first."
  fi
  test ! -L "${TRACKMANIA_MAC_LAUNCHER}/config" \
    || die "The launcher settings folder is a symlink: ${TRACKMANIA_MAC_LAUNCHER}/config"
  update_launcher_config "$config" "${LAUNCHER_DEFAULTS[@]}" \
    || die "The $TRACKMANIA_MAC_TITLE_NAME launch settings are not in the expected form. Reinstall the apps from the hub."
  for ((index = 0; index < ${#LAUNCHER_DEFAULTS[@]}; index += 2)); do
    case "${LAUNCHER_DEFAULTS[index]}" in
      WINDOW_SIZE) label=Display ;;
      AUDIO) label=Sound ;;
      RESOLUTION) label=Resolution ;;
      FRAME_RATE) label="Frame rate" ;;
      *) label="x87 acceleration" ;;
    esac
    say "$label for $TRACKMANIA_MAC_TITLE_NAME: ${LAUNCHER_DEFAULTS[index + 1]}"
  done
  say "The new settings apply the next time the game starts."
}

# --- Renaming the app ----------------------------------------------------------
# trackmania-mac rename-apps NAME|--name=NAME|--reset gives this title's Game app
# the name NAME gives, or the registry's again. The hub runs it through
# `hub run TITLE rename-apps`. src/python/trackmania_mac/guard/app_rename.py
# checks and moves the app and records the name in the title's app-name file;
# this shell only takes the locks, removes the Settings app of an earlier
# release first (it would keep its old name), and brings the bundle and the
# launcher's recorded path up to date.

# parse_rename_apps ARGS — set RENAME_APPS_ARGUMENT to the guard's --name=NAME
# or --reset, or die. The name itself is checked by the guard.
RENAME_APPS_ARGUMENT=""
parse_rename_apps() {
  test "$#" -eq 1 || die "Give one new name, or --reset (trackmania-mac rename-apps NAME|--reset)."
  case "$1" in
    --reset) RENAME_APPS_ARGUMENT=--reset ;;
    --name=*) RENAME_APPS_ARGUMENT="$1" ;;
    -*) die "Unknown option: $1 (use NAME, --name=NAME or --reset)" ;;
    *) RENAME_APPS_ARGUMENT="--name=$1" ;;
  esac
}

# rename_apps ARGS — the rename-apps command, holding the prefix lock (so a
# running game blocks it) and the app lock install_app takes.
rename_apps() {
  local config="${TRACKMANIA_MAC_LAUNCHER}/config/installation.sh" entry_points module cli result
  local _trackmania_mac_renamed_app="" _trackmania_mac_renamed=""
  if test "${TRACKMANIA_MAC_APP_OPERATION_FD+x}" != x; then
    trackmania_mac_python -m trackmania_mac.guard.operation_guard app-run "$TRACKMANIA_MAC_PREFIX" \
      /bin/bash "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" rename-apps "$@"
    return $?
  fi
  trackmania_mac_python -m trackmania_mac.guard.operation_guard app-held "$TRACKMANIA_MAC_PREFIX" \
    || die "Invalid app operation lock."
  parse_rename_apps "$@"
  if test -L "$TRACKMANIA_MAC_LAUNCHER" || ! test -d "$TRACKMANIA_MAC_LAUNCHER" \
    || ! has_marker "$TRACKMANIA_MAC_LAUNCHER" "$LAUNCHER_MARKER" "$LEGACY_LAUNCHER_MARKER" \
    || ! test -f "$config"; then
    die "The $TRACKMANIA_MAC_TITLE_NAME apps are not installed. Install them from the hub first."
  fi
  test ! -L "${TRACKMANIA_MAC_LAUNCHER}/config" \
    || die "The launcher settings folder is a symlink: ${TRACKMANIA_MAC_LAUNCHER}/config"
  launcher_config_settings "$config" >/dev/null \
    || die "The $TRACKMANIA_MAC_TITLE_NAME launch settings are not in the expected form. Reinstall the apps from the hub."
  entry_points="$(launcher_entry_points "$TRACKMANIA_MAC_LAUNCHER")" \
    || die "The $TRACKMANIA_MAC_TITLE_NAME apps are from a release too old to rename; reinstall them from the hub."
  IFS=$'\t' read -r module cli <<<"$entry_points"
  retire_settings_app
  result="$(TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
    trackmania_mac_python -m trackmania_mac.guard.app_rename rename "$TRACKMANIA_MAC_ROOT" \
    "$TRACKMANIA_MAC_APP" "$RENAME_APPS_ARGUMENT")" \
    || exit 1
  # The guard prints shell-quoted assignments of these two names only.
  eval "$result"
  test -n "$_trackmania_mac_renamed_app" || die "The rename did not report the new app path."
  if test "$_trackmania_mac_renamed" != 1; then
    say "The app is already named $(basename "$_trackmania_mac_renamed_app" .app)."
    return 0
  fi
  # The app works from here on: a bundle name or recorded path left behind only
  # looks wrong, and the next reinstall of the app replaces it.
  (rewrite_wrapper "$_trackmania_mac_renamed_app" play "$TRACKMANIA_MAC_TITLE_BUNDLE_ID_GAME" "$module" "$cli" >/dev/null) \
    || warn "Could not update the name inside $_trackmania_mac_renamed_app."
  update_launcher_config "$config" APP "$_trackmania_mac_renamed_app" \
    || warn "Could not record the new app path in $config. Reinstall the app from the hub."
  say "Renamed the app to $(basename "$_trackmania_mac_renamed_app" .app)."
}
