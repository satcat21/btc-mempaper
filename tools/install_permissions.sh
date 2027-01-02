#!/usr/bin/env bash
# install_permissions.sh
# Installs everything mempaper needs to act on the system as its own service
# user, without ever being root itself:
#
#   - the polkit rule + pkla granting NetworkManager control (setup hotspot)
#   - the scoped /etc/sudoers.d/mempaper grant set
#   - the /usr/local/bin/mempaper-* wrappers those grants point at
#     (apt install, Python upgrade, post-install, permissions refresh,
#      Wi-Fi clear, saved-Wi-Fi check)
#
# Run once on the Raspberry Pi:
#   sudo bash ~/btc-mempaper/tools/install_permissions.sh mempaper
#
# After that a release changing this file re-applies itself through the web
# updater, via the refresh wrapper installed below.
#
# Root never runs or reads code from the checkout afterwards: the service user
# can write there, so that would make it root. The files listed in
# root_files.txt are copied to /usr/local/lib/mempaper, owned by root, and the
# wrappers use those. Running this by hand from a checkout is the one moment
# the checkout is trusted, including the release key in pubkey.asc.

set -e

# What was done step by step, for a run over SSH. During an update, where
# verify_release.py names the release, the log only shows the results.
detail() {
    [ -n "${MEMPAPER_RELEASE:-}" ] || echo "$1"
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RULES_SRC="${SCRIPT_DIR}/90-mempaper-wifi.rules"
RULES_DEST="/etc/polkit-1/rules.d/90-mempaper-wifi.rules"
# Whose grants these are. Not a preference: it is whichever account systemd
# actually starts mempaper as, so read it out of the unit file rather than
# guess. The default used to be 'pi', from when this script only handled Wi-Fi
# and was run by hand on a fresh Pi. That became a quiet trap once the app ran
# as its own user — `sudo bash tools/install_permissions.sh` with no argument
# wrote a complete, valid, correctly-validated grant set for the wrong account,
# printed every tick, and left the service unable to do a single privileged
# thing. Every message in the app that names this command omits the argument,
# so that was the common case, not the exotic one.
_detect_service_user() {
    local u
    u=$(sed -n 's/^[[:space:]]*User=//p' /etc/systemd/system/mempaper.service 2>/dev/null \
        | head -1 | tr -d '[:space:]')
    if [ -n "$u" ]; then
        echo "$u"
    else
        echo mempaper
    fi
}
SERVICE_USER="${1:-$(_detect_service_user)}"   # pass a different user as the first argument if needed

if [ "$(id -u)" != "0" ]; then
    echo "❌  This script must be run with sudo."
    echo "    sudo bash $0"
    exit 1
fi

# A sudoers file naming an account that does not exist is still syntactically
# valid — visudo accepts it and this script would report success — so a typo in
# the argument produced a device with a perfect grant set that granted nothing.
# Check the account before writing anything that depends on it.
if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
    echo "❌  No such user: '${SERVICE_USER}'"
    echo "    Nothing has been changed. Pass the account mempaper runs as, e.g."
    echo "    sudo bash $0 mempaper"
    exit 1
fi
detail "👤 Installing permissions for service user: ${SERVICE_USER}"

cp "${RULES_SRC}" "${RULES_DEST}"
chmod 644 "${RULES_DEST}"
detail "✅ polkit rule written: ${RULES_DEST}"

# --- sudoers: scoped passwordless sudo for all mempaper operations ----------
# settings.modify.system cannot be granted via polkit rules/pkla on
# Raspberry Pi OS Bookworm without polkit-pkla-compat.  A narrow sudoers
# entry is the most reliable approach on embedded Pi OS.
# All rules are restricted to the exact commands mempaper actually runs.
# See docs/SECURITY_GUIDE.md for threat model and rationale.
SUDOERS_FILE="/etc/sudoers.d/mempaper"
# sudo skips files with a dot in their name, so the rules have no effect until
# they are validated and renamed.
SUDOERS_NEW="${SUDOERS_FILE}.new"
# What this file was called when it only carried Wi-Fi grants. Removed once the
# new one is in place, so that a device always has grants.
LEGACY_SUDOERS_FILE="/etc/sudoers.d/mempaper-wifi"
APT_INSTALL_WRAPPER="/usr/local/bin/mempaper-apt-install"
ROOT_LIB="/usr/local/lib/mempaper"
# verify_release.py runs this from a staging directory and says where the
# checkout is. sudo clears the environment, so the service user cannot.
PROJECT_DIR="${MEMPAPER_PROJECT_DIR:-$(dirname "${SCRIPT_DIR}")}"
if [ "${PROJECT_DIR}" = "${ROOT_LIB}" ]; then
    echo "❌  Run this from the mempaper checkout, not from ${ROOT_LIB}."
    exit 1
fi
NMCLI_BIN="$(which nmcli    2>/dev/null || echo /usr/bin/nmcli)"
IW_BIN="$(which iw          2>/dev/null || echo /usr/sbin/iw)"
IPTABLES_BIN="$(which iptables 2>/dev/null || echo /usr/sbin/iptables)"
SYSTEMCTL_BIN="$(which systemctl 2>/dev/null || echo /usr/bin/systemctl)"
IP_BIN="$(which ip          2>/dev/null || echo /usr/sbin/ip)"
RFKILL_BIN="$(which rfkill  2>/dev/null || echo /usr/sbin/rfkill)"
NFT_BIN="$(which nft       2>/dev/null || echo /usr/sbin/nft)"
KILL_BIN="$(which kill      2>/dev/null || echo /bin/kill)"
MOUNT_BIN="$(which mount    2>/dev/null || echo /bin/mount)"
APT_GET_BIN="$(which apt-get 2>/dev/null || echo /usr/bin/apt-get)"
APT_BIN="$(which apt       2>/dev/null || echo /usr/bin/apt)"
TEE_BIN="$(which tee        2>/dev/null || echo /usr/bin/tee)"
CAT_BIN="$(which cat        2>/dev/null || echo /bin/cat)"
CHMOD_BIN="$(which chmod    2>/dev/null || echo /bin/chmod)"
MKDIR_BIN="$(which mkdir    2>/dev/null || echo /bin/mkdir)"
RM_BIN="$(which rm         2>/dev/null || echo /bin/rm)"

# --- Root-owned copies --------------------------------------------------------
# Built beside the live directory and swapped in, so an interrupted run leaves
# either the old set or the new one.
SOURCE_DIR="$(dirname "${SCRIPT_DIR}")"
rm -rf "${ROOT_LIB}.new"
install -d -m 755 -o root -g root "${ROOT_LIB}.new"
while IFS= read -r _path || [ -n "${_path}" ]; do
    _path="${_path%$'\r'}"
    case "${_path}" in ''|'#'*) continue ;; esac
    case "${_path}" in *.sh) _mode=755 ;; *) _mode=644 ;; esac
    install -D -m "${_mode}" -o root -g root "${SOURCE_DIR}/${_path}" "${ROOT_LIB}.new/${_path}"
done < "${SCRIPT_DIR}/root_files.txt"
# The release these came from. verify_release.py refuses anything older, since
# an old release is validly signed too and may have a hole that is now closed.
RELEASE="${MEMPAPER_RELEASE:-$(sudo -u "${SERVICE_USER}" git -C "${PROJECT_DIR}" \
    describe --tags --abbrev=0 2>/dev/null || true)}"
printf '%s\n' "${RELEASE}" > "${ROOT_LIB}.new/release"
chmod 644 "${ROOT_LIB}.new/release"
find "${ROOT_LIB}.new" -type d -exec chmod 755 {} +
rm -rf "${ROOT_LIB}.old"
[ ! -d "${ROOT_LIB}" ] || mv "${ROOT_LIB}" "${ROOT_LIB}.old"
mv "${ROOT_LIB}.new" "${ROOT_LIB}"
rm -rf "${ROOT_LIB}.old"
detail "✅ Helper files written: ${ROOT_LIB}"

# verify_release.py checks signatures with gpgv.
if ! command -v gpgv >/dev/null 2>&1; then
    echo "📦 Installing gpgv to check release signatures..."
    apt-get install -y gpgv >/dev/null 2>&1 \
        || echo "⚠️  Could not install gpgv. Without it, updates cannot renew the helper scripts"
fi

# The login banner runs in every admin's shell, so it must not be a file the
# service user can edit. Only links that exist are moved: the banner is optional.
for _link in /etc/profile.d/mempaper-motd.sh /usr/local/bin/mempaper; do
    [ ! -L "${_link}" ] || ln -sfn "${ROOT_LIB}/tools/mempaper-motd.sh" "${_link}"
done

# Install apt wrapper script — installs only packages from apt-requirements.txt,
# accepts no arguments so the sudoers rule cannot be exploited to install arbitrary packages.
#
# Reads the root-owned copy: apt-get also accepts a path to a .deb, so a list the
# service user could edit would let it install its own package as root.
#
# Only the APT_REQ path is interpolated from here; the body goes through a quoted
# heredoc so its own $variables survive into the generated script unescaped.
{
    echo '#!/bin/bash'
    echo "APT_REQ=\"${ROOT_LIB}/apt-requirements.txt\""
    cat <<'WRAPPER'
# No terminal here whether this was reached from the web updater or from cron,
# and debconf announces all three frontends it cannot use before giving up on
# its own. Set explicitly so it does not have to: sudo passes the variable in
# via env_keep when the caller sets it, but this wrapper is also run directly as
# root, and a device whose sudoers predates that grant would otherwise still get
# the cascade.
export DEBIAN_FRONTEND=noninteractive

if [ ! -f "$APT_REQ" ]; then
    echo "❌ apt-requirements.txt not found: $APT_REQ" >&2
    exit 1
fi

# Pins are scoped to the suite they were resolved against, named by a
# '# pins-for: <codename>' line in the file. A version from one suite's archive
# does not exist in another's, and apt matches a pinned version exactly, so on a
# different release every pin fails to install - and _apply_holds below would
# then hold each package at whatever it already had, freezing it off Debian's
# security updates while reporting the pins applied. Drop the versions instead:
# same packages, floating and unheld.
#
# The pins stand when the file names no suite (it predates this, or its author
# wants them unconditional) or when the codename cannot be read - releasing every
# hold on a healthy device over an unreadable /etc/os-release would be worse than
# doing nothing. Sourced in a subshell so os-release cannot clobber anything here.
PINS_TARGET="$(sed -n 's/^[[:space:]]*#[[:space:]]*[Pp]ins-for:[[:space:]]*\([A-Za-z0-9_.-][A-Za-z0-9_.-]*\).*/\1/p' \
    "$APT_REQ" | head -n1 | tr '[:upper:]' '[:lower:]')"
OS_CODENAME="$( . /etc/os-release 2>/dev/null && printf '%s' "${VERSION_CODENAME:-}" | tr '[:upper:]' '[:lower:]' )"
APPLY_PINS=1
if [ -n "$PINS_TARGET" ] && [ -n "$OS_CODENAME" ] && [ "$PINS_TARGET" != "$OS_CODENAME" ]; then
    APPLY_PINS=0
fi

# A declaration is 'name' or 'name=version'. The name is what dpkg-query and
# apt-mark take; the full spec is what apt-get install takes. Keeping the two
# apart is the whole reason this parsing is no longer one grep: handing
# 'tor=0.4.8.12-1' to dpkg-query reports an unknown package, so a pinned
# package would read as permanently missing.
declare -a PKGS=()          # names, declaration order
declare -A WANT_VERSION=()  # name -> pinned version, only for pinned entries
# '|| [ -n "$line" ]' is what makes the last line count. `read` returns non-zero
# when it reaches EOF without finding a delimiter, so a file whose final line
# carries no trailing newline had that line read into $line and then thrown away
# by the loop condition - the last package in apt-requirements.txt was silently
# invisible to this wrapper. It was never installed and never held, while every
# Python reader of the same file saw it and reported it missing. Editors that
# strip the final newline are common enough that guarding the read is the fix;
# depending on the file to always end in one is not.
while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    line="${line%%#*}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [ -z "$line" ] && continue
    name="${line%%=*}"
    if [ "$name" != "$line" ] && [ "$APPLY_PINS" -eq 1 ]; then
        WANT_VERSION["$name"]="${line#*=}"
    fi
    PKGS+=("$name")
done < "$APT_REQ"

if [ ${#PKGS[@]} -eq 0 ]; then
    echo "apt-requirements.txt lists no packages, nothing to install."
    exit 0
fi

if [ "$APPLY_PINS" -eq 0 ]; then
    echo "ℹ️  The fixed package versions are for Debian ${PINS_TARGET}. This device runs ${OS_CODENAME}, so the versions it offers are used"
fi

# '${Status}' is "want error state". Only the state says whether the files are
# on disk; matching the whole of 'install ok installed' also keyed on the want
# flag, which 'apt-mark hold' sets to 'hold' - so every held package read as
# missing and was then reported as blocked below. Match the state alone.
_missing() {
    local p
    for p in "$@"; do
        dpkg-query -W -f='${Status}' "$p" 2>/dev/null \
            | grep -q ' ok installed$' || echo "$p"
    done
}

_installed_version() {
    dpkg-query -W -f='${Version}' "$1" 2>/dev/null || true
}

# The spec apt-get install should receive for a package: pinned entries carry
# their version so apt puts that exact one on, everything else stays bare and
# floats to whatever the archive offers.
_spec() {
    if [ -n "${WANT_VERSION[$1]+x}" ]; then
        echo "$1=${WANT_VERSION[$1]}"
    else
        echo "$1"
    fi
}

# Packages whose hold belongs to tools/upgrade_python.sh rather than to this
# file. python3-dev is declared in apt-requirements.txt *and* held there to pin
# the Python minor version, so the release sweep below has to step around it:
# unholding it would let the next apt upgrade move the interpreter the venv is
# built against, which is exactly the failure the hold exists to prevent.
PYTHON_HOLDS=(python3 python3-dev python3-venv)

# ── Holds, reconciled against the declarations ───────────────────────────────
# A pin is only a pin if apt is told about it. Installing the right version is
# half the job; without a hold the next `apt upgrade` moves it again and the
# declaration silently stops meaning anything. The reverse matters just as much:
# dropping the '=version' from a line has to release the hold, or the package
# stays frozen forever at a version nothing declares any more.
_apply_holds() {
    local p want held to_hold=() to_release=() unsatisfied=()
    local -A have=()
    held="$(apt-mark showhold 2>/dev/null || true)"
    for p in "${PKGS[@]}"; do
        if [ -n "${WANT_VERSION[$p]+x}" ]; then
            want="${WANT_VERSION[$p]}"
            have["$p"]="$(_installed_version "$p")"
            # Only hold what is actually on the device. apt-mark hold on an
            # uninstalled package pins it as "never install" - silently, with no
            # error - which is how a declared package becomes permanently
            # uninstallable. The block at the top of this script exists because
            # that has happened.
            [ -z "${have[$p]}" ] && continue
            if [ "${have[$p]}" = "$want" ]; then
                printf '%s\n' "$held" | grep -qxF "$p" || to_hold+=("$p")
            else
                # The pin was asked for and did not take - the version is not in
                # the archive, or the install failed. Holding here would freeze
                # the package at a version *nothing declares*, silently cutting
                # it off from Debian's security updates. Leave it floating and
                # say so instead: an unreachable pin is a declaration to fix,
                # not a state to freeze. Release a hold left behind by an earlier run for the
                # same reason - that hold is the frozen state, and this is the
                # only place that can undo it.
                unsatisfied+=("$p")
                printf '%s\n' "${PYTHON_HOLDS[@]}" | grep -qxF "$p" && continue
                printf '%s\n' "$held" | grep -qxF "$p" && to_release+=("$p")
            fi
        else
            printf '%s\n' "${PYTHON_HOLDS[@]}" | grep -qxF "$p" && continue
            printf '%s\n' "$held" | grep -qxF "$p" && to_release+=("$p")
        fi
    done
    if [ ${#to_hold[@]} -gt 0 ]; then
        apt-mark hold "${to_hold[@]}" >/dev/null 2>&1 \
            && echo "📌 Kept at the required version: ${to_hold[*]}" \
            || echo "⚠️  Could not keep at the required version: ${to_hold[*]}" >&2
    fi
    if [ ${#to_release[@]} -gt 0 ]; then
        apt-mark unhold "${to_release[@]}" >/dev/null 2>&1 \
            && echo "🔓 No longer kept at a fixed version: ${to_release[*]}" \
            || echo "⚠️  Could not release from a fixed version: ${to_release[*]}" >&2
    fi
    if [ ${#unsatisfied[@]} -gt 0 ]; then
        for p in "${unsatisfied[@]}"; do
            echo "⚠️  $p should be at version ${WANT_VERSION[$p]}, but ${have[$p]} is installed. It can change with upgrades" >&2
        done
        echo "ℹ️  Available versions: apt-cache madison <package>" >&2
    fi
    return 0
}

# ── Pins the archive no longer offers ────────────────────────────────────────
# The archives keep only the current version of a package, so a pin stops
# existing the day a security or point release replaces it. Kept, it fails the
# same install on every run - and the app's startup check calls this wrapper on
# every boot while a pin is unsatisfied, so that is an index refresh and a
# failed install per boot, forever. A pin the archive cannot satisfy is treated
# as unpinned: the package floats and is not held, which _apply_holds below
# reports, so the stale line in apt-requirements.txt is visible to fix.
#
# Only checked when some pin is unsatisfied, and only after refreshing the
# index: a version a release has just pinned is often newer than an index that
# predates it, and judging it against that index would drop a good pin.
INDEX_FRESH=0
NEED_PIN_CHECK=0
for p in "${!WANT_VERSION[@]}"; do
    [ "$(_installed_version "$p")" = "${WANT_VERSION[$p]}" ] || { NEED_PIN_CHECK=1; break; }
done
if [ "$NEED_PIN_CHECK" -eq 1 ]; then
    apt-get update || echo "⚠️  Could not refresh the package list, continuing with the last one" >&2
    INDEX_FRESH=1
    for p in "${!WANT_VERSION[@]}"; do
        if ! apt-cache madison "$p" 2>/dev/null \
                | awk -F'|' '{gsub(/ /, "", $2); print $2}' | grep -qxF "${WANT_VERSION[$p]}"; then
            echo "⚠️  $p=${WANT_VERSION[$p]} is no longer available, so no fixed version is used" >&2
            echo "ℹ️  Available versions: apt-cache madison $p" >&2
            unset 'WANT_VERSION[$p]'
        fi
    done
fi

# ── Pins that have drifted ───────────────────────────────────────────────────
# A pinned package that is installed at the wrong version is not "missing", so
# the presence check below would leave it alone forever. It gets there by an
# ordinary route: the pin was added or changed in a release, and the device
# already had some other version on it. Reconcile these first, before the
# missing-package pass, so a single run converges the device either way.
DRIFTED=()
for p in "${PKGS[@]}"; do
    [ -n "${WANT_VERSION[$p]+x}" ] || continue
    have="$(_installed_version "$p")"
    [ -z "$have" ] && continue                       # not installed - the missing pass owns it
    [ "$have" = "${WANT_VERSION[$p]}" ] && continue  # already exactly right
    DRIFTED+=("$p")
done

if [ ${#DRIFTED[@]} -gt 0 ]; then
    echo "ℹ️  Not at the required version: ${DRIFTED[*]}"
    # Unhold first: a held package cannot be changed at all, and these are
    # precisely the packages this script holds itself on the way out.
    apt-mark unhold "${DRIFTED[@]}" >/dev/null 2>&1 || true
    if [ "$INDEX_FRESH" -eq 0 ]; then
        apt-get update || echo "⚠️  Could not refresh the package list, continuing with the last one" >&2
        INDEX_FRESH=1
    fi
    for p in "${DRIFTED[@]}"; do
        # --allow-downgrades because a pin may point backwards: that is the
        # entire purpose of pinning a version that a later upgrade moved past.
        apt-get install -y --allow-downgrades "$(_spec "$p")" \
            || echo "❌ Could not install $p in version ${WANT_VERSION[$p]}" >&2
    done
fi

mapfile -t MISSING < <(_missing "${PKGS[@]}")
if [ ${#MISSING[@]} -eq 0 ]; then
    if [ ${#DRIFTED[@]} -eq 0 ]; then
        echo "✅ All ${#PKGS[@]} system packages mempaper needs are already installed"
    fi
    _apply_holds
    exit $?
fi
echo "ℹ️  Not installed yet: ${MISSING[*]}"

# A package on hold cannot be installed. apt-mark hold pins a package in its
# current state, and when that state is "not installed" apt refuses to change it
# - silently, reporting 0 newly installed with no error at all.
# tools/upgrade_python.sh holds python3/python3-dev/python3-venv to pin the
# Python minor version, so this is reachable in normal operation. Separate those
# out rather than attempting them: the attempt cannot succeed, and retrying it
# on every startup costs a package-index refresh on a Pi Zero for nothing.
HELD=$(apt-mark showhold 2>/dev/null || true)
BLOCKED=()
INSTALLABLE=()
for p in "${MISSING[@]}"; do
    if printf '%s\n' "$HELD" | grep -qxF "$p"; then
        BLOCKED+=("$p")
    else
        INSTALLABLE+=("$p")
    fi
done

if [ ${#BLOCKED[@]} -gt 0 ]; then
    echo "⚠️  Blocked by an apt hold, so they cannot be installed: ${BLOCKED[*]}" >&2
    echo "    To install them, run over SSH:" >&2
    echo "      sudo apt-mark unhold ${BLOCKED[*]}" >&2
    echo "      sudo apt-get install -y ${BLOCKED[*]}" >&2
fi

if [ ${#INSTALLABLE[@]} -eq 0 ]; then
    echo "❌ Nothing installed, because every missing package is blocked by an apt hold" >&2
    exit 1
fi
MISSING=("${INSTALLABLE[@]}")

# Refresh the index before installing. A package that is new in this release does
# not exist in an index that predates it, and 'Unable to locate package' would
# otherwise abort the entire batch below - which is exactly how a device ends up
# running a release whose declared dependencies were never installed.
if [ "$INDEX_FRESH" -eq 0 ]; then
    apt-get update || echo "⚠️  Could not refresh the package list, continuing with the last one" >&2
fi

# Batch first: it resolves shared dependencies in one pass and is far faster on a
# Pi Zero. But apt-get install is all-or-nothing, so a single unavailable package
# silently takes every other package down with it. On failure, retry one at a time
# so the damage is limited to the package that actually cannot be installed.
#
# --no-upgrade keeps an already-installed package where it is; it is harmless
# alongside a version spec, which names the target explicitly rather than asking
# for "newer".
SPECS=()
for p in "${MISSING[@]}"; do SPECS+=("$(_spec "$p")"); done
if ! apt-get install -y --no-upgrade "${SPECS[@]}"; then
    echo "⚠️  Installing them together failed, trying one at a time" >&2
    for p in "${MISSING[@]}"; do
        apt-get install -y --no-upgrade "$(_spec "$p")" || echo "❌ Could not install $p" >&2
    done
fi

# Exit on what is actually on the device now, not on what apt-get returned. The
# app and the web updater use this status to decide whether to warn the user, so
# it must not report success for a package that is still missing.
mapfile -t STILL_MISSING < <(_missing "${MISSING[@]}")
# Holds are applied either way: a package that installed correctly should be
# pinned now, and a partial failure must not leave the packages that did land
# unpinned until the next run.
_apply_holds
if [ ${#STILL_MISSING[@]} -gt 0 ] || [ ${#BLOCKED[@]} -gt 0 ]; then
    [ ${#STILL_MISSING[@]} -gt 0 ] \
        && echo "❌ Still not installed: ${STILL_MISSING[*]}" >&2
    [ ${#BLOCKED[@]} -gt 0 ] \
        && echo "❌ Blocked by an apt hold: ${BLOCKED[*]}" >&2
    exit 1
fi
echo "✅ Installed: ${MISSING[*]}"
WRAPPER
} > "${APT_INSTALL_WRAPPER}"
chown root:root "${APT_INSTALL_WRAPPER}"
chmod 755 "${APT_INSTALL_WRAPPER}"
detail "✅ apt install wrapper written: ${APT_INSTALL_WRAPPER}"

# Install the apt step runner - what mempaper-apt@<step>.service executes. It
# takes one argument, and only a fixed step name is accepted, each mapped to a
# fixed command here. The instance name is the only thing a caller controls, and
# the sudoers grants below name each instance exactly.
#
# Everything it writes goes to /run/mempaper-apt, which it creates root-owned:
# the service user can read the log and status there, and cannot plant anything.
APT_RUNNER="/usr/local/bin/mempaper-apt-run"
cat > "${APT_RUNNER}" <<'RUNNER'
#!/bin/bash
# mempaper-apt-run <step> - one apt step, run by mempaper-apt@<step>.service.
set -u

# Wait for a lock held by apt-daily or an SSH session instead of failing on it.
APT_GET=(apt-get -o DPkg::Lock::Timeout=600)
STEP="${1:-}"
case "$STEP" in
    update)       CMD=("${APT_GET[@]}" update) ;;
    upgrade)      CMD=("${APT_GET[@]}" upgrade -y) ;;
    full-upgrade) CMD=("${APT_GET[@]}" dist-upgrade -y) ;;
    autoremove)   CMD=("${APT_GET[@]}" autoremove -y) ;;
    reconcile)    CMD=(/usr/local/bin/mempaper-apt-install) ;;
    *) echo "unknown step: ${STEP}" >&2; exit 2 ;;
esac

export DEBIAN_FRONTEND=noninteractive
STATE=/run/mempaper-apt
LOG="${STATE}/${STEP}.log"
STATUS="${STATE}/${STEP}.status"
install -d -m 755 -o root -g root "$STATE"

# mempaper follows these two files. The status goes from 'waiting' to 'running'
# to 'exit=N', and the log is emptied first so a caller never replays the
# output of an earlier run of the same step.
: > "$LOG"
echo waiting > "$STATUS"
chmod 644 "$LOG" "$STATUS"

# One step at a time across all instances: two dpkg runs would only fight over
# its lock, and two runners remounting and restoring the same filesystems would
# undo each other.
exec 9> "${STATE}/lock"
flock 9
# The runner's PID, for mempaper to check it is still alive. systemctl cannot
# answer that reliably mid-upgrade: a package trigger that reloads or re-executes
# systemd makes 'systemctl is-active' fail for a moment while the step runs on.
echo $$ > "${STATE}/${STEP}.pid"
chmod 644 "${STATE}/${STEP}.pid"
echo running > "$STATUS"

REMOUNTED=()
RC=1
finish() {
    local i
    # Before the mounts: unpacking is done by now, so the pages can go back.
    /usr/local/bin/mempaper-swap release apt >> "$LOG" 2>&1 || true
    for (( i=${#REMOUNTED[@]}-1; i>=0; i-- )); do
        mount -o remount,ro "${REMOUNTED[$i]}" 2>/dev/null \
            || echo "could not restore ${REMOUNTED[$i]} read-only" >> "$LOG"
    done
    echo "exit=${RC}" > "$STATUS"
}
trap finish EXIT

# dpkg unpacking several hundred MB is the other job that can exhaust a
# 512 MB device, so the step holds swap for its duration. Harmless where there
# is no swap file: the helper says so and carries on.
/usr/local/bin/mempaper-swap acquire apt >> "$LOG" 2>&1 || true

# Outside mempaper.service the filesystems are as the host has them. On a
# read-only root they still have to be opened for the length of the step.
for target in / /boot/firmware /run; do
    opts="$(findmnt -n -o OPTIONS --mountpoint "$target" 2>/dev/null)"
    case ",${opts}," in
        *,ro,*)
            if mount -o remount,rw "$target" >> "$LOG" 2>&1; then
                REMOUNTED+=("$target")
            fi ;;
    esac
done

# Self-repair. dpkg that was interrupted - killed, or the power cut - leaves
# journal files in updates/ or packages half-way through, and refuses every
# later apt run until 'dpkg --configure -a' finishes the job. Done here so no
# device ever needs SSH for it again.
if [ -n "$(ls -A /var/lib/dpkg/updates 2>/dev/null)" ] || [ -n "$(dpkg --audit 2>/dev/null)" ]; then
    echo "Repairing an interrupted package installation (dpkg --configure -a)..." >> "$LOG"
    dpkg --configure -a < /dev/null >> "$LOG" 2>&1 \
        || echo "dpkg --configure -a did not complete; continuing with ${STEP}" >> "$LOG"
fi

# The step's output goes to the log file only, never through a pipe: a pipe
# whose reader goes away is what used to kill dpkg. Run in the background so a
# SIGTERM at shutdown reaches only this script, which keeps waiting - with
# KillMode=mixed systemd signals the main process alone, and dpkg is left to
# finish within TimeoutStopSec.
trap 'echo "stop requested; waiting for ${STEP} to finish" >> "$LOG"' TERM INT
"${CMD[@]}" < /dev/null >> "$LOG" 2>&1 &
CHILD=$!
while kill -0 "$CHILD" 2>/dev/null; do
    wait "$CHILD"
done
wait "$CHILD"
RC=$?
exit "$RC"
RUNNER
chown root:root "${APT_RUNNER}"
chmod 755 "${APT_RUNNER}"
detail "✅ apt step runner written: ${APT_RUNNER}"

# Install the swap switch. The disk-backed swap file is registered noauto (see
# tools/setup_swap.sh), so nothing mounts it at boot: a dashboard that is only
# serving pages should not be writing anonymous pages to an SD card, and at
# 512 MB it slowly does. The work that genuinely needs the capacity - a source
# build, a long apt run - switches it on for its own duration through this.
#
# Holders are counted, because a build and an apt step can overlap and the one
# that finishes first must not pull the file out from under the other.
SWAP_HELPER="/usr/local/bin/mempaper-swap"
cat > "${SWAP_HELPER}" <<'SWAPPER'
#!/bin/bash
# mempaper-swap acquire|release <holder> | settle | status
set -u

SWAPFILE="${SWAPFILE:-/swapfile}"
STATE=/run/mempaper-swap

ACTION="${1:-}"
TAG="${2:-}"
case "$ACTION" in
    acquire|release|settle|status) ;;
    *) echo "usage: mempaper-swap acquire|release <holder> | settle | status" >&2
       exit 2 ;;
esac
# A fixed set, so the sudoers grants below can name each call exactly and a
# stray argument cannot litter the state directory.
if [ "$ACTION" = "acquire" ] || [ "$ACTION" = "release" ]; then
    case "$TAG" in
        build|apt|pip|install) ;;
        *) echo "unknown holder: ${TAG:-<none>}" >&2; exit 2 ;;
    esac
fi

install -d -m 755 -o root -g root "$STATE"
# One at a time: two holders arriving together must not both decide the file is
# off, and a release must not race the acquire that follows it.
exec 9> "${STATE}/.lock"
flock 9

_swap_is_on() {
    swapon --show=NAME --noheadings 2>/dev/null | grep -qx "$SWAPFILE"
}

_holders() {
    find "$STATE" -maxdepth 1 -type f ! -name '.lock' -printf '%f ' 2>/dev/null
}

_swap_off() {
    # Everything currently in swap has to fit back into RAM. Refusing here
    # costs a little card wear until the next release; getting it wrong costs
    # the OOM killer, on a device whose whole job is to stay up.
    local used avail
    used=$(awk '/^SwapTotal:/ {t=$2} /^SwapFree:/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo)
    avail=$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
    if [ "${used:-0}" -gt $(( ${avail:-0} - 64 )) ]; then
        echo "swap left on: ${used} MB in use, only ${avail} MB free to take it back"
        return 0
    fi
    if swapoff "$SWAPFILE" 2>/dev/null; then
        echo "swap off"
    else
        echo "could not switch swap off - leaving it on" >&2
    fi
}

case "$ACTION" in
    acquire)
        : > "${STATE}/${TAG}"
        if [ ! -f "$SWAPFILE" ]; then
            echo "no swap file at ${SWAPFILE} - nothing to switch on"
            exit 0
        fi
        if _swap_is_on; then
            echo "swap already on (holders: $(_holders))"
            exit 0
        fi
        if swapon --priority 10 "$SWAPFILE" 2>/dev/null; then
            echo "swap on for ${TAG}"
        else
            # Not fatal: the work is better attempted without swap than not at
            # all, and that is exactly how a device with no swap file runs.
            echo "could not switch swap on - continuing without it" >&2
        fi
        ;;
    release|settle)
        [ "$ACTION" = "release" ] && rm -f "${STATE}/${TAG}"
        remaining="$(_holders)"
        if [ -n "$remaining" ]; then
            echo "swap still held by: ${remaining}"
            exit 0
        fi
        _swap_is_on || exit 0
        _swap_off
        ;;
    status)
        if _swap_is_on; then
            echo "on (holders: $(_holders))"
        else
            echo "off"
        fi
        ;;
esac
SWAPPER
chown root:root "${SWAP_HELPER}"
chmod 755 "${SWAP_HELPER}"
detail "✅ swap switch written: ${SWAP_HELPER}"

# Install Python upgrade wrapper — runs tools/upgrade_python.sh --force --no-restart
# Scoped: no arguments, executes a single known script path, cannot be used arbitrarily.
UPGRADE_PYTHON_WRAPPER="/usr/local/bin/mempaper-upgrade-python"
cat > "${UPGRADE_PYTHON_WRAPPER}" <<WRAPPER
#!/bin/bash
export MEMPAPER_PROJECT_DIR="${PROJECT_DIR}" MEMPAPER_SERVICE_USER="${SERVICE_USER}"
exec bash "${ROOT_LIB}/tools/upgrade_python.sh" --force --no-restart
WRAPPER
chown root:root "${UPGRADE_PYTHON_WRAPPER}"
chmod 755 "${UPGRADE_PYTHON_WRAPPER}"
detail "✅ Python upgrade wrapper written: ${UPGRADE_PYTHON_WRAPPER}"

# Install post-install wrapper — applies system configuration (periodic TRIM and
# anything else added later) that the web updater cannot apply on its own.
# Scoped the same way: no arguments, one fixed root-owned script.
POSTINSTALL_WRAPPER="/usr/local/bin/mempaper-postinstall"
cat > "${POSTINSTALL_WRAPPER}" <<WRAPPER
#!/bin/bash
exec bash "${ROOT_LIB}/tools/postinstall.sh"
WRAPPER
chown root:root "${POSTINSTALL_WRAPPER}"
chmod 755 "${POSTINSTALL_WRAPPER}"
detail "✅ Post-install wrapper written: ${POSTINSTALL_WRAPPER}"

# Install permissions-refresh wrapper — brings the root-owned files, these
# wrappers and the sudoers set up to the checked-out release.
#
# The web updater runs as the service user and calls this after a checkout, so a
# release can ship a new wrapper or grant without an SSH session. It takes no
# arguments, and the checkout only supplies data: verify_release.py installs a
# release's files if the key in the root-owned pubkey.asc signed its tag, and
# then runs that release's copy of this script.
REFRESH_PERMS_WRAPPER="/usr/local/bin/mempaper-refresh-permissions"
cat > "${REFRESH_PERMS_WRAPPER}" <<WRAPPER
#!/bin/bash
exec /usr/bin/python3 -I "${ROOT_LIB}/tools/verify_release.py" "${PROJECT_DIR}" "${SERVICE_USER}"
WRAPPER
chown root:root "${REFRESH_PERMS_WRAPPER}"
chmod 755 "${REFRESH_PERMS_WRAPPER}"
detail "✅ Permissions refresh wrapper written: ${REFRESH_PERMS_WRAPPER}"

# --- Tor recovery ladder: the rungs that need configuring ---------------------
# utils/tor_recovery escalates when nothing has reached the mempool host for a
# while. Rung 1, rotating the SOCKS identity, needs nothing. Rungs 2 and 3 are
# inert until configured, and a device only discovers that mid-outage - an
# unavailable rung is recorded for the life of the process, so one that first
# needed it while unconfigured stays a single rung deep until mempaper restarts.
#
# Rung 2 is the one that earns its place. SIGNAL NEWNYM drops tor's cached
# hidden-service descriptors, and a dead descriptor is what strands a device
# whose neighbours on the same network still reach the same onion: rotating the
# circuit cannot help, because every new circuit is built to the introduction
# points that already stopped answering.
if command -v tor >/dev/null 2>&1 && [ -f /etc/tor/torrc ]; then
    TOR_RECONFIGURED=0
    TOR_READY=1

    if grep -qE '^[[:space:]]*(ControlSocket|ControlPort)[[:space:]]' /etc/tor/torrc; then
        detail "✅ Tor already offers a control connection, /etc/tor/torrc not changed"
    else
        # A unix socket rather than the TCP port: guarded by file permissions
        # rather than merely by being on loopback, where any local account
        # could reach it. Cookie auth on top, group-readable for the service.
        cat >> /etc/tor/torrc << 'TORRC'

# Written by mempaper install_permissions.sh. Lets mempaper ask tor for a new
# identity when the mempool host stops answering, which also clears cached
# hidden-service descriptors. See utils/tor_recovery.py.
ControlSocket /run/tor/control
ControlSocketsGroupWritable 1
CookieAuthentication 1
CookieAuthFileGroupReadable 1
TORRC
        TOR_RECONFIGURED=1
        detail "✅ Tor control connection added to /etc/tor/torrc"
    fi

    # Reading the control cookie is what the group membership is for. usermod
    # rather than adduser, to match how netdev is handled further down: adduser
    # is a wrapper whose behaviour has shifted between Debian releases, while
    # usermod is the tool already proven to work on this device.
    if ! getent group debian-tor >/dev/null 2>&1; then
        TOR_READY=0
        echo "⚠️  No debian-tor group on this device, so mempaper cannot ask Tor for a new connection"
    elif id -nG "${SERVICE_USER}" 2>/dev/null | grep -qw debian-tor; then
        detail "✅ ${SERVICE_USER} is in the debian-tor group"
    else
        # Reported with whatever the tool said. Swallowing it leaves an operator
        # with a rung that is off and nothing to explain why.
        if TOR_GROUP_ERR="$(usermod -aG debian-tor "${SERVICE_USER}" 2>&1)"; then
            detail "✅ ${SERVICE_USER} added to the debian-tor group"
            TOR_RECONFIGURED=1
        else
            TOR_READY=0
            echo "⚠️  Could not add ${SERVICE_USER} to the debian-tor group, so mempaper cannot ask Tor for a new connection"
            [ -z "${TOR_GROUP_ERR}" ] || echo "    ${TOR_GROUP_ERR}"
        fi
    fi

    # Rung 3, restarting tor. Both unit names, because restart_tor() tries
    # tor@default.service and falls back to tor.service - a rule naming only the
    # first leaves the fallback denied on a device packaged the other way.
    SYSTEMCTL_BIN="$(command -v systemctl || echo /usr/bin/systemctl)"
    TOR_SUDOERS_TMP="$(mktemp)"
    cat > "${TOR_SUDOERS_TMP}" << SUDOERS
# Written by mempaper install_permissions.sh. See utils/tor_recovery.py.
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} restart tor@default.service, ${SYSTEMCTL_BIN} restart tor.service
SUDOERS
    # Validated before installing: a malformed file in sudoers.d breaks sudo for
    # every account on the device, including the one that would repair it.
    if visudo -c -f "${TOR_SUDOERS_TMP}" >/dev/null 2>&1; then
        install -m 0440 -o root -g root "${TOR_SUDOERS_TMP}" /etc/sudoers.d/mempaper-tor
        detail "✅ sudo rule for restarting Tor written: /etc/sudoers.d/mempaper-tor"
    else
        TOR_READY=0
        echo "⚠️  The sudo rule for restarting Tor is not valid and was not installed"
    fi
    rm -f "${TOR_SUDOERS_TMP}"

    if [ "${TOR_RECONFIGURED}" = "1" ]; then
        if systemctl restart tor@default.service >/dev/null 2>&1 \
            || systemctl restart tor.service >/dev/null 2>&1; then
            detail "✅ Tor restarted"
        else
            TOR_READY=0
            echo "⚠️  Could not restart Tor. Its new settings apply after its next restart"
        fi
        # Deliberately no mempaper restart here. This script runs *inside* an
        # update, invoked by the very process it would kill; the updater
        # restarts the service itself once it is finished, and install.sh
        # starts it fresh. An unavailable rung is remembered for the life of
        # the process, so that restart is what makes the new rungs visible.
    fi
    [ "${TOR_READY}" = "0" ] || echo "✅ Tor control available"
fi

# The updater compares the files in ROOT_LIB directly, so no stamp is needed.
rm -f /usr/local/bin/.mempaper-permissions-stamp

# Install WiFi clear wrapper — removes ALL saved client WiFi profiles including
# netplan-managed ones (Pi Imager creates these as netplan-wlan0-SSID).
# nmcli connection delete refuses to remove netplan-managed connections because
# NM marks them as externally managed; direct file deletion + reload is required.
# Accepts optional --no-reload flag: deletes files and strips netplan YAML but
# skips daemon reload and netplan apply so SSH stays connected; changes take
# effect on next reboot. Useful when running over a WiFi SSH session.
CLEAR_WIFI_WRAPPER="/usr/local/bin/mempaper-clear-wifi"
cat > "${CLEAR_WIFI_WRAPPER}" <<'WRAPPER'
#!/bin/bash
# Remove all saved client WiFi profiles, including netplan-managed ones.
# Usage: mempaper-clear-wifi [--no-reload]
#   --no-reload  Delete files and strip netplan YAML but skip daemon reload
#                and netplan apply. SSH stays connected; takes effect on reboot.

NO_RELOAD=0
for arg in "$@"; do
    [ "$arg" = "--no-reload" ] && NO_RELOAD=1
done

DELETED=0

# Step 1: Delete NM connection files directly for wifi-type connections.
# Handles Pi Imager netplan-wlan0-* profiles that nmcli refuses to delete.
for DIR in /etc/NetworkManager/system-connections /run/NetworkManager/system-connections; do
    [ -d "$DIR" ] || continue
    for F in "$DIR"/*.nmconnection; do
        [ -f "$F" ] || continue
        TYPE=$(awk -F= '/^type[[:space:]]*=/{gsub(/[[:space:]]/,"",$2); print $2; exit}' "$F")
        NAME=$(awk -F= '/^id[[:space:]]*=/{sub(/^[[:space:]]*/,"",$2); print $2; exit}' "$F")
        [ "$TYPE" = "wifi" ] || continue
        case "$NAME" in mempaper-setup*) continue ;; esac
        echo "Removing NM connection file: $F ($NAME)"
        rm -f "$F" && DELETED=$((DELETED+1))
    done
done

# Step 2: Reload NM so removed files take effect immediately (skipped with --no-reload).
# Omitting this keeps the active WiFi connection alive so an SSH session survives;
# NM will start clean from disk on next reboot.
if [ "$NO_RELOAD" = "0" ]; then
    nmcli connection reload 2>/dev/null || true
fi

# Step 3: Remove wifis section from netplan configs so they are not recreated at boot.
# This is a plain file edit — no daemon interaction, safe with --no-reload.
for YAML in /etc/netplan/*.yaml; do
    [ -f "$YAML" ] || continue
    grep -q 'wifis:' "$YAML" 2>/dev/null || continue
    python3 - "$YAML" <<'PYEOF'
import sys, yaml
path = sys.argv[1]
with open(path) as f:
    data = yaml.safe_load(f) or {}
net = data.get('network', {})
if 'wifis' not in net:
    sys.exit(0)
del net['wifis']
with open(path, 'w') as f:
    yaml.dump(data, f, default_flow_style=False, allow_unicode=True)
print('Removed wifis section from ' + path)
PYEOF
done

# Step 4: Apply netplan changes if netplan is present (skipped with --no-reload).
if [ "$NO_RELOAD" = "0" ]; then
    command -v netplan >/dev/null 2>&1 && netplan apply 2>/dev/null || true
fi

if [ "$NO_RELOAD" = "1" ]; then
    echo "WiFi config cleared (deferred) — $DELETED file(s) removed, takes effect after reboot"
else
    echo "WiFi clear complete — removed $DELETED connection file(s)"
fi
WRAPPER
chown root:root "${CLEAR_WIFI_WRAPPER}"
chmod 755 "${CLEAR_WIFI_WRAPPER}"
detail "✅ WiFi clear wrapper written: ${CLEAR_WIFI_WRAPPER}"

# Saved-WiFi-check wrapper — root-owned since connection files aren't
# readable by the service user. Exit 0 = a saved network exists, 1 = none.
HAS_SAVED_WIFI_WRAPPER="/usr/local/bin/mempaper-has-saved-wifi"
cat > "${HAS_SAVED_WIFI_WRAPPER}" <<'WRAPPER'
#!/bin/bash
for DIR in /etc/NetworkManager/system-connections /run/NetworkManager/system-connections; do
    [ -d "$DIR" ] || continue
    for F in "$DIR"/*.nmconnection; do
        [ -f "$F" ] || continue
        TYPE=$(awk -F= '/^type[[:space:]]*=/{gsub(/[[:space:]]/,"",$2); print $2; exit}' "$F")
        NAME=$(awk -F= '/^id[[:space:]]*=/{sub(/^[[:space:]]*/,"",$2); print $2; exit}' "$F")
        [ "$TYPE" = "wifi" ] || continue
        case "$NAME" in mempaper-setup*) continue ;; esac
        exit 0
    done
done
exit 1
WRAPPER
chown root:root "${HAS_SAVED_WIFI_WRAPPER}"
chmod 755 "${HAS_SAVED_WIFI_WRAPPER}"
detail "✅ Saved-WiFi-check wrapper written: ${HAS_SAVED_WIFI_WRAPPER}"

# Hotspot config wrapper — run as root by the hostapd and dnsmasq units before
# they start. The app writes both files as the service user, and dnsmasq's
# dhcp-script names a program it runs as root, so the daemons never read those
# files directly: this copies one to a root-only path if every setting in it is
# one the app uses.
HOTSPOT_CONFIG_WRAPPER="/usr/local/bin/mempaper-hotspot-config"
{
    echo '#!/bin/bash'
    echo "CACHE=\"${PROJECT_DIR}/cache\""
    cat <<'WRAPPER'
# Usage: mempaper-hotspot-config hostapd|dnsmasq
set -u
umask 077
case "${1:-}" in
    hostapd) SRC="${CACHE}/mempaper-hostapd.conf" ;;
    dnsmasq) SRC="${CACHE}/mempaper-captive-dns.conf" ;;
    *) echo "usage: $0 hostapd|dnsmasq" >&2; exit 2 ;;
esac
RUN=/run/mempaper-hotspot
install -d -m 700 -o root -g root "$RUN"
TMP="$(mktemp "${RUN}/.$1.XXXXXX")"
trap 'rm -f "$TMP"' EXIT
# The copy is what gets checked, so the source cannot change in between.
cat "$SRC" > "$TMP" || exit 1
n=0
while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    case "$1:${line%%=*}" in
        *:) [ -z "$line" ] && continue ;;
        hostapd:interface|hostapd:driver|hostapd:ssid|hostapd:hw_mode|hostapd:channel|\
        hostapd:country_code|hostapd:ieee80211d|hostapd:ieee80211n|hostapd:wmm_enabled|\
        hostapd:auth_algs|hostapd:wpa|hostapd:wpa_key_mgmt|hostapd:rsn_pairwise|\
        hostapd:wpa_passphrase|hostapd:ignore_broadcast_ssid) continue ;;
        dnsmasq:interface|dnsmasq:bind-dynamic|dnsmasq:address|dnsmasq:no-resolv|\
        dnsmasq:dhcp-range|dnsmasq:dhcp-option) continue ;;
    esac
    # The number only: the line may be from any file the source links to.
    echo "$1 config line ${n}: setting not allowed" >&2
    exit 1
done < "$TMP"
mv "$TMP" "${RUN}/$1.conf"
WRAPPER
} > "${HOTSPOT_CONFIG_WRAPPER}"
chown root:root "${HOTSPOT_CONFIG_WRAPPER}"
chmod 755 "${HOTSPOT_CONFIG_WRAPPER}"
detail "✅ Hotspot config wrapper written: ${HOTSPOT_CONFIG_WRAPPER}"

# Network override wrapper — writes the two small config files a WiFi reset
# needs. Their contents are fixed here: cloud-init runs commands it finds in its
# config at boot, as root, so the service user must not supply the text.
NET_OVERRIDE_WRAPPER="/usr/local/bin/mempaper-net-override"
cat > "${NET_OVERRIDE_WRAPPER}" <<'WRAPPER'
#!/bin/bash
# Usage: mempaper-net-override cloud-init-off|wlan0-unmanaged
set -eu
case "${1:-}" in
    cloud-init-off)
        mkdir -p /etc/cloud/cloud.cfg.d
        echo 'network: {config: disabled}' > /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
        ;;
    wlan0-unmanaged)
        mkdir -p /etc/NetworkManager/conf.d
        printf '[keyfile]\nunmanaged-devices=interface-name:wlan0\n' \
            > /etc/NetworkManager/conf.d/99-mempaper-wlan0-unmanaged.conf
        ;;
    *) echo "usage: $0 cloud-init-off|wlan0-unmanaged" >&2; exit 2 ;;
esac
WRAPPER
chown root:root "${NET_OVERRIDE_WRAPPER}"
chmod 755 "${NET_OVERRIDE_WRAPPER}"
detail "✅ Network override wrapper written: ${NET_OVERRIDE_WRAPPER}"
echo "✅ Helper scripts up to date (${ROOT_LIB})"

cat > "${SUDOERS_NEW}" <<EOF
# mempaper sudoers rules — generated by tools/install_permissions.sh
# Rules are scoped to the exact commands mempaper runs. See docs/SECURITY_GUIDE.md.

# Quieten the journal. mempaper calls sudo on a timer (nmcli polling, rfkill,
# nft checks), and each call otherwise writes three lines to the unit journal:
# sudo's own COMMAND= entry plus a pam_unix session opened/closed pair. That
# buries the application's own output.
#
# !syslog      drops sudo's log entry for this user
# !pam_session skips PAM session setup, which is what emits the pam_unix pair.
#              These are short non-interactive helpers, so there is no session
#              to account for; it also saves a little work per call.
#
# Scoped to ${SERVICE_USER} only — sudo used by anyone else still logs normally,
# so this does not reduce the audit trail for administrators.
Defaults:${SERVICE_USER} !syslog, !pam_session

# Let DEBIAN_FRONTEND through to the apt commands below. There is no terminal
# behind a web request, so debconf tried Dialog, then Readline, then Teletype,
# reporting each failure into the update log before falling back to
# Noninteractive on its own.
#
# env_keep rather than a 'sudo DEBIAN_FRONTEND=noninteractive apt-get ...'
# command line, because every apt grant below is an exact command match: the
# prefixed form is a different command and sudo would refuse it, so the variable
# has to arrive as environment instead. Nothing is granted by this that was not
# already granted — it selects a debconf frontend for commands the service user
# may already run, and cannot name a program or a package.
Defaults:${SERVICE_USER} env_keep += "DEBIAN_FRONTEND"

# The network commands below are matched by regular expression (^...$) rather
# than with '*', which in sudoers also matches spaces and so lets a caller append
# options of its own. iptables has one that runs a program (--modprobe).

# WiFi management via NetworkManager.
# nmcli uses many subcommands so kept broad. NOEXEC because on a terminal it
# pages its output through 'less', which can start a shell.
${SERVICE_USER} ALL=(root) NOPASSWD: NOEXEC: ${NMCLI_BIN}

# Passive WiFi scan during AP mode (read-only — no network changes possible)
${SERVICE_USER} ALL=(root) NOPASSWD: ${IW_BIN} ^dev [a-zA-Z0-9_-]+ scan passive$

# Captive-portal NAT rules: redirect HTTP/HTTPS ports to Flask
${SERVICE_USER} ALL=(root) NOPASSWD: ${IPTABLES_BIN} ^-t nat -[AD] PREROUTING -i [a-zA-Z0-9_-]+ -p tcp --dport (80|443) -j REDIRECT --to-port [0-9]+$
# Captive-portal filter rules: block DNS-over-TLS leakage from clients
${SERVICE_USER} ALL=(root) NOPASSWD: ${IPTABLES_BIN} ^-t filter -[ID] FORWARD -i [a-zA-Z0-9_-]+ -p tcp --dport 853 -j REJECT$
# Captive-portal INPUT rules: allow hotspot clients through to Flask port (Trixie nftables firewall)
${SERVICE_USER} ALL=(root) NOPASSWD: ${IPTABLES_BIN} ^-t filter -[ID] INPUT -i [a-zA-Z0-9_-]+ -p (tcp|udp) --dport [0-9]+ -j ACCEPT$

# Hotspot DHCP: stop/start system dnsmasq at runtime so NM can bind port 53/67.
# Without these, the sudo call fails silently and dnsmasq keeps port 53, preventing
# NM from starting its own dnsmasq instance for ipv4.method=shared DHCP.
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} stop dnsmasq
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start dnsmasq
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} stop dnsmasq.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start dnsmasq.service

# Hotspot firewall: add/remove an accept rule for the AP interface in the
# native nftables 'inet filter input' chain (Debian Trixie default policy drop).
# iptables-nft rules go into a separate 'ip filter' namespace and do NOT protect
# against the inet filter DROP — only direct nft commands do.
${SERVICE_USER} ALL=(root) NOPASSWD: ${NFT_BIN} ^insert rule inet filter input iifname [a-zA-Z0-9_-]+ accept$
${SERVICE_USER} ALL=(root) NOPASSWD: ${NFT_BIN} ^delete rule inet filter input handle [0-9]+$
${SERVICE_USER} ALL=(root) NOPASSWD: ${NFT_BIN} -a list chain inet filter input

# Dependency health check: validates a self-contained ruleset (own throwaway
# table/chain, read from stdin) via -c -f - — never touches the live 'inet
# filter input' chain, which doesn't exist outside of active hotspot mode.
${SERVICE_USER} ALL=(root) NOPASSWD: ${NFT_BIN} -c -f -

# Setup hotspot: interface handoff between NetworkManager (station mode) and
# hostapd (AP mode). mempaper releases the interface before starting hostapd
# and hands it back to NM when the hotspot tears down.
${SERVICE_USER} ALL=(root) NOPASSWD: ${IP_BIN} ^link set [a-zA-Z0-9_-]+ up$
${SERVICE_USER} ALL=(root) NOPASSWD: ${IP_BIN} ^addr add [0-9./]+ dev [a-zA-Z0-9_-]+$
${SERVICE_USER} ALL=(root) NOPASSWD: ${IP_BIN} ^addr flush dev [a-zA-Z0-9_-]+$

# WiFi radio unblock: lifts a persisted software rfkill soft-block at startup
# (e.g. NetworkManager.state's WirelessEnabled saved as false across a
# reboot) so the radio doesn't come up disabled independent of the
# one-time country-code fix applied at install time.
${SERVICE_USER} ALL=(root) NOPASSWD: ${RFKILL_BIN} unblock wifi

# Setup hotspot: start/stop/restart the hostapd (AP) and dnsmasq (DHCP/DNS)
# systemd units. systemd supervises the actual processes (crash-restart,
# journald logging) — mempaper only ever asks it to start/stop/restart.
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-hostapd.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} stop mempaper-hostapd.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} restart mempaper-hostapd.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-dnsmasq.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} stop mempaper-dnsmasq.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} restart mempaper-dnsmasq.service

# Package build worker. Fixed unit name and no arguments, so there is nothing to
# redirect; what it builds comes from a queue file the service user already owns.
# The reach is unchanged - the service user can run pip against its own
# virtualenv without any of this. What the unit adds is a control group of its
# own, so a build survives the restart that ends an update.
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-build.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} stop mempaper-build.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} is-active mempaper-build.service

# apt steps, each in a unit of its own so a worker restart cannot kill dpkg
# mid-transaction. Each instance runs one fixed command (see mempaper-apt-run),
# so these grant nothing the apt grants below do not already - the reconcile
# instance is the scoped install wrapper. Deliberately no stop grant.
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-apt@update.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-apt@upgrade.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-apt@full-upgrade.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-apt@autoremove.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper-apt@reconcile.service

# Swap for a pip build that runs inside mempaper itself. The build unit and the
# apt units take their own holds as root, so only this one needs a grant, and
# the helper accepts nothing but a known holder name.
${SERVICE_USER} ALL=(root) NOPASSWD: /usr/local/bin/mempaper-swap acquire pip
${SERVICE_USER} ALL=(root) NOPASSWD: /usr/local/bin/mempaper-swap release pip

# Remount root filesystem rw/ro around apt operations (read-only Pi OS root partition)
${SERVICE_USER} ALL=(root) NOPASSWD: ${MOUNT_BIN} -o remount\,rw /
${SERVICE_USER} ALL=(root) NOPASSWD: ${MOUNT_BIN} -o remount\,ro /

# Remount /boot/firmware rw/ro around apt operations — it's a separate mount
# point from / on Raspberry Pi OS, and apt upgrades that touch initramfs-tools
# write there directly (not covered by remounting / above).
${SERVICE_USER} ALL=(root) NOPASSWD: ${MOUNT_BIN} -o remount\,rw /boot/firmware
${SERVICE_USER} ALL=(root) NOPASSWD: ${MOUNT_BIN} -o remount\,ro /boot/firmware

# /run, for devices that mount it read-only. Package post-install scripts write
# there - the kernel's touches /var/run/reboot-required - and a dpkg run that
# cannot do so leaves the package unconfigured, which then blocks everything
# depending on it. The updater already remounts /run for this reason; without
# the grant that call fails and the upgrade breaks halfway with a message about
# a read-only filesystem rather than about a missing permission.
${SERVICE_USER} ALL=(root) NOPASSWD: ${MOUNT_BIN} -o remount\,rw /run
${SERVICE_USER} ALL=(root) NOPASSWD: ${MOUNT_BIN} -o remount\,ro /run

# System package updates (for SSH admin maintenance via 'ssh mempaper@<ip>')
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_BIN} update
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_BIN} upgrade -y
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_BIN} autoremove -y
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_GET_BIN} update
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_GET_BIN} upgrade -y
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_GET_BIN} autoremove -y

# Full upgrade. Unlike 'upgrade', this one is allowed to install new packages and
# to REMOVE existing ones in order to resolve a dependency change - which is both
# why it is needed (an ordinary upgrade silently holds back anything requiring a
# new dependency, and that residue never clears) and why it is the most dangerous
# grant in this file. The web route never calls it blind: it first runs
# 'apt-get -s dist-upgrade', which needs no privileges at all, and refuses to
# proceed if the simulation wants to remove a package that apt-requirements.txt
# declares or that the Python pin depends on.
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_GET_BIN} dist-upgrade -y
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_BIN} full-upgrade -y

# Scoped apt install wrapper — only installs packages from apt-requirements.txt,
# accepts no arguments (no wildcard, cannot be used to install arbitrary packages).
${SERVICE_USER} ALL=(root) NOPASSWD: ${APT_INSTALL_WRAPPER}

# Python minor-version upgrade wrapper — unholds, upgrades, rebuilds venv.
# Scoped to a single fixed script path; cannot install arbitrary packages.
${SERVICE_USER} ALL=(root) NOPASSWD: ${UPGRADE_PYTHON_WRAPPER}

# Post-install system configuration (periodic TRIM, and whatever a later release
# adds). Lets the web updater apply system state it otherwise could not touch.
# Scoped to a single fixed script path; takes no arguments.
${SERVICE_USER} ALL=(root) NOPASSWD: ${POSTINSTALL_WRAPPER}

# Permissions refresh — re-runs install_permissions.sh for this same user,
# so a release that changes a wrapper or adds a sudoers grant reaches the device
# through the web updater instead of waiting for someone to SSH in as pi.
# Only a release signed with the installed key is accepted; see the wrapper.
${SERVICE_USER} ALL=(root) NOPASSWD: ${REFRESH_PERMS_WRAPPER}

# WiFi profile clear wrapper — deletes all saved client WiFi profiles including
# Pi Imager netplan-managed connections that nmcli refuses to remove directly.
# --no-reload variant keeps SSH alive; changes take effect on next reboot.
${SERVICE_USER} ALL=(root) NOPASSWD: ${CLEAR_WIFI_WRAPPER}
${SERVICE_USER} ALL=(root) NOPASSWD: ${CLEAR_WIFI_WRAPPER} --no-reload

# Filesystem-only saved-WiFi check — lets startup skip waiting on
# NetworkManager entirely when there's nothing saved to reconnect to.
${SERVICE_USER} ALL=(root) NOPASSWD: ${HAS_SAVED_WIFI_WRAPPER}

# Pre-declare / undo wlan0 as NetworkManager-unmanaged around a factory
# reset, so hotspot bring-up doesn't need to wait for NM's D-Bus readiness.
${SERVICE_USER} ALL=(root) NOPASSWD: ${NET_OVERRIDE_WRAPPER} wlan0-unmanaged
${SERVICE_USER} ALL=(root) NOPASSWD: ${RM_BIN} -f /etc/NetworkManager/conf.d/99-mempaper-wlan0-unmanaged.conf

# Disable cloud-init's per-boot network re-application after a WiFi clear —
# Raspberry Pi Imager's NoCloud datasource re-injects the original WiFi
# network from /boot/firmware/ on every boot otherwise, silently undoing the
# clear above before the app's own "no saved networks" check ever runs.
${SERVICE_USER} ALL=(root) NOPASSWD: ${NET_OVERRIDE_WRAPPER} cloud-init-off

# Service control
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} start mempaper.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} stop mempaper.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} restart mempaper.service
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} reboot
${SERVICE_USER} ALL=(root) NOPASSWD: ${SYSTEMCTL_BIN} poweroff

# SSH key management for pi user (web GUI provisioning of admin SSH access).
# This one is admin access by design: whoever controls the service user can log
# in as pi, and pi can usually sudo. Delete these five lines to give that up.
${SERVICE_USER} ALL=(root) NOPASSWD: ${MKDIR_BIN} -p /home/pi/.ssh
${SERVICE_USER} ALL=(root) NOPASSWD: ${TEE_BIN} /home/pi/.ssh/authorized_keys
${SERVICE_USER} ALL=(root) NOPASSWD: ${CHMOD_BIN} 700 /home/pi/.ssh
${SERVICE_USER} ALL=(root) NOPASSWD: ${CHMOD_BIN} 600 /home/pi/.ssh/authorized_keys
${SERVICE_USER} ALL=(root) NOPASSWD: ${CAT_BIN} /home/pi/.ssh/authorized_keys
EOF
chmod 440 "${SUDOERS_NEW}"
# Without valid rules the files already there stay in force, and the script
# carries on but ends with an error.
SUDOERS_OK=1
if SUDOERS_ERR="$(visudo -c -f "${SUDOERS_NEW}" 2>&1)"; then
    mv -f "${SUDOERS_NEW}" "${SUDOERS_FILE}"
    detail "✅ sudo rules written: ${SUDOERS_FILE}"
    echo "✅ sudo rules checked and active"
    # Files in /etc/sudoers.d are all live, so the legacy one would keep
    # granting what the new set leaves out.
    if [ -f "${LEGACY_SUDOERS_FILE}" ]; then
        rm -f "${LEGACY_SUDOERS_FILE}"
        detail "🧹 Removed ${LEGACY_SUDOERS_FILE}, which the new rules replace"
    fi
else
    SUDOERS_OK=0
    rm -f "${SUDOERS_NEW}"
    echo "❌ The new sudo rules are not valid and were not installed:"
    echo "${SUDOERS_ERR}"
fi

# Ensure the service user is in the 'netdev' group
if id -nG "${SERVICE_USER}" | grep -qw netdev; then
    detail "✅ ${SERVICE_USER} is in the netdev group"
else
    usermod -aG netdev "${SERVICE_USER}"
    detail "✅ ${SERVICE_USER} added to the netdev group"
fi

# Also install a .pkla (legacy localauthority) file for settings.modify.system
# On Raspberry Pi OS the JavaScript rule alone cannot grant this action.
PKLA_DIR="/etc/polkit-1/localauthority/50-local.d"
PKLA_FILE="${PKLA_DIR}/90-mempaper-wifi.pkla"
mkdir -p "${PKLA_DIR}"
cat > "${PKLA_FILE}" <<'EOF'
[mempaper-wifi-modify-system]
Identity=unix-group:netdev
Action=org.freedesktop.NetworkManager.settings.modify.system
ResultAny=yes
ResultInactive=yes
ResultActive=yes

[mempaper-wifi-network-control]
Identity=unix-group:netdev
Action=org.freedesktop.NetworkManager.network-control
ResultAny=yes
ResultInactive=yes
ResultActive=yes

[mempaper-wifi-enable-disable]
Identity=unix-group:netdev
Action=org.freedesktop.NetworkManager.enable-disable-wifi
ResultAny=yes
ResultInactive=yes
ResultActive=yes
EOF
chmod 644 "${PKLA_FILE}"
detail "✅ polkit rule for older systems written: ${PKLA_FILE}"

# Restart polkit so the new rule is picked up immediately
# Some older Pi OS images use the second unit name.
if systemctl restart polkit 2>/dev/null || systemctl restart polkitd 2>/dev/null; then
    detail "✅ polkit restarted"
else
    echo "⚠️  Could not restart polkit. Reboot the Pi to apply the new rules"
fi

if command -v nmcli >/dev/null 2>&1; then
    _PERMS=$(sudo -u "$SERVICE_USER" env LC_ALL=C nmcli general permissions 2>/dev/null || true)
    _MODIFY=$(echo "$_PERMS" | grep -c 'settings\.modify\.system.*yes' || true)
    _SHARE=$(echo  "$_PERMS" | grep -c 'wifi\.share\.protected.*yes'   || true)
    if [ "$_MODIFY" -ge 1 ] && [ "$_SHARE" -ge 1 ]; then
        echo "✅ mempaper can change Wi-Fi settings"
    else
        echo "⚠️  mempaper cannot change Wi-Fi settings yet. Reboot the Pi to apply the new rules"
    fi
else
    echo "⚠️  mempaper cannot change Wi-Fi settings, because nmcli (NetworkManager) is not installed"
fi

# --- Setup hotspot ------------------------------------------------------------
# enable, disable, mask and daemon-reload each make systemd read all its units
# again, which takes seconds on a Pi Zero. So from here on they only run where
# something has to change.
HOTSPOT_READY=1

_is_masked() {
    [ "$(systemctl is-enabled "$1" 2>/dev/null)" = "masked" ]
}

# package: mempaper runs the program in a unit of its own, so the one from the
# package must never start. Masking also survives a reinstall of the package.
claim_program() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "📦 Installing $1 for the setup hotspot..."
        apt-get install -y "$1" >/dev/null 2>&1 || true
    fi
    if ! _is_masked "$1" || systemctl is-active --quiet "$1" 2>/dev/null; then
        systemctl stop "$1" 2>/dev/null || true
        systemctl disable "$1" 2>/dev/null || true
        systemctl mask "$1" 2>/dev/null || true
    fi
    if ! command -v "$1" >/dev/null 2>&1; then
        HOTSPOT_READY=0
        echo "⚠️  Could not install $1, which the setup hotspot needs. Try: sudo apt-get install $1"
    elif ! _is_masked "$1"; then
        HOTSPOT_READY=0
        echo "⚠️  Could not turn off the system's own $1 service, which can block the setup hotspot"
    else
        detail "✅ The system's own $1 service is turned off"
    fi
}

claim_program dnsmasq   # DHCP and wildcard DNS for the captive portal
claim_program hostapd   # the access point itself

# Install the two on-demand systemd units mempaper starts/stops for the setup
# hotspot. Neither is enabled — mempaper_app.py controls them directly via
# 'systemctl start|stop|restart' (see sudoers rules above).
#
# They read their config through mempaper-hotspot-config, which takes it from
# <project>/cache/. Not /tmp: mempaper.service's PrivateTmp would put a /tmp
# write in a namespace private to that service, invisible to these units.
UNITS_CHANGED=0
# unit name, content from stdin
install_unit() {
    local target="/etc/systemd/system/$1" new
    new="$(mktemp)"
    cat > "${new}"
    if ! cmp -s "${new}" "${target}"; then
        install -m 644 "${new}" "${target}"
        UNITS_CHANGED=1
    fi
    rm -f "${new}"
}
install_unit mempaper-hostapd.service < "${SCRIPT_DIR}/mempaper-hostapd.service"
install_unit mempaper-dnsmasq.service < "${SCRIPT_DIR}/mempaper-dnsmasq.service"
# Package work that runs for hours lives in a unit of its own, so restarting
# mempaper.service cannot kill it. Not enabled: mempaper writes a queue and
# starts it on demand.
BUILD_UNIT="$(mktemp)"
sed -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" -e "s|__SERVICE_USER__|${SERVICE_USER}|g" \
    "${SCRIPT_DIR}/mempaper-build.service" > "${BUILD_UNIT}"
install_unit mempaper-build.service < "${BUILD_UNIT}"
rm -f "${BUILD_UNIT}"
# apt steps likewise, so dpkg never runs inside mempaper.service's cgroup. A
# template with nothing to substitute; mempaper starts one instance per step.
install_unit mempaper-apt@.service < "${SCRIPT_DIR}/mempaper-apt@.service"
[ "${UNITS_CHANGED}" = "0" ] || systemctl daemon-reload
detail "✅ Services for the setup hotspot, apt and package builds are in place"

# Disable nftables systemd service so its inet-filter DROP policy never loads.
# Trixie's default /etc/nftables.conf creates an 'inet filter input' chain with
# policy drop, which silently kills DHCP DISCOVER broadcasts (UDP 67) from
# hotspot clients. NM's iptables-nft NAT and DHCP rules use separate 'ip nat'
# and 'ip filter' tables (policy accept) — they work correctly without this service.
_nftables_is_on() {
    systemctl is-enabled --quiet nftables 2>/dev/null || systemctl is-active --quiet nftables 2>/dev/null
}
if _nftables_is_on; then
    systemctl stop nftables 2>/dev/null || true
    systemctl disable nftables 2>/dev/null || true
fi
if _nftables_is_on; then
    HOTSPOT_READY=0
    echo "⚠️  Could not turn off the nftables service, which can block the setup hotspot"
else
    detail "✅ The nftables service is turned off"
fi
[ "${HOTSPOT_READY}" = "0" ] || echo "✅ Setup hotspot services ready"

# --- Integrated mode cleanup -------------------------------------------------
# The setup hotspot is part of mempaper.service, without a service of its own.
ONBOARDING_UNIT=/etc/systemd/system/mempaper-onboarding.service
if [ -e "${ONBOARDING_UNIT}" ] || [ -L "${ONBOARDING_UNIT}" ]; then
    systemctl stop mempaper-onboarding.service 2>/dev/null || true
    systemctl disable mempaper-onboarding.service 2>/dev/null || true
    rm -f "${ONBOARDING_UNIT}"
    systemctl daemon-reload
fi

if systemctl is-enabled --quiet mempaper.service 2>/dev/null \
    || systemctl enable mempaper.service 2>/dev/null; then
    detail "✅ mempaper.service starts at boot"
else
    echo "⚠️  Could not set mempaper.service to start at boot. Before its first installation this is normal"
fi

if [ "${SUDOERS_OK}" = "0" ]; then
    echo "❌ Finished without the new sudo rules. Functions that need them, such as updates and the setup hotspot, may fail"
    exit 1
fi
detail "✅ Done. New group memberships apply after: sudo systemctl restart mempaper.service"
