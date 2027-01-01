"""Configuration validation and normalisation.

Holds the rules that keep a saved config coherent - notably the mempool
transport slots, where clearnet and Tor each own their ports and
mempool_use_tor selects which pair is live.

Validation starts from the defaults and adds what the submitted config holds,
so a setting that none of the tables below names is dropped by a save.
"""

import re
from typing import Dict, Any
from utils.technical_config import (is_onion_host, normalize_host,
                                    MEMPOOL_DEFAULT_ONION, MEMPOOL_ONION_PRESETS,
                                    MEMPOOL_ONION_SUPERSEDED, DEVICE_DIMENSIONS)

BOOL_SETTINGS = (
    "prioritize_large_scaled_meme",
    "e-ink-display-connected",
    "show_btc_price_block",
    "show_countdown_block",
    "show_halving_block",
    "show_network_block",
    "show_difficulty_block",
    "show_bitaxe_block",
    "show_wallet_balances_block",
    "show_donation_block",
    "color_mode_dark",
    "eink_dark_mode",
    "mempool_use_https",
    "mempool_verify_ssl",
    "mempool_use_tor",
    "tor_auto_restart",
    "eink_auto_reboot",
    "mempool_is_private",
    "opsec_mode_enabled",
    "public_dashboard",
    "auto_update_enabled",
    "tang_enabled",
    "meme_sync_enabled",
    "tor_meme_downloads",
    "memes_enabled",
    "nostr_enabled",
    "nostr_use_tor",
    "nostr_live",
    "nostr_skip_sensitive",
    "xpub_enable_gap_limit",
    "xpub_enable_bootstrap_search",
)

STRING_SETTINGS = (
    "mempool_host",
    "mempool_ws_path",
    "tor_socks_host",
    "mempool_username",
    "mempool_password",
    "omni_device_name",
    "tang_url",
    "tang_thumbprint",
    "font_regular",
    "font_bold",
)

_CURRENCIES = ("USD", "EUR", "GBP", "CAD", "CHF", "AUD", "JPY")

# Setting: (accepted values, how the submitted text is normalised first)
CHOICE_SETTINGS = {
    "btc_price_currency": (_CURRENCIES, str.upper),
    "wallet_balance_currency": (_CURRENCIES, str.upper),
    "wallet_balance_unit": (("btc", "sats"), str.lower),
    "nostr_card_theme": (("light", "dark"), str),
}

# Setting: (type, lowest, highest accepted value). A value that was not
# submitted, is out of range or does not parse leaves the stored one in place.
STORED_NUMBER_SETTINGS = {
    # The manual scale's thresholds are fees, so they are floats - blocks clear
    # at fractions of a sat/vB and 0.5 must survive the round trip.
    "fee_manual_blue": (float, 0, 10000),
    "fee_manual_green": (float, 0, 10000),
    "fee_manual_yellow": (float, 0, 10000),
    "fee_manual_orange": (float, 0, 10000),
    "fee_manual_red": (float, 0, 10000),
    "mempool_rest_port": (int, 1, 65535),
    "mempool_ws_port": (int, 1, 65535),
    "tor_socks_port": (int, 1, 65535),
    "network_outage_tolerance_minutes": (int, 5, 10080),  # 5 min to 1 week
    "display_width": (int, 100, 2000),
    "display_height": (int, 100, 2000),
}

# The same, for numbers that fall back to their default instead.
DEFAULT_NUMBER_SETTINGS = {
    "xpub_gap_limit_last_n": (int, 5, 100),         # consecutive unused addresses
    "xpub_gap_limit_increment": (int, 1, 50),       # addresses per increment
    "xpub_bootstrap_max_addresses": (int, 20, 1000),
    "xpub_bootstrap_increment": (int, 1, 50),       # addresses per bootstrap increment
    "mempool_max_tracked_addresses": (int, 0, 1000),  # 0 disables push tracking entirely
    "xpub_unused_address_ttl_hours": (int, 0, 720),   # 0 always re-asks; 720 = 30 days
}

# Stored as submitted.
PASSTHROUGH_SETTINGS = (
    "language", "fee_parameter", "fee_color_mode", "number_format",
    "moscow_time_unit", "bitaxe_display_mode",
    "color_date_start_light", "color_date_end_light",
    "color_date_start_dark", "color_date_end_dark",
    "color_holiday_start_light", "color_holiday_end_light",
    "color_holiday_start_dark", "color_holiday_end_dark",
    "color_btc_price_light", "color_btc_price_dark",
    "color_bitaxe_stats_light", "color_bitaxe_stats_dark",
    "color_wallets_light", "color_wallets_dark",
    "webhook_relay_ws_url", "donation_webhook_token", "donation_display_mode",
    "color_donation_light", "color_donation_dark",
    "color_countdown_light", "color_countdown_dark",
    "color_halving_light", "color_halving_dark",
    "color_network_light", "color_network_dark",
    "color_difficulty_light", "color_difficulty_dark",
    "color_block_height_light", "color_block_height_dark",
)

# Tables of addresses, and the comment a row without one gets.
ADDRESS_TABLES = {
    "wallet_balance_addresses_with_comments": "Address",
    "bitaxe_miner_table": "Bitaxe Miner",
    "block_reward_addresses_table": "Block Reward Address",
}

_WEEKDAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


def validate_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate and sanitize configuration settings.

    Args:
        config (Dict): Configuration to validate

    Returns:
        Dict: Validated configuration
    """
    validated = self.get_default_config()
    stored = self.get_current_config() or {}

    for setting in BOOL_SETTINGS:
        if setting in config:
            validated[setting] = bool(config[setting])
    for setting in STRING_SETTINGS:
        if isinstance(config.get(setting), str):
            validated[setting] = config[setting].strip()
    for setting, (accepted, normalise) in CHOICE_SETTINGS.items():
        value = normalise(config.get(setting) or "")
        if value in accepted:
            validated[setting] = value

    _keep_wallet_off_new_host(config, stored, validated)
    _apply_numbers(config, stored, validated)
    _apply_address_tables(config, validated)
    _apply_nostr(config, validated)
    _apply_schedules(config, stored, validated)
    _apply_credentials(config, stored, validated)

    # A field the form did not post means "unchanged", never "delete it": most
    # of these have no default here, so a dropped one would vanish from
    # config.json and the config page and renderer would each show their own.
    for setting in PASSTHROUGH_SETTINGS:
        if setting in config:
            validated[setting] = config[setting]
        elif setting in stored:
            validated[setting] = stored[setting]

    _apply_mempool_host(validated)
    _apply_transport_slots(config, stored, validated)
    return validated


def _number(value, kind, lowest, highest):
    """`value` as a number of that type, or None if it is not one in the range."""
    try:
        number = kind(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if lowest <= number <= highest else None


def _apply_numbers(config, stored, validated):
    """Numeric settings, and the display size that a known device dictates."""
    for setting, (kind, lowest, highest) in STORED_NUMBER_SETTINGS.items():
        value = _number(config.get(setting), kind, lowest, highest)
        if value is not None:
            validated[setting] = value
        elif setting in stored:
            validated[setting] = stored[setting]
    for setting, (kind, lowest, highest) in DEFAULT_NUMBER_SETTINGS.items():
        value = _number(config.get(setting), kind, lowest, highest)
        if value is not None:
            validated[setting] = value

    device = validated.get("omni_device_name", "")
    if device in DEVICE_DIMENSIONS:
        width, height = DEVICE_DIMENSIONS[device]
        validated["display_width"], validated["display_height"] = width, height
        # Every save runs this, and the answer is fixed per device, so only a
        # real change is worth reporting.
        if (config.get("display_width"), config.get("display_height")) != (width, height):
            print(f"⚙️ Auto-set display dimensions for {device}: {width}×{height}")


def _keep_wallet_off_new_host(config, stored, validated):
    """
    Turn wallet monitoring off when the mempool host changes to a server that is
    not marked private.

    The settings page does so too, but it is not the only way in, and getting
    this wrong means a wallet's addresses are queried at a server the user never
    agreed to. Confirming in the same save that the instance is private is what
    allows monitoring to stay on.
    """
    new_host = normalize_host(validated.get("mempool_host", ""))
    old_host = normalize_host(stored.get("mempool_host", ""))
    if (new_host and old_host and new_host != old_host
            and not validated.get("mempool_is_private")
            and validated.get("show_wallet_balances_block")):
        validated["show_wallet_balances_block"] = False
        print("🔒 Mempool host changed and is not marked private - "
              "wallet monitoring turned off until it is re-enabled deliberately")


def _address_rows(rows, default_comment):
    """The usable rows of an address table, as (row, cleaned row) pairs."""
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and str(row.get("address", "")).strip():
            yield row, {
                "address": str(row["address"]).strip(),
                "comment": str(row.get("comment", "")).strip() or default_comment,
            }


def _apply_address_tables(config, validated):
    """The tables of wallets, miners and block reward addresses."""
    for setting, default_comment in ADDRESS_TABLES.items():
        if setting not in config:
            continue
        rows = list(_address_rows(config[setting], default_comment))
        if setting == "wallet_balance_addresses_with_comments":
            rows = [(row, {**clean, "type": str(row.get("type", "")).strip() or "address"})
                    for row, clean in rows if isinstance(row["address"], str)]
        validated[setting] = [clean for _, clean in rows]


def _nostr_accounts(items):
    """
    Nostr accounts, each once. Any form of key is accepted and stored as an
    npub, so the list reads the same however each entry was pasted in.
    """
    from lib.nostr_images import parse_pubkey, npub
    accounts = {}
    for item in items if isinstance(items, list) else ():
        key = parse_pubkey(item.get("npub", "")) if isinstance(item, dict) else None
        if key and key not in accounts:
            # Only the key: the name comes from the account's own profile.
            # image_only: its posts are shown as the bare image, like a meme,
            # not as a post card; stored only when set.
            accounts[key] = {"npub": npub(key)}
            if item.get("image_only") is True:
                accounts[key]["image_only"] = True
    return list(accounts.values())


def _apply_nostr(config, validated):
    """Nostr accounts, relays and how long their posts are shown."""
    if "nostr_accounts" in config:
        validated["nostr_accounts"] = _nostr_accounts(config["nostr_accounts"])

    # Minutes a post counts as current: 10 minutes to 7 days.
    minutes = _number(config.get("nostr_pool_minutes"), float, float("-inf"), float("inf"))
    if minutes is not None:
        validated["nostr_pool_minutes"] = round(max(10, min(10080, minutes)))

    # Posts per account in the pool, 0 for no limit.
    per_account = _number(config.get("nostr_max_per_account"), int, 0, 10)
    if per_account in (0, 1, 2, 3, 5, 10):
        validated["nostr_max_per_account"] = per_account

    if isinstance(config.get("nostr_relays"), list):
        relays = [relay.strip() for relay in config["nostr_relays"] if isinstance(relay, str)]
        validated["nostr_relays"] = list(dict.fromkeys(
            relay for relay in relays
            if relay.lower().startswith(("wss://", "ws://")) and len(relay) <= 200))


def _apply_schedules(config, stored, validated):
    """When updates and meme syncs run."""
    time_of_day = config.get("auto_update_time")
    if isinstance(time_of_day, str) and re.match(r'^([01]\d|2[0-3]):([0-5]\d)$', time_of_day.strip()):
        validated["auto_update_time"] = time_of_day.strip()
    if isinstance(config.get("auto_update_days"), list):
        validated["auto_update_days"] = [day for day in config["auto_update_days"] if day in _WEEKDAYS]

    # Internal fields with no form control, so the payload never carries them.
    # install.sh randomises the schedule per device so that the world's mempapers
    # do not reach the meme host in the same minute, and the marker keeps a later
    # install run from choosing again; a save must not reset either.
    for setting, kind in (("meme_sync_day", str), ("meme_sync_hour", str),
                          ("meme_sync_minute", str), ("meme_sync_schedule_randomised", bool)):
        source = config if setting in config else stored
        if setting in source:
            validated[setting] = kind(source[setting])


def _hash_password(password):
    """The argon2 hash of a new admin password, or None if hashing failed."""
    try:
        from argon2 import PasswordHasher
        hasher = PasswordHasher()
        hashed = hasher.hash(password)
        hasher.verify(hashed, password)
        print("🔒 Admin password updated and hashed securely")
        return hashed
    except Exception as e:
        print(f"⚠️ Failed to hash new password: {e}")
        return None


def _apply_credentials(config, stored, validated):
    """
    The admin password hash and the users.

    A cleartext password is an input, never a stored value, so it is hashed and
    not copied.
    """
    if "admin_password_hash" in config:
        validated["admin_password_hash"] = config["admin_password_hash"]
    elif "admin_password_hash" in stored:
        password = config.get("admin_password")
        password = password.strip() if isinstance(password, str) else ""
        # An empty password means "unchanged", e.g. when only the username
        # was edited; the factory default is never hashed.
        new_hash = _hash_password(password) if password not in ("", "mempaper2025") else None
        validated["admin_password_hash"] = new_hash or stored["admin_password_hash"]
    if "admin_password_hash" in validated:
        validated.pop("admin_password", None)

    # {username: argon2 hash}
    if isinstance(config.get("admin_users"), dict):
        validated["admin_users"] = {
            name: hashed for name, hashed in config["admin_users"].items()
            if isinstance(name, str) and name.strip() and isinstance(hashed, str) and hashed.strip()
        }
    elif isinstance(stored.get("admin_users"), dict):
        validated["admin_users"] = dict(stored["admin_users"])


def _apply_mempool_host(validated):
    """Reduce the mempool host to a usable hostname, and Tor to what it implies."""
    # Users paste whole URLs into the host field; keep only the hostname so
    # build_mempool_api_url() does not end up with a doubled scheme.
    host = normalize_host(validated["mempool_host"])
    if host != validated["mempool_host"]:
        print(f"🌐 Normalized mempool_host to '{host}'")

    # An onion address that a previous release shipped as official and has since
    # replaced. Config files survive updates, so without this an existing
    # install stays pointed at a dead hidden service.
    if host in MEMPOOL_ONION_SUPERSEDED:
        print(f"🧅 Onion address '{host[:16]}…' has been superseded — "
              f"migrating to the current official address.")
        host = MEMPOOL_DEFAULT_ONION

    # Tor on with no host at all — fall back to the official onion rather
    # than leaving an unusable blank. A host that is already set is never
    # replaced: a self-hosted instance may have its own hidden service.
    if validated.get("mempool_use_tor", False) and not host:
        host = MEMPOOL_DEFAULT_ONION
        print("🧅 Tor enabled with no host set — defaulting to the official "
              "mempool onion service.")
    validated["mempool_host"] = host

    # An .onion host cannot be resolved by the OS resolver, so it is only
    # reachable through the SOCKS proxy — the host itself implies Tor.
    if is_onion_host(host) and not validated.get("mempool_use_tor", False):
        validated["mempool_use_tor"] = True
        print("🧅 mempool_host is an .onion address — enabling Tor routing, "
              "since onion names cannot resolve without it.")


_SLOT_DEFAULTS = {
    "mempool_use_https_clearnet": True, "mempool_rest_port_clearnet": 443,
    "mempool_ws_port_clearnet": 443,
    "mempool_rest_port_tor": 80, "mempool_ws_port_tor": 80,
}


def _apply_transport_slots(config, stored, validated):
    """
    Keep scheme and ports per kind of host, and make the live pair current.

    Clearnet and onion hosts each own their scheme and ports permanently. A
    single set of fields plus a snapshot taken on transition would have to infer
    from history whether a submitted port was typed by the user or merely echoed
    back by the form; two slots need no such guess, and switching destroys
    nothing. mempool_use_https / _rest_port / _ws_port remain the live values,
    so every consumer reads them unchanged.

    The slot follows the host, not the transport: Tor is only how the packets
    get there, and it carries either kind. A hidden service is its own public
    key, so the circuit authenticates it and http on 80 is right. Everything
    else keeps https, including over Tor: the exit node terminates the
    connection, so TLS is what stops it reading the traffic.
    """
    host = validated["mempool_host"]
    onion = is_onion_host(host)
    slot = "tor" if onion else "clearnet"
    slot_changed = onion != is_onion_host(stored.get("mempool_host", ""))

    # Internal fields: the form never submits them, so carry them across a save.
    for setting, default in _SLOT_DEFAULTS.items():
        validated[setting] = config.get(setting, stored.get(setting, default))

    # A config that predates the slots hands its ports to the live one. After
    # that an edit belongs to whichever slot is live, except on the save that
    # moves between them, where the form still carries the other slot's numbers.
    adopt = not any(setting in config or setting in stored for setting in _SLOT_DEFAULTS)
    live = ["rest_port", "ws_port"]
    if not onion:  # a hidden service is always http
        live.append("use_https")
    for name in live:
        if adopt or (not slot_changed and f"mempool_{name}" in config):
            validated[f"mempool_{name}_{slot}"] = validated[f"mempool_{name}"]

    # A known onion service dictates its own port: one carried over from a
    # clearnet instance refuses every connection against a service on 80.
    for preset in MEMPOOL_ONION_PRESETS:
        if preset["host"] == host:
            validated["mempool_rest_port_tor"] = validated["mempool_ws_port_tor"] = preset["port"]
            break

    validated["mempool_use_https"] = not onion and bool(validated["mempool_use_https_clearnet"])
    validated["mempool_rest_port"] = validated[f"mempool_rest_port_{slot}"]
    validated["mempool_ws_port"] = validated[f"mempool_ws_port_{slot}"]

    # Transport and scheme are reported separately because they are chosen
    # separately: a clearnet host over Tor is https on 443 through the SOCKS
    # proxy, which reads as a contradiction unless both halves are named.
    tor = bool(validated.get("mempool_use_tor", False))
    if slot_changed or tor != bool(stored.get("mempool_use_tor", False)):
        print(f"🧅 mempool transport: {'Tor' if tor else 'direct'}, "
              f"{'https' if validated['mempool_use_https'] else 'http'} "
              f"on port {validated['mempool_rest_port']}"
              f"{' (hidden service)' if onion else ''}.")
