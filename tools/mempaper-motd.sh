#!/usr/bin/env bash
# tools/mempaper-motd.sh — SSH login system overview for mempaper
#
# Installed by install.sh as a symlink:
#   /etc/profile.d/mempaper-motd.sh        (sourced on SSH login)
#   /usr/local/bin/mempaper                (direct CLI invocation)
#
# This file is sourced by bash for interactive login shells.
# Do NOT use 'set -e' — an error would exit the user's login shell.

# When run directly (not sourced from profile.d), skip the SSH guard.
# Use -ef (same inode) rather than string equality — symlinks give different
# path strings for $0 vs BASH_SOURCE[0] even when pointing to the same file.
if [[ ! "${BASH_SOURCE[0]}" -ef "${0}" ]]; then
    # Being sourced — only proceed for interactive SSH sessions.
    case "$-" in *i*) ;; *) return 0 2>/dev/null; exit 0 ;; esac
    [ -n "${SSH_CONNECTION:-}${SSH_TTY:-}" ] || return 0
fi

PROJECT_DIR="/home/mempaper/btc-mempaper"
CONFIG_FILE="${PROJECT_DIR}/config/config.json"
MEMES_DIR="${PROJECT_DIR}/static/memes"

# The banner only prints what is known on this device, so it never waits for the
# network. What needs a request is looked up in the background once the banner
# is on screen, and is stored here for the next one.
#
# Starting a program takes a noticeable part of a second on a Pi Zero, so bash
# does here what it can do itself. The helpers below return in _V, because
# $(...) would start a process as well.
_STORE="${XDG_CACHE_HOME:-${HOME}/.cache}/mempaper-motd"
printf -v _NOW '%(%s)T' -1

# File content -> _V, empty if it cannot be read.
_slurp() {
    _V=""
    { IFS= read -r -d '' _V < "$1"; } 2>/dev/null
    return 0
}

# JSON text, key, default -> _V. For the plain values of the app's own files.
_json() {
    local re="\"$2\"[[:space:]]*:[[:space:]]*(\"([^\"]*)\"|([^][:space:],}\"]+))"
    _V=""
    [[ "$1" =~ ${re} ]] && _V="${BASH_REMATCH[2]}${BASH_REMATCH[3]}"
    case "${_V}" in ''|null) _V="$3" ;; esac
}

# A number grouped the way the app's number_format setting groups it -> _V, so
# the banner and the display do not punctuate the same block height differently.
# Anything that is not a whole number stays as it is.
_group() {
    local n="$1" sep="."
    _V="$1"
    case "${n}" in ''|*[!0-9]*) return ;; esac
    [ "${NUMBER_FORMAT:-eu}" = "us" ] && sep=","
    _V=""
    while [ "${#n}" -gt 3 ]; do
        _V="${sep}${n: -3}${_V}"
        n="${n:0:${#n}-3}"
    done
    _V="${n}${_V}"
}

# ── Origin ────────────────────────────────────────────────────────────────────
# The latest release is asked of this checkout's own origin, not of a hardcoded
# upstream repo: a fork or a self-hosted GitLab mirror does not have upstream's
# tags to update to.
_REMOTE=$(git -C "${PROJECT_DIR}" -c safe.directory="${PROJECT_DIR}" remote get-url origin 2>/dev/null)
_REMOTE="${_REMOTE%.git}"
_REMOTE="${_REMOTE%/}"
# host and owner/repo, handling https://host/path and git@host:path alike
_REMOTE="${_REMOTE#*://}"
[[ "${_REMOTE}" =~ ^[^@/]+@ ]] && _REMOTE="${_REMOTE#*@}"
_RHOST="${_REMOTE%%[:/]*}"
_RHOST="${_RHOST,,}"
_RPATH="${_REMOTE#*[:/]}"

# ── color codes ──────────────────────────────────────────────────────────────
_B='\033[1m'   _R='\033[0m'   _D='\033[2m'
_O='\033[38;5;214m'   _G='\033[32m'   _RE='\033[31m'   _Y='\033[33m'
_W='\033[1;97m'
_GY='\033[90m'

# ── Config ────────────────────────────────────────────────────────────────────
_slurp "${CONFIG_FILE}"
_CFG="${_V}"
_json "${_CFG}" mempool_host "mempool.space";       MEMPOOL_HOST="${_V}"
_json "${_CFG}" mempool_rest_port 443;              MEMPOOL_PORT="${_V}"
_json "${_CFG}" mempool_use_https true;             MEMPOOL_HTTPS="${_V}"
_json "${_CFG}" mempool_use_tor false;              MEMPOOL_TOR="${_V}"
_json "${_CFG}" tor_socks_host "127.0.0.1";         TOR_SOCKS_HOST="${_V}"
_json "${_CFG}" tor_socks_port 9050;                TOR_SOCKS_PORT="${_V}"
_json "${_CFG}" e-ink-display-connected false;      DISP_ON="${_V}"
_json "${_CFG}" omni_device_name none;              DEVICE_NAME="${_V}"
_json "${_CFG}" number_format eu;                   NUMBER_FORMAT="${_V}"
unset _CFG

# The app's own error state, kept beside the config rather than in it: set
# after three consecutive refresh failures, while the operator's switch stays
# on and the panel is retried once per block.
_slurp "${PROJECT_DIR}/cache/display_state.json"
_json "${_V}" state ""
DISP_STATE="${_V}"

# Mempool URL
if [ "$MEMPOOL_HTTPS" = "true" ]; then
    [ "$MEMPOOL_PORT" = "443" ] \
        && _MURL="https://${MEMPOOL_HOST}" \
        || _MURL="https://${MEMPOOL_HOST}:${MEMPOOL_PORT}"
else
    [ "$MEMPOOL_PORT" = "80" ] \
        && _MURL="http://${MEMPOOL_HOST}" \
        || _MURL="http://${MEMPOOL_HOST}:${MEMPOOL_PORT}"
fi

# ── Banner ────────────────────────────────────────────────────────────────────
_sp=26
_bl=(
    $'  _ __ ___   ___ _ __ ___  _ __   __ _ _ __   ___ _ __'
    $' | \'_ ` _ \\ / _ \\ \'_ ` _ \\| \'_ \\ / _` | \'_ \\ / _ \\ \'__|'
    $' | | | | | |  __/ | | | | | |_) | (_| | |_) |  __/ |'
    $' |_| |_| |_|\\___|_| |_| |_| .__/ \\__,_| .__/ \\___|_|'
    $'                          |_|         |_|'
)
printf '\n'
for _l in "${_bl[@]}"; do
    printf '%b%s%b%s%b\n' "${_W}" "${_l:0:$_sp}" "${_O}" "${_l:$_sp}" "${_R}"
done
printf '\n'
_ORIGIN="${_REMOTE/:/\/}"
[ -n "${_ORIGIN}" ] || _ORIGIN="github.com/satcat21/btc-mempaper"
printf '%b\n' "  ${_B}${_Y}Bitcoin Meme Block Clock  ·  ${_ORIGIN}${_R}"

# ── Version info ──────────────────────────────────────────────────────────────
_slurp /etc/os-release
_OS_PRETTY=""
[[ "${_V}" =~ PRETTY_NAME=\"?([^\"$'\n']*) ]] && _OS_PRETTY="${BASH_REMATCH[1]}"
_PY_VER=$(python3 --version 2>/dev/null)
_PY_VER="${_PY_VER#Python }"
_MVER=$(git -C "${PROJECT_DIR}" -c safe.directory="${PROJECT_DIR}" describe --tags --abbrev=0 2>/dev/null || echo "unknown")

# The latest release, if the last lookup found one newer than what is installed.
_LATEST=""
_LATEST_AT=0
{ read -r _from _tag _at < "${_STORE}/release"; } 2>/dev/null
if [ "${_from:-}" = "${_RHOST}/${_RPATH}" ] && [[ "${_at}" =~ ^[0-9]+$ ]]; then
    _LATEST_AT="${_at}"
    if [ "${_tag}" != "${_MVER}" ] \
       && [ "$(printf '%s\n' "${_MVER}" "${_tag}" | sort -V | tail -n 1)" = "${_tag}" ]; then
        _LATEST="${_tag}"
    fi
fi
unset _from _tag _at

printf '\n'
printf "  %b%s%b\n" "${_D}" "${_OS_PRETTY}" "${_R}"
printf "  Python %-10s mempaper %s" "${_PY_VER}" "${_MVER}"
if [ -n "$_LATEST" ]; then
    printf "   %b${_B}→ %s available${_R}" "${_Y}" "${_LATEST}"
fi
printf '\n'
# The settings page is the reason most people log into this device at all,
# and the address is the one thing an SSH session cannot tell them. First
# global IPv4 rather than the hostname: .local depends on mDNS resolving
# from whatever machine they are sitting at, and it often does not.
_IP="${HOSTNAME}.local"
for _v in $(hostname -I 2>/dev/null); do
    [[ "${_v}" =~ ^[0-9]+\. ]] && { _IP="${_v}"; break; }
done
printf "  %bhttp://%s:5000%b\n" "${_O}" "${_IP}" "${_R}"
if [ -n "$_LATEST" ]; then
    _CU=$(id -un 2>/dev/null || echo "${USER:-unknown}")
    if [ "$_CU" = "mempaper" ]; then
        printf "  %bUpdate: git -C ~/btc-mempaper fetch --tags%b\n" "${_D}" "${_R}"
        printf "  %b        git -C ~/btc-mempaper checkout %s%b\n" "${_D}" "${_LATEST}" "${_R}"
    else
        printf "  %bUpdate: sudo -u mempaper git -C %s fetch --tags%b\n" "${_D}" "${PROJECT_DIR}" "${_R}"
        printf "  %b        sudo -u mempaper git -C %s checkout %s%b\n" "${_D}" "${PROJECT_DIR}" "${_LATEST}" "${_R}"
    fi
    printf "  %b        sudo systemctl restart mempaper.service%b\n" "${_D}" "${_R}"
fi
printf '\n'

# ── Minification notice ────────────────────────────────────────────────────────
_DIST_EXISTS=false
_MINIFY_STALE=false
_JS_DIST="${PROJECT_DIR}/static/js/dist"
_CSS_DIST="${PROJECT_DIR}/static/css/dist"
# The newest dist file is the staleness reference.
_DIST_REF=""
for _f in "$_JS_DIST"/*.js "$_CSS_DIST"/*.css; do
    [ -f "$_f" ] || continue
    _DIST_EXISTS=true
    if [ -z "$_DIST_REF" ] || [ "$_f" -nt "$_DIST_REF" ]; then _DIST_REF="$_f"; fi
done
# Stale when at least one source file is newer than the newest dist file
if [ -n "$_DIST_REF" ]; then
    for _f in "${PROJECT_DIR}"/static/js/*.js "${PROJECT_DIR}"/static/css/*.css; do
        [ "$_f" -nt "$_DIST_REF" ] && { _MINIFY_STALE=true; break; }
    done
fi
# Show when stale, or when an update is available (minify must be re-run after checkout)
if [ "$_MINIFY_STALE" = "true" ] || \
   { [ "$_DIST_EXISTS" = "true" ] && [ -n "$_LATEST" ]; }; then
    _MCU=$(id -un 2>/dev/null || echo "${USER:-unknown}")
    if [ "$_MINIFY_STALE" = "true" ]; then
        printf "  %b${_B}⚡ Minified JS/CSS is stale${_R}%b — re-run minify.py:\n" "${_Y}" "${_R}"
    else
        printf "  %b${_B}⚡ Re-run minify.py after updating${_R}%b:\n" "${_Y}" "${_R}"
    fi
    if [ "$_MCU" = "mempaper" ]; then
        printf "  %bcd ~/btc-mempaper && .venv/bin/python tools/minify.py%b\n" "${_D}" "${_R}"
    else
        printf "  %bsudo -u mempaper sh -c 'cd %s && .venv/bin/python tools/minify.py'%b\n" "${_D}" "${PROJECT_DIR}" "${_R}"
    fi
    printf '\n'
fi

# ── System stats ──────────────────────────────────────────────────────────────

# Temperature
_slurp /sys/class/thermal/thermal_zone0/temp
_T=$(( ${_V:-0} / 1000 ))
if   [ "$_T" -ge 70 ]; then _TC="${_RE}"
elif [ "$_T" -ge 55 ]; then _TC="${_Y}"
else                        _TC="${_G}"
fi

# Uptime (e.g. "3d, 4h, 22m")
_slurp /proc/uptime
_s="${_V%%.*}"
: "${_s:=0}"
_UP="$(( _s / 60 % 60 ))m"
[ "${_s}" -lt 3600 ]  || _UP="$(( _s / 3600 % 24 ))h, ${_UP}"
[ "${_s}" -lt 86400 ] || _UP="$(( _s / 86400 ))d, ${_UP}"

# Memory — read /proc/meminfo directly (no locale dependency; free translates headers)
_MT=1
_MA=0
while read -r _k _v _; do
    case "${_k}" in
        MemTotal:)     _MT=$(( _v / 1024 )) ;;
        MemAvailable:) _MA=$(( _v / 1024 )); break ;;
    esac
done < /proc/meminfo
_MU=$(( _MT - _MA ))
_MP=$(( _MU * 100 / _MT ))
if   [ "${_MP}" -ge 85 ]; then _MMC="${_RE}"
elif [ "${_MP}" -ge 70 ]; then _MMC="${_Y}"
else                           _MMC="${_G}"
fi

# Disk (root filesystem)
{ read -r _; read -r _ _DT _DU _ _DP _; } < <(df -h / 2>/dev/null)
_DP="${_DP%\%}"
if   [ "${_DP:-0}" -ge 85 ]; then _DC="${_RE}"
elif [ "${_DP:-0}" -ge 70 ]; then _DC="${_Y}"
else                              _DC="${_G}"
fi

# Load averages, each coloured by load per core: a load of 1.0 is one core
# fully busy, so a Pi Zero is saturated at 1.0 and a Pi 4 only at 4.0. Read from
# /proc/loadavg rather than uptime, whose decimal mark follows the locale; the
# banner formats it the way the app's number_format setting does instead.
_NCPU=$(nproc 2>/dev/null || echo 1)
[ "${_NCPU:-0}" -ge 1 ] 2>/dev/null || _NCPU=1
_LDP=""   # plain, for measuring the column
_LDC=""   # coloured, for printing
_slurp /proc/loadavg
read -r _l1 _l2 _l3 _ <<< "${_V}"
for _v in ${_l1} ${_l2} ${_l3}; do
    _n=$(( 10#${_v/./} ))   # hundredths
    if   [ "${_n}" -gt $(( 100 * _NCPU )) ]; then _c="${_RE}"
    elif [ "${_n}" -ge $((  95 * _NCPU )) ]; then _c="${_Y}"
    else                                          _c="${_G}"
    fi
    [ "${NUMBER_FORMAT}" = "us" ] || _v="${_v/./,}"
    [ -n "${_LDP}" ] && { _LDP="${_LDP}, "; _LDC="${_LDC}, "; }
    _LDP="${_LDP}${_v}"
    _LDC="${_LDC}${_c}${_v}${_R}"
done
[ -n "${_LDP}" ] || { _LDP="?"; _LDC="?"; }
_LDPAD=$(( 22 - ${#_LDP} ))
[ "${_LDPAD}" -ge 0 ] || _LDPAD=0

# Swap. Worth a row on a 512 MB device: a source build that outgrows RAM is
# killed rather than slowed, and swap in use is the warning before that happens.
#
# zram and the swap file are shown apart because they mean different things.
# zram is compressed RAM that Raspberry Pi OS sets up itself: always on, no SD
# card writes, and some use of it is normal. The swap file is on the card and
# mempaper-swap keeps it off except during builds and apt runs - so a single
# total made a healthy zram device read as a swap file that failed to switch off.
_SWAPFILE="/swapfile"
_ZT=0 _ZU=0 _FT=0 _FU=0
while read -r _k _ _v _n _; do
    case "${_k}" in
        Filename)   ;;
        /dev/zram*) _ZT=$(( _ZT + _v )); _ZU=$(( _ZU + _n )) ;;
        *)          _FT=$(( _FT + _v )); _FU=$(( _FU + _n )) ;;
    esac
done 2>/dev/null < /proc/swaps
_ZT=$(( _ZT / 1024 )) _ZU=$(( _ZU / 1024 )) _FT=$(( _FT / 1024 )) _FU=$(( _FU / 1024 ))

# label used total red% yellow% -> "label used/total MB (p%)" in _V, numbers coloured
_swap_part() {
    local p=$(( $2 * 100 / $3 )) c="${_G}" used
    if   [ "$p" -ge "$4" ]; then c="${_RE}"
    elif [ "$p" -ge "$5" ]; then c="${_Y}"
    fi
    _group "$2"; used="${_V}"
    _group "$3"
    _V="$1 ${c}${used}/${_V} MB (${p}%)${_R}"
}

# zram filling up is the warning; up to half of it in use is routine.
_SWZ=""
[ "${_ZT}" -gt 0 ] && { _swap_part zram "${_ZU}" "${_ZT}" 80 50; _SWZ="${_V}"; }
if [ "${_FT}" -gt 0 ]; then
    _swap_part file "${_FU}" "${_FT}" 50 20
    _SWF="${_V}"
elif [ -e "${_SWAPFILE}" ]; then
    _SWF="file ${_GY}off${_R}"
else
    _SWF=""
fi

# One swap kind per line: the first sits beside the swap label, a second goes on
# the row below under an empty label, so neither line runs past the terminal.
if [ -n "${_SWZ}" ]; then
    _SW1="${_SWZ}"; _SW2="${_SWF}"
elif [ -n "${_SWF}" ]; then
    _SW1="${_SWF}"; _SW2=""
else
    _SW1="${_Y}none${_R}"; _SW2=""
fi

_group "${_MU}"; _MEMV="${_MMC}${_V}"
_group "${_MT}"; _MEMV="${_MEMV}/${_V} MB (${_MP}%)${_R}"

# ── mempaper stats ────────────────────────────────────────────────────────────

# Service status
_SVC=$(systemctl is-active mempaper.service 2>/dev/null || true)
: "${_SVC:=unknown}"
if [ "$_SVC" = "active" ]; then _SD="${_G}"; _SL="running"
else                            _SD="${_RE}"; _SL="${_SVC}"
fi

# Meme count
# One dot per file, counted by length.
_MC=$(find "$MEMES_DIR" -maxdepth 1 -type f \
    \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' \
       -o -iname '*.gif' -o -iname '*.webp' \) -printf '.' 2>/dev/null)
_group "${#_MC}"
_MC="${_V}"

# The mempool host shares its row with the memes count, so it has the same
# 20-character column as the service and display values. A host that fits is
# shown whole; a longer one - a v3 onion is 62 - keeps its head and its tail.
# ASCII dots rather than a single ellipsis character: printf pads by byte count,
# and a multi-byte glyph would throw the width calculation off.
_ML="${MEMPOOL_HOST}"
[ "${#_ML}" -le 20 ] || _ML="${_ML:0:8}...${_ML: -9}"

# Block height — the newer of the app's last image and the last lookup below.
_slurp "${PROJECT_DIR}/cache/cache.json"
_APP="${_V}"
_json "${_APP}" block_height ""; _TIP="${_V}"
_json "${_APP}" timestamp 0;     _SEEN="${_V%%.*}"
unset _APP
[[ "${_TIP}" =~ ^[0-9]+$ && "${_SEEN}" =~ ^[0-9]+$ ]] || { _TIP=""; _SEEN=0; }

_TIP_AT=0
_FAILED=0
{ read -r _from _v _n < "${_STORE}/tip"; } 2>/dev/null
if [ "${_from:-}" = "${_MURL}" ] && [[ "${_n}" =~ ^[0-9]+$ ]]; then
    _TIP_AT="${_n}"
    if ! [[ "${_v}" =~ ^[0-9]+$ ]]; then
        _FAILED="${_n}"
    elif [ "${_n}" -gt "${_SEEN}" ]; then
        _TIP="${_v}"
        _SEEN="${_n}"
    fi
fi
unset _from

# The dot carries the state, so the label is the host and nothing else. Red: the
# last lookup failed and nothing has arrived since, or there has been no block
# for two hours, which hardly ever happens by chance. Grey: nothing known yet.
_BH="—"
[ -z "${_TIP}" ] || { _group "${_TIP}"; _BH="${_V}"; }
if [ "${_SEEN}" -eq 0 ] && [ "${_FAILED}" -eq 0 ]; then
    _MD="${_GY}"
elif [ "${_FAILED}" -gt "${_SEEN}" ] || [ $(( _NOW - _SEEN )) -gt 7200 ]; then
    _MD="${_RE}"
else
    _MD="${_G}"
fi

# Display state, as a dot rather than a word in brackets: the two rows above
# already carry their state that way, and "(enabled)" beside a device name says
# nothing the colour cannot. The display has three states:
# green is enabled, red is the error state (switched on, but three
# refreshes in a row failed and it is being retried per block), grey is a
# display the operator turned off.
_DL="${DEVICE_NAME}"
if [ "$DISP_ON" = "true" ] && [ "$DISP_STATE" = "error" ]; then
    _DD="${_RE}"
elif [ "$DISP_ON" = "true" ]; then
    _DD="${_G}"
else
    _DD="${_GY}"
    [ "${DEVICE_NAME}" = "none" ] && _DL="not configured"
fi

# ── Separator ─────────────────────────────────────────────────────────────────
# As long as the widest row, so the lines frame the text rather than stopping
# short of it. Right-hand values start at column 49 and the separator at column
# 1, so it needs 48 characters plus the longest of them. Never shorter than the
# 64 it always was, never wider than the terminal.
_SEPN=64
for _v in "${_MEMV}" "${_SW1}" "${_SW2}" "${_UP}" "${_BH}" "${_MC} files"; do
    while [[ "${_v}" =~ ^(.*)\\033\[[0-9\;]*m(.*)$ ]]; do
        _v="${BASH_REMATCH[1]}${BASH_REMATCH[2]}"
    done
    _n=$(( 48 + ${#_v} ))
    [ "${_n}" -gt "${_SEPN}" ] && _SEPN="${_n}"
done
_TCOLS=$(tput cols 2>/dev/null || echo 80)
[ "${_TCOLS:-0}" -gt 1 ] 2>/dev/null || _TCOLS=80
[ "${_SEPN}" -lt "${_TCOLS}" ] || _SEPN=$(( _TCOLS - 1 ))
printf -v _SEP '%*s' "${_SEPN}" ''
_SEP="${_SEP// /─}"

# ── Print ─────────────────────────────────────────────────────────────────────
printf ' %b\n' "${_B}${_SEP}${_R}"

# System rows. The left value column is padded by printf, so colour goes
# around the padded field rather than inside it; the right column is last on the
# line and needs no padding, so its value carries its own colour codes (%b).
# Left value column is 23 display chars; temp uses 24 to compensate for the
# 2-byte UTF-8 degree sign (° = 0xC2 0xB0) which printf counts as 2 chars.
printf "  %-9s ${_TC}%-23s${_R} %-13s %b\n" \
    "temp"   "${_T}°C"                         "memory"  "${_MEMV}"
printf "  %-9s ${_DC}%-22s${_R} %-13s %b\n" \
    "disk"   "${_DU:-?}/${_DT:-?} (${_DP:-?}%)" "swap"    "${_SW1}"
# load holds three colours in one field, so it is padded by hand.
if [ -n "${_SW2}" ]; then
    printf "  %-9s %b%*s %-13s %b\n" \
        "load"   "${_LDC}" "${_LDPAD}" ""     ""        "${_SW2}"
else
    printf "  %-9s %b\n" "load" "${_LDC}"
fi

printf ' %b\n' "${_B}${_SEP}${_R}"

# mempaper rows: label(9) + " ● "(3 vis.) + value(20) + label(13) + value
# _COL=20 empirically aligns with system rows — ● is ambiguous-width in some
# terminals, causing a 1-column offset vs. the byte-count calculation.
_COL=20

printf "  %-9s %b● %b%-${_COL}s %b%-13s %s\n" \
    "service"  "${_SD}" "${_R}" "${_SL}"  "${_R}" "uptime"        "${_UP}"

printf "  %-9s %b● %b%-${_COL}s %b%-13s %s\n" \
    "display"  "${_DD}" "${_R}" "${_DL}"  "${_R}" "block height"  "${_BH}"

printf "  %-9s %b● %b%-${_COL}s %b%-13s %s files\n" \
    "mempool"  "${_MD}" "${_R}" "${_ML}"  "${_R}" "memes count"   "${_MC}"

printf ' %b\n\n' "${_B}${_SEP}${_R}"

# ── Look up what the next banner shows ────────────────────────────────────────

# A failed lookup stores nothing, so the release from the last one stays known.
_look_up_release() {
    local url json re='"tag_name"[[:space:]]*:[[:space:]]*"([A-Za-z0-9._+-]+)"'
    [ -n "${_RHOST}" ] && [ -n "${_RPATH}" ] || return 0
    case "${_RHOST}" in
        github.com|www.github.com) url="https://api.github.com/repos/${_RPATH}/releases/latest" ;;
        # GitLab returns a list, newest first
        *) url="https://${_RHOST}/api/v4/projects/${_RPATH//\//%2F}/releases" ;;
    esac
    json=$(curl -sf --max-time 15 "${url}")
    [[ "${json}" =~ ${re} ]] && _store release "${_RHOST}/${_RPATH} ${BASH_REMATCH[1]}"
}

# One failed request is not evidence of an offline host: a Tor circuit routinely
# fails to build on the first attempt and succeeds a moment later.
#
# An .onion host resolves only through the SOCKS proxy. --socks5-hostname (not
# --socks5) leaves resolution to Tor.
_look_up_tip() {
    local proxy=() tip
    [ "${MEMPOOL_TOR}" = "true" ] && proxy=(--socks5-hostname "${TOR_SOCKS_HOST}:${TOR_SOCKS_PORT}")
    for _ in 1 2; do
        tip=$(curl -sf "${proxy[@]}" --max-time 15 "${_MURL}/api/blocks/tip/height")
        [[ "${tip}" =~ ^[0-9]+$ ]] && break
        tip="-"
    done
    _store tip "${_MURL} ${tip}"
}

# name, text: stored with the time, replacing the file in one step.
_store() {
    local now
    printf -v now '%(%s)T' -1
    printf '%s %s\n' "$2" "${now}" > "${_STORE}/$1.${BASHPID}" \
        && mv -f "${_STORE}/$1.${BASHPID}" "${_STORE}/$1"
}

# Older than a minute, or dated ahead of a clock that was set since.
_is_due() { [ $(( _NOW - $1 )) -ge 60 ] || [ "$1" -gt "${_NOW}" ]; }

# Not under sudo with the caller's home, where root's files would be in the way.
# The inner subshell keeps the job out of the user's shell, which would announce
# it, and without the terminal as its output it does not hold a session open.
if [ -O "${HOME}" ] && { _is_due "${_LATEST_AT}" || _is_due "${_TIP_AT}"; }; then
    (
        (
            trap '' HUP
            renice -n 19 -p "${BASHPID}"
            mkdir -p "${_STORE}" || exit
            _is_due "${_TIP_AT}" && _look_up_tip
            _is_due "${_LATEST_AT}" && _look_up_release
        ) </dev/null >/dev/null 2>&1 &
    )
fi

# Sourced from profile.d: leave no helper behind in the user's shell.
unset -f _slurp _json _group _swap_part _look_up_release _look_up_tip _store _is_due
