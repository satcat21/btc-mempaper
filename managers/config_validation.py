"""Configuration validation and normalisation.

Holds the rules that keep a saved config coherent - notably the mempool
transport slots, where clearnet and Tor each own their ports and
mempool_use_tor selects which pair is live.
"""

from typing import Dict, Any
from utils.technical_config import (is_onion_host, normalize_host,
                                    MEMPOOL_DEFAULT_ONION, MEMPOOL_ONION_PRESETS,
                                    MEMPOOL_ONION_SUPERSEDED, DEVICE_DIMENSIONS)


def validate_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate and sanitize configuration settings.
    
    Args:
        config (Dict): Configuration to validate
        
    Returns:
        Dict: Validated configuration
    """
    validated = self.get_default_config()
    
    # Language validation
    valid_languages = ["en", "de", "es", "fr", "it"]
    if config.get("language", "").lower() in valid_languages:
        validated["language"] = config["language"].lower()
    

    # Boolean settings
    bool_settings = [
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
    ]
    for setting in bool_settings:
        if setting in config:
            validated[setting] = bool(config[setting])

    # eink_auto_disabled was dropped: the display's error state is the app's
    # own runtime finding and lives in cache/display_state.json, out of reach
    # of config validation (see services/display_worker.py). Validation starts
    # from the defaults, so the old key falls out of a config on its next save.

    # Special handling for wallet_balance_addresses_with_comments (list of objects)
    if "wallet_balance_addresses_with_comments" in config:
        if isinstance(config["wallet_balance_addresses_with_comments"], list):
            validated_entries = []
            for item in config["wallet_balance_addresses_with_comments"]:
                if isinstance(item, dict):
                    # Validate object structure
                    if "address" in item and isinstance(item["address"], str) and item["address"].strip():
                        entry = {
                            "address": item["address"].strip(),
                            "comment": str(item.get("comment", "")).strip() or "Address",
                            "type": str(item.get("type", "")).strip() or "address"
                        }
                        validated_entries.append(entry)
            validated["wallet_balance_addresses_with_comments"] = validated_entries
        else:
            validated["wallet_balance_addresses_with_comments"] = []

    # Special handling for bitaxe_miner_table (list of objects)
    if "bitaxe_miner_table" in config:
        if isinstance(config["bitaxe_miner_table"], list):
            validated_entries = []
            for item in config["bitaxe_miner_table"]:
                if isinstance(item, dict) and "address" in item:
                    entry = {
                        "address": str(item.get("address", "")).strip(),
                        "comment": str(item.get("comment", "")).strip() or "Bitaxe Miner"
                    }
                    if entry["address"]:  # Only add non-empty addresses
                        validated_entries.append(entry)
            validated["bitaxe_miner_table"] = validated_entries
        else:
            validated["bitaxe_miner_table"] = []

    # Special handling for block_reward_addresses_table (list of objects)
    if "block_reward_addresses_table" in config:
        if isinstance(config["block_reward_addresses_table"], list):
            validated_entries = []
            for item in config["block_reward_addresses_table"]:
                if isinstance(item, dict) and "address" in item:
                    entry = {
                        "address": str(item.get("address", "")).strip(),
                        "comment": str(item.get("comment", "")).strip() or "Block Reward Address"
                    }
                    if entry["address"]:  # Only add non-empty addresses
                        validated_entries.append(entry)
            validated["block_reward_addresses_table"] = validated_entries
        else:
            validated["block_reward_addresses_table"] = []

    # Nostr accounts: any form of key is accepted and stored as an npub, so
    # the list reads the same however each entry was pasted in.
    if "nostr_accounts" in config:
        from lib.nostr_images import parse_pubkey, npub
        accounts, seen = [], set()
        for item in config["nostr_accounts"] if isinstance(config["nostr_accounts"], list) else []:
            if not isinstance(item, dict):
                continue
            pk = parse_pubkey(item.get("npub", ""))
            if pk and pk not in seen:
                seen.add(pk)
                # Only the key: the name comes from the account's own profile.
                # image_only: its posts are shown as the bare image, like a
                # meme, not as a post card; stored only when set.
                account = {"npub": npub(pk)}
                if item.get("image_only") is True:
                    account["image_only"] = True
                accounts.append(account)
        validated["nostr_accounts"] = accounts

    # Minutes a post counts as current: 10 minutes to 7 days.
    if "nostr_pool_minutes" in config:
        try:
            validated["nostr_pool_minutes"] = max(10, min(10080, int(round(float(config["nostr_pool_minutes"])))))
        except (TypeError, ValueError):
            pass

    # Posts per account in the pool, 0 for no limit.
    if "nostr_max_per_account" in config:
        try:
            value = int(config["nostr_max_per_account"])
            if value in (0, 1, 2, 3, 5, 10):
                validated["nostr_max_per_account"] = value
        except (TypeError, ValueError):
            pass

    if config.get("nostr_card_theme") in ("light", "dark"):
        validated["nostr_card_theme"] = config["nostr_card_theme"]

    if "nostr_relays" in config and isinstance(config["nostr_relays"], list):
        validated["nostr_relays"] = list(dict.fromkeys(
            r.strip() for r in config["nostr_relays"]
            if isinstance(r, str) and r.strip().lower().startswith(("wss://", "ws://"))
            and len(r.strip()) <= 200))

    # Currency validation for BTC price
    valid_currencies = ["USD", "EUR", "GBP", "CAD", "CHF", "AUD", "JPY"]
    if config.get("btc_price_currency", "").upper() in valid_currencies:
        validated["btc_price_currency"] = config["btc_price_currency"].upper()
        
    # Currency validation for wallet balance
    if config.get("wallet_balance_currency", "").upper() in valid_currencies:
        validated["wallet_balance_currency"] = config["wallet_balance_currency"].upper()

    # Balance unit validation
    valid_units = ["btc", "sats"]
    if config.get("wallet_balance_unit", "").lower() in valid_units:
        validated["wallet_balance_unit"] = config["wallet_balance_unit"].lower()

    # String settings
    string_settings = [
        "mempool_host",
        "mempool_ws_path",
        "tor_socks_host",
        "mempool_username",
        "mempool_password",
        "omni_device_name",
        "tang_url",
        "tang_thumbprint",
    ]
    for setting in string_settings:
        if setting in config and isinstance(config[setting], str):
            validated[setting] = config[setting].strip()

    # Validate auto_update_time (HH:MM format, 00:00–23:59)
    if "auto_update_time" in config and isinstance(config["auto_update_time"], str):
        import re
        m = re.match(r'^([01]\d|2[0-3]):([0-5]\d)$', config["auto_update_time"].strip())
        if m:
            validated["auto_update_time"] = config["auto_update_time"].strip()

    # Integer settings with validation (including backwards compatibility)
    int_settings = {
        "mempool_rest_port": (1, 65535),
        "mempool_ws_port": (1, 65535),
        "tor_socks_port": (1, 65535),
        "network_outage_tolerance_minutes": (5, 10080),  # 5 min to 1 week
        "display_width": (100, 2000),
        "display_height": (100, 2000),
    }
    # The manual scale's thresholds are fees, so they are floats - blocks clear
    # at fractions of a sat/vB and 0.5 must survive the round trip. Out-of-range
    # or unparseable values are dropped here and fall back per-field in
    # manual_thresholds(), so one bad box cannot take the other four with it.
    # Read once, up here: several blocks below fall back to what is already
    # stored, and the first of them runs well before the password handling that
    # used to be the first reader.
    current_config = self.get_current_config()

    # Wallet monitoring never follows the mempool host to a new server. The
    # settings page turns it off when the host changes, but the page is not the
    # only way in, and the consequence of getting this wrong is a wallet's
    # addresses being queried at a server the user never agreed to - so it is
    # decided here as well, where every save passes.
    #
    # Confirming the instance is private in the same save is what allows
    # monitoring to stay on, which is how the page's own flow works: the user
    # ticks that box, or re-enables monitoring and accepts the warning.
    _new_host = normalize_host(validated.get("mempool_host", ""))
    _old_host = normalize_host(current_config.get("mempool_host", ""))
    if (_new_host and _old_host and _new_host != _old_host
            and not validated.get("mempool_is_private")
            and validated.get("show_wallet_balances_block")):
        validated["show_wallet_balances_block"] = False
        print("🔒 Mempool host changed and is not marked private - "
              "wallet monitoring turned off until it is re-enabled deliberately")

    # Meme-sync schedule: internal fields with no form control, so the payload
    # never carries them and the default-based rebuild above would reset all
    # three on the first save. install.sh randomises them per device precisely
    # so the world's mempapers do not reach the meme host in the same minute -
    # silently restoring Thursday 13:00 everywhere would undo that on the first
    # visit to the config page, and nothing would report it.
    for _k in ("meme_sync_day", "meme_sync_hour", "meme_sync_minute"):
        if _k in config:
            validated[_k] = str(config[_k])
        elif _k in current_config:
            validated[_k] = str(current_config[_k])

    # Same reasoning: the installer records that it has already chosen a
    # schedule for this device, and losing that marker makes a later install
    # run overwrite the schedule it deliberately left alone.
    if "meme_sync_schedule_randomised" in config:
        validated["meme_sync_schedule_randomised"] = bool(config["meme_sync_schedule_randomised"])
    elif "meme_sync_schedule_randomised" in current_config:
        validated["meme_sync_schedule_randomised"] = bool(current_config["meme_sync_schedule_randomised"])

    # A number the form did not post means "unchanged", the same as it does for
    # the passthrough settings below. Without the fallback a save that omitted a
    # numeric field deleted it, and validated starts from get_default_config(),
    # which carries only some of them - so the value did not revert to a default,
    # it disappeared and the code fallback silently took over.
    def _keep_stored(setting):
        if current_config and setting in current_config:
            validated[setting] = current_config[setting]

    for setting in ("fee_manual_blue", "fee_manual_green", "fee_manual_yellow",
                    "fee_manual_orange", "fee_manual_red"):
        if setting not in config:
            _keep_stored(setting)
            continue
        try:
            value = float(config[setting])
        except (TypeError, ValueError):
            _keep_stored(setting)
            continue
        if 0 <= value <= 10000:
            validated[setting] = value
        else:
            _keep_stored(setting)
    for setting, (min_val, max_val) in int_settings.items():
        if setting not in config:
            _keep_stored(setting)
            continue
        try:
            value = int(config[setting])
            if min_val <= value <= max_val:
                validated[setting] = value
            else:
                _keep_stored(setting)
        except (ValueError, TypeError):
            _keep_stored(setting)

    # Auto-populate display dimensions from device when a known device is selected.
    # This runs AFTER manual int_settings so device dimensions always take precedence.
    device_name = validated.get("omni_device_name", "")
    if device_name and device_name in DEVICE_DIMENSIONS:
        _w, _h = DEVICE_DIMENSIONS[device_name]
        _changed = (config.get("display_width"), config.get("display_height")) != (_w, _h)
        validated["display_width"], validated["display_height"] = _w, _h
        # Every save runs this, and the answer is fixed per device, so only a
        # real change is worth reporting.
        if _changed:
            print(f"⚙️ Auto-set display dimensions for {device_name}: {_w}×{_h}")

    # Float settings with validation
    float_settings = {}
    for setting, (min_val, max_val) in float_settings.items():
        if setting in config:
            try:
                value = float(config[setting])
                if min_val <= value <= max_val:
                    validated[setting] = round(value, 2)
            except (ValueError, TypeError):
                pass
    
    # Auto-update days (list of day abbreviations)
    valid_days = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
    if "auto_update_days" in config and isinstance(config["auto_update_days"], list):
        validated["auto_update_days"] = [d for d in config["auto_update_days"] if d in valid_days]

    # Backwards compatibility: old field names to new field names
    field_mappings = {
        "width": "display_width",
        "height": "display_height", 
        "omni_device_name": "omni_device_name"
    }
    for old_name, new_name in field_mappings.items():
        if old_name in config and new_name not in validated:
            if new_name in ["display_width", "display_height"]:
                try:
                    value = int(config[old_name])
                    if 100 <= value <= 2000:
                        validated[new_name] = value
                except (ValueError, TypeError):
                    pass
            else:
                validated[new_name] = config[old_name]
    
    # String settings
    string_settings = [
        "omni_device_name", 
        "font_regular",
        "font_bold"
    ]
    for setting in string_settings:
        if setting in config and isinstance(config[setting], str):
            validated[setting] = config[setting].strip()
    
    # Special handling for secure password system
    # Check if we currently have a hashed password (from stored config)
    has_password_hash = current_config and "admin_password_hash" in current_config
    
    # If admin_password_hash exists in incoming config, preserve it
    if "admin_password_hash" in config:
        validated["admin_password_hash"] = config["admin_password_hash"]
        # Remove default cleartext password when using secure hash
        if "admin_password" in validated:
            del validated["admin_password"]
    
    # If we have an existing password hash, preserve it and handle new password changes
    elif has_password_hash:
        # If incoming config has a new plaintext password, hash it
        if "admin_password" in config and isinstance(config["admin_password"], str):
            new_password = config["admin_password"].strip()
            # Only hash if password is provided and not empty/default
            # Empty string means "don't change password" (e.g., username-only update)
            if new_password and new_password != "mempaper2025":  # Don't hash default password
                # Hash the new password and update
                try:
                    from argon2 import PasswordHasher
                    ph = PasswordHasher()
                    new_hash = ph.hash(new_password)
                    
                    # Verify the hash works correctly
                    ph.verify(new_hash, new_password)
                    validated["admin_password_hash"] = new_hash
                    print(f"🔒 Admin password updated and hashed securely")
                except Exception as e:
                    print(f"⚠️ Failed to hash new password: {e}")
                    # Keep existing hash if hashing fails
                    validated["admin_password_hash"] = current_config["admin_password_hash"]
            else:
                # Keep existing hash if empty password (username-only change)
                validated["admin_password_hash"] = current_config["admin_password_hash"]
        else:
            # No password field in config = preserve existing hash (username-only change)
            validated["admin_password_hash"] = current_config["admin_password_hash"]
        
        # Remove cleartext password when using secure hash
        if "admin_password" in validated:
            del validated["admin_password"]
    
    # A cleartext password is an input, never a stored value: every path that
    # reads one hashes it and calls remove(). Copying it into validated was the
    # one route by which it survived a save, and since the form posts the whole
    # config back, it then survived every save after that.

    # Preserve admin_users dict (multi-user format: {username: argon2_hash})
    if "admin_users" in config and isinstance(config["admin_users"], dict):
        validated["admin_users"] = {
            k: v for k, v in config["admin_users"].items()
            if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
        }
    elif current_config and isinstance(current_config.get("admin_users"), dict):
        validated["admin_users"] = dict(current_config["admin_users"])

    # Single value settings that should be passed through directly
    passthrough_settings = [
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
    ]
    # A field the form did not post means "unchanged", never "delete it".
    # validated starts from get_default_config(), which carries only 9 of the
    # 25 color keys the app actually reads, so an omitted color was not
    # falling back to its default - it vanished from config.json altogether,
    # and the config page and renderer then each showed their own hardcoded
    # default. One save that missed a field made the loss permanent, since the
    # next save had nothing left to post. Falling back to the stored value is
    # the same treatment donation_webhook_token already gets below.
    for setting in passthrough_settings:
        if setting in config:
            validated[setting] = config[setting]
        elif current_config and setting in current_config:
            validated[setting] = current_config[setting]

    # Preserve runtime-generated tokens that are never sent by the web UI.
    # Falls back to the current in-memory value so a web save never erases them.
    if 'donation_webhook_token' not in validated:
        existing = self.config.get('donation_webhook_token', '')
        if existing:
            validated['donation_webhook_token'] = existing
    
    # Gap limit and bootstrap search validation
    gap_limit_bool_settings = [
        "xpub_enable_gap_limit",
        "xpub_enable_bootstrap_search"
    ]
    for setting in gap_limit_bool_settings:
        if setting in config:
            validated[setting] = bool(config[setting])
    
    # Gap limit and bootstrap integer settings with validation
    gap_limit_int_settings = {
        "xpub_gap_limit_last_n": (5, 100),  # 5 to 100 consecutive unused addresses
        "xpub_gap_limit_increment": (1, 50),  # 1 to 50 addresses per increment
        "xpub_bootstrap_max_addresses": (20, 1000),  # 20 to 1000 max bootstrap addresses
        "xpub_bootstrap_increment": (1, 50),  # 1 to 50 addresses per bootstrap increment
        "mempool_max_tracked_addresses": (0, 1000),  # 0 disables push tracking entirely
        "xpub_unused_address_ttl_hours": (0, 720)  # 0 always re-asks; 720 = 30 days
    }
    for setting, (min_val, max_val) in gap_limit_int_settings.items():
        if setting in config:
            try:
                value = int(config[setting])
                if min_val <= value <= max_val:
                    validated[setting] = value
            except (ValueError, TypeError):
                pass

    # Users paste whole URLs into the host field; keep only the hostname so
    # build_mempool_api_url() does not end up with a doubled scheme.
    if "mempool_host" in validated:
        _clean = normalize_host(validated["mempool_host"])
        if _clean != validated["mempool_host"]:
            print(f"🌐 Normalized mempool_host to '{_clean}'")
        validated["mempool_host"] = _clean

    _host = validated.get("mempool_host", "")

    # Migrate an onion address that a previous release shipped as official
    # and has since replaced. Config files are user data and survive
    # updates, so without this an existing install stays pointed at a dead
    # hidden service even though the new address shipped in the update.
    if _host and _host in MEMPOOL_ONION_SUPERSEDED:
        print(f"🧅 Onion address '{_host[:16]}…' has been superseded — "
              f"migrating to the current official address.")
        _host = MEMPOOL_DEFAULT_ONION
        validated["mempool_host"] = _host

    # Tor on with no host at all — fall back to the official onion rather
    # than leaving an unusable blank. A host that is already set is never
    # replaced: a self-hosted instance may have its own hidden service.
    if validated.get("mempool_use_tor", False) and not _host:
        _host = MEMPOOL_DEFAULT_ONION
        validated["mempool_host"] = _host
        print(f"🧅 Tor enabled with no host set — defaulting to the official "
              f"mempool onion service.")

    # An .onion host cannot be resolved by the OS resolver, so it is only
    # reachable through the SOCKS proxy — the host itself implies Tor.
    # Resolved before the transport slots below, which key off the result.
    if is_onion_host(_host) and not validated.get("mempool_use_tor", False):
        validated["mempool_use_tor"] = True
        print("🧅 mempool_host is an .onion address — enabling Tor routing, "
              "since onion names cannot resolve without it.")

    # ── Transport slots ───────────────────────────────────────────────────
    # Clearnet and Tor each own their scheme and ports permanently, and
    # mempool_use_tor selects which pair is live. A single set of fields
    # plus a snapshot taken on transition would have to infer from history
    # whether a submitted port was typed by the user or merely echoed back
    # by the form; two slots need no such guess, and switching destroys
    # nothing. mempool_use_https / _rest_port / _ws_port remain the live
    # values, so every consumer reads them unchanged.
    try:
        _prev_cfg = self.config or {}
    except Exception:
        _prev_cfg = {}

    _tor = bool(validated.get("mempool_use_tor", False))

    # The slot follows the host, not the transport. Scheme and port are
    # properties of what is being reached; Tor is only how the packets get
    # there, and it carries either kind. A hidden service is its own public
    # key, so the circuit authenticates it and http on 80 is right. Everything
    # else keeps https, including over Tor: the exit node terminates the
    # connection, so TLS is what stops it reading the traffic.
    _onion = is_onion_host(_host)
    _slot = "tor" if _onion else "clearnet"

    _slot_defaults = {
        "mempool_use_https_clearnet": True, "mempool_rest_port_clearnet": 443,
        "mempool_ws_port_clearnet": 443,
        "mempool_rest_port_tor": 80, "mempool_ws_port_tor": 80,
    }
    _known = False
    for _k, _d in _slot_defaults.items():
        # Internal fields: the form never submits them, so carry them across
        # a save rather than letting them fall back to defaults.
        if _k in config:
            validated[_k] = config[_k]; _known = True
        elif _k in _prev_cfg:
            validated[_k] = _prev_cfg[_k]; _known = True
        else:
            validated[_k] = _d

    if not _known:
        # Config predates the slots: adopt its ports as the live slot's,
        # leaving the other at its default.
        validated[f"mempool_rest_port_{_slot}"] = validated.get("mempool_rest_port", 443)
        validated[f"mempool_ws_port_{_slot}"] = validated.get("mempool_ws_port", 443)
        if not _onion:
            validated["mempool_use_https_clearnet"] = bool(validated.get("mempool_use_https", True))

    # An edit belongs to whichever slot is live — except on the save that moves
    # between them, where the form still carries the previous slot's numbers.
    # Taking them would write clearnet ports into the Tor slot.
    _slot_changed = _onion != is_onion_host(_prev_cfg.get("mempool_host", ""))
    if not _slot_changed:
        if "mempool_rest_port" in config:
            validated[f"mempool_rest_port_{_slot}"] = validated.get("mempool_rest_port")
        if "mempool_ws_port" in config:
            validated[f"mempool_ws_port_{_slot}"] = validated.get("mempool_ws_port")
        # Only clearnet has a scheme to choose; a hidden service is always http.
        if not _onion and "mempool_use_https" in config:
            validated["mempool_use_https_clearnet"] = bool(validated.get("mempool_use_https"))

    # A known onion service dictates its own port, so the Tor slot is not
    # the user's to set for it: a port carried over from a clearnet instance
    # refuses every connection against a service listening on 80.
    _preset = next((p for p in MEMPOOL_ONION_PRESETS if p["host"] == _host), None)
    if _preset:
        validated["mempool_rest_port_tor"] = _preset["port"]
        validated["mempool_ws_port_tor"] = _preset["port"]

    # Project the live slot onto the fields the rest of the app reads.
    validated["mempool_use_https"] = False if _onion else bool(validated["mempool_use_https_clearnet"])
    validated["mempool_rest_port"] = validated[f"mempool_rest_port_{_slot}"]
    validated["mempool_ws_port"] = validated[f"mempool_ws_port_{_slot}"]

    # Transport and scheme are reported separately because they are now chosen
    # separately: a clearnet host over Tor is https on 443 through the SOCKS
    # proxy, which reads as a contradiction unless both halves are named.
    if (_tor != bool(_prev_cfg.get("mempool_use_tor", False))) or _slot_changed:
        _scheme = 'https' if validated['mempool_use_https'] else 'http'
        print(f"🧅 mempool transport: {'Tor' if _tor else 'direct'}, "
              f"{_scheme} on port {validated['mempool_rest_port']}"
              f"{' (hidden service)' if _onion else ''}.")

    return validated
