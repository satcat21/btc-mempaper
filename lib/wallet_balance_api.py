"""
Wallet Balance API Module

Handles fetching Bitcoin wallet balances from addresses and XPUBs with
deduplication logic to avoid double-counting addresses already included in XPUBs.
Uses local address derivation from XPUB/ZPUB keys for better control.

"""

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from utils.technical_config import (build_mempool_api_url, build_mempool_proxies,
                                    build_isolated_mempool_proxies,
                                    apply_tor_identity, mempool_request_timeout)
from utils.privacy_utils import BitcoinPrivacyMasker
import hashlib
import time
import threading
import random
from concurrent.futures import ThreadPoolExecutor, as_completed


# Log lines show an address or key by its first and last six characters.
_masked = BitcoinPrivacyMasker.mask_address

# The same for every address inside a text, such as the URL in a request error.
_masked_text = BitcoinPrivacyMasker.mask_text


def _last_batch_start(count):
    """Index of the first address in the last derived batch of 20."""
    return max(0, ((count - 1) // 20) * 20)


def _was_used(info):
    """Whether an address has any history, from its usage info."""
    return info.get('was_ever_used', False) or info.get('total_received', 0) > 0


def _count(n, singular, plural=None):
    """'1 address', '2 addresses' - a count with a noun that agrees with it."""
    return f"{n} {singular if n == 1 else plural or f'{singular}s'}"


urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# XPUB Derivation Constants - Technical parameters that rarely need changing
XPUB_GAP_LIMIT = 20                    # Number of consecutive unused addresses to stop derivation
XPUB_ENABLE_BOOTSTRAP_SEARCH = True    # Enable enhanced bootstrap search for used addresses
XPUB_BOOTSTRAP_INCREMENT = 20          # How many addresses to add per bootstrap iteration
# Ceiling for the bootstrap hunt, only reached by a key with no used address
# anywhere - every lookup it makes is one that finds nothing. Raise it in the
# settings to import a wallet whose early addresses were skipped.
XPUB_BOOTSTRAP_MAX_ADDRESSES = 200
XPUB_DERIVATION_INCREMENT = 20         # How many addresses to add per standard iteration

# Bumped whenever a scan's derived address set changes shape, so a device
# holding a list written by an earlier scheme re-derives instead of serving it.
# v2 covers the change chain; a v1 list held receive addresses only and would
# otherwise keep a wallet's balance short by whatever sits in its change.
ADDRESS_CACHE_VERSION = 2

# Prefixes of the extended public keys this code derives from: BIP44 legacy,
# BIP49 wrapped segwit, BIP84 native segwit. Anything else in a wallet entry is
# a plain address. Kept as one tuple because the test is made in several
# places, and a key form missing from one of them is read as an address there -
# which derives nothing and reports the wallet as empty.
EXTENDED_KEY_PREFIXES = ("xpub", "ypub", "zpub")

# How address lookups are paced, by who is answering them.
#
# Every address of a wallet is asked about at one server. Arriving together,
# those lookups tell that server's operator which addresses belong to one
# wallet - the derivation order gives away that they share an extended key,
# and the balances give away the wallet's size. Tor hides whose wallet it is
# and changes nothing about that grouping, because the requests still arrive
# as one burst from one client.
#
# So the pacing follows mempool_is_private, the setting in which the user
# confirms the instance is their own. Confirmed: the only observer is the
# user's own node, so run flat out. Not confirmed, Tor or no Tor: one lookup
# at a time, in random order, with a pause between them, so the set arrives
# as unrelated traffic rather than as a wallet.
PRIVATE_LOOKUP_WORKERS = 10

# A few lookups may be in flight at once on an unconfirmed instance. Each still
# gets a circuit of its own, so to that server they are separate clients, and
# whether they overlap says no more about them than the order would. What it
# buys is time: a circuit build dominates each lookup, and waiting for them one
# after another put a full scan into the tens of minutes.
PUBLIC_LOOKUP_WORKERS = 4

# Stagger between starting one lookup and the next, randomised. An even cadence
# would itself be a pattern, so the gap is drawn fresh each time.
PUBLIC_LOOKUP_DELAY_RANGE = (0.5, 2.0)

# Roughly what one lookup costs in wall time there: either the stagger, or a
# share of the circuit build when the pool is the limit, whichever is slower.
PUBLIC_LOOKUP_COST_SECS = max(
    sum(PUBLIC_LOOKUP_DELAY_RANGE) / 2,
    (sum(PUBLIC_LOOKUP_DELAY_RANGE) / 2 + 3.0) / PUBLIC_LOOKUP_WORKERS,
)

# How long a per-block check may take there. Blocks are ten minutes apart on
# average but frequently much closer, so the check has to finish well inside
# one or it is still running when the next arrives.
PUBLIC_POLL_BUDGET_SECS = 240

from lib.address_derivation import AddressDerivation
from managers.config_observer import get_async_cache_manager
from managers.secure_config_manager import SecureConfigManager
from managers.unified_secure_cache import get_unified_cache
from lib.btc_price_api import BitcoinPriceAPI


# How many addresses a chain opens its gap limit search with. The search grows
# the window from here, so this is only ever a floor on the work.
INITIAL_CHAIN_DERIVATION = 20

# How long a full scan's result is trusted while none of its addresses change.
FULL_SCAN_MAX_AGE_DAYS = 50

# Where the search of one chain stops when bootstrap expansion is off.
STANDARD_SCAN_LIMIT = 500

# Listeners that want to follow a wallet scan while it runs. Registered here
# rather than handed to an instance because ImageRenderer - and with it the
# WalletBalanceAPI it owns - is rebuilt whenever the configuration changes,
# and a listener attached to one instance would stop being called.
_scan_progress_listeners: list = []
_scan_progress_lock = threading.Lock()


def add_scan_progress_listener(callback) -> None:
    """Call callback(event dict) as wallet scans progress."""
    with _scan_progress_lock:
        if callback not in _scan_progress_listeners:
            _scan_progress_listeners.append(callback)


def publish_scan_progress(event: dict) -> None:
    """Hand a scan progress event to every listener."""
    with _scan_progress_lock:
        listeners = list(_scan_progress_listeners)
    for callback in listeners:
        try:
            callback(event)
        except Exception as e:
            print(f"⚠️ Scan progress listener failed: {e}")


def _unused_address_info(address: str) -> dict:
    """Usage info of an address with no history."""
    return {
        'address': address,
        'current_balance': 0,
        'total_received': 0,
        'total_spent': 0,
        'tx_count': 0,
        'was_ever_used': False,
        'is_spent_address': False,
    }


def _net_sats(stats: dict | None) -> int:
    """Funded minus spent, in satoshis, from one mempool.space stats block."""
    if not stats:
        return 0
    return stats.get('funded_txo_sum', 0) - stats.get('spent_txo_sum', 0)


class BalanceFetchError(Exception):
    """An address balance could not be fetched: unknown, not 0 BTC."""


class WalletBalanceAPI:
    # Class-level lock and tracking for gap limit detection (shared across all instances)
    _gap_limit_lock = threading.Lock()
    _active_gap_limit_detection = set()
    # One balance calculation per xpub at a time, across all instances: every
    # ImageRenderer has its own WalletBalanceAPI, so two overlapping wallet
    # scans otherwise each ran the same full rescan.
    _xpub_balance_locks = {}
    _xpub_balance_locks_guard = threading.Lock()

    @classmethod
    def _xpub_balance_lock(cls, xpub: str) -> threading.Lock:
        with cls._xpub_balance_locks_guard:
            return cls._xpub_balance_locks.setdefault(xpub, threading.Lock())

    def get_batch_address_usage_info(self, addresses: list[str]) -> list[dict]:
        """Usage info for each address, in the order asked for.

        These requests name the same addresses as a balance lookup does, so
        against an instance that is not the user's own they go one at a time,
        spaced apart and each on its own circuit: a burst would group them as
        one wallet. The user's own instance is told everything anyway, so there
        many run at once. A gap limit scan spends nearly all its time here.
        """
        results = [self._remembered_as_unused(address) for address in addresses]
        to_ask = [i for i, known in enumerate(results) if known is None]
        ask = self._ask_usage_in_parallel if self._instance_is_private() else self._ask_usage_paced
        # Recorded here, so that only one thread writes the usage memory.
        for i, info in zip(to_ask, ask([addresses[i] for i in to_ask])):
            self._remember_usage(addresses[i], info)
            results[i] = info

        if skipped := len(addresses) - len(to_ask):
            print(f"   💤 {_count(skipped, 'address', 'addresses')} already known "
                  f"to have no history - not asked again")
        return results

    def _ask_usage_in_parallel(self, addresses):
        if not addresses:
            return
        with ThreadPoolExecutor(max_workers=min(len(addresses), PRIVATE_LOOKUP_WORKERS)) as pool:
            yield from pool.map(self.get_address_usage_info, addresses)

    def _ask_usage_paced(self, addresses):
        for n, address in enumerate(addresses):
            if n:
                time.sleep(self._lookup_pause())
            yield self.get_address_usage_info(address, proxies=self._isolated_proxies())

    def _isolated_proxies(self):
        """A fresh SOCKS identity, so that a lookup leaves by a circuit of its
        own. None without Tor."""
        return build_isolated_mempool_proxies(self.config) if self.mempool_proxies else None

    def _remembered_as_unused(self, address: str) -> dict | None:
        """A stand-in result for an address known to have no history, or None.

        Only ever returned for an address with no history whatsoever. One that
        has been used is never answered from here, because its balance can
        change and the answer would go stale.
        """
        if (seen := self._unused_seen_at.get(address)) is None:
            return None
        if time.time() - seen > self.address_ignore_interval_hours * 3600:
            self._unused_seen_at.pop(address, None)
            return None
        return _unused_address_info(address)

    def _remember_usage(self, address: str, info: dict) -> None:
        """Note an address as having no history, or forget that it had none."""
        # A failed lookup says nothing either way.
        if info.get('lookup_failed'):
            return
        never_used = (not info.get('was_ever_used')
                      and not info.get('tx_count')
                      and not info.get('total_received'))
        if never_used:
            self._unused_seen_at[address] = time.time()
        else:
            self._unused_seen_at.pop(address, None)
    """API client for Bitcoin wallet balance monitoring with deduplication and address caching."""

    def __init__(self, config: dict | None = None):
        """
        Initialize Wallet Balance API client.

        Args:
            config: Application configuration dictionary
        """
        self.config = config or {}
        # Shared with the price block when an ImageRenderer owns this client, so
        # that one cached response serves both.
        self.price_api = BitcoinPriceAPI(self.config)
        # -1 = nothing logged yet, so the first result always reports.
        self._last_logged_entry_count = -1

        self.secure_config_manager = SecureConfigManager()

        mempool_host = self.config.get("mempool_host", "127.0.0.1")
        mempool_port = self.config.get("mempool_rest_port", 443)
        mempool_use_https = self.config.get("mempool_use_https", False)
        self.mempool_verify_ssl = self.config.get("mempool_verify_ssl", True)

        self.base_url = build_mempool_api_url(mempool_host, mempool_port, mempool_use_https)

        # Tor routing for the mempool host, if enabled. This is the client that
        # queries derived addresses, so it is the one that matters most for privacy.
        self.mempool_proxies = build_mempool_proxies(self.config)

        self.session = requests.Session()
        self.session.headers['User-Agent'] = 'python-requests'
        # Set once on the session so every address lookup inherits it.
        if self.mempool_proxies:
            self.session.proxies.update(self.mempool_proxies)
        retry_strategy = Retry(
            total=3,  # Increase retries to handle transient failures
            backoff_factor=1,  # Increase backoff
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS"]
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

        self.address_derivation = AddressDerivation()

        # Add lock to prevent concurrent balance fetching
        self._fetch_lock = threading.Lock()

        # Add block-height tracking to prevent scanning same block multiple times
        self._last_scanned_block = None

        self._balance_cache = {}
        self._balance_cache_timeout = 60  # Cache balance for 60 seconds by default

        # Gap limit detection, from the user's settings. The stopping rule is
        # the gap limit: a scan ends once that many consecutive addresses have
        # no balance and never had one. Bootstrap expansion only overrides it
        # while no used address has been seen at all, which is how a wallet
        # whose first addresses were skipped still gets found.
        self.enable_gap_limit = bool(self.config.get('xpub_enable_gap_limit', True))
        self.gap_limit = int(self.config.get('xpub_gap_limit_last_n', XPUB_GAP_LIMIT))
        self.derivation_increment = int(self.config.get('xpub_gap_limit_increment',
                                                        XPUB_DERIVATION_INCREMENT))
        # How long an address that has never been used may be taken as still
        # unused without asking again. The gap limit re-probes the same run of
        # empty addresses on every scan, and an address with no history has
        # nothing to report until someone pays it - so re-asking mostly spends
        # requests, and on an instance that is not the user's own it also
        # re-states which addresses are being watched. A first payment to one
        # is still seen: the monitoring pass checks balances every block, and
        # this only shortens the usage probe the gap limit makes.
        self.address_ignore_interval_hours = float(
            self.config.get('xpub_unused_address_ttl_hours', 72))
        # address -> when it was last confirmed to have no history at all.
        self._unused_seen_at: dict[str, float] = {}

        self.enable_bootstrap_search = bool(self.config.get('xpub_enable_bootstrap_search',
                                                            XPUB_ENABLE_BOOTSTRAP_SEARCH))
        self.bootstrap_increment = int(self.config.get('xpub_bootstrap_increment',
                                                       XPUB_BOOTSTRAP_INCREMENT))
        self.bootstrap_max_addresses = int(self.config.get('xpub_bootstrap_max_addresses',
                                                           XPUB_BOOTSTRAP_MAX_ADDRESSES))

        # Shared by the whole process, as this client is rebuilt with every config change.
        self.unified_cache = get_unified_cache()
        self.async_cache_manager = get_async_cache_manager()
        self._progress_peaks: dict[str, float] = {}  # key -> highest balance reported in its scan

    def _convert_to_fiat(self, btc_amount, fiat_currency):
        """
        Value of a BTC amount at the current price.

        Args:
            btc_amount (float): Amount in BTC
            fiat_currency (str): Fiat currency code (e.g., 'USD', 'EUR')
        Returns:
            float: Fiat value, or None when no price is available
        """
        price_data = self.price_api.fetch_btc_price(override_currency=fiat_currency) or {}
        price = price_data.get('price_in_selected_currency')
        if price_data.get('error') or not price:
            print(f"❌ No {fiat_currency} price for the wallet: {price_data.get('error', 'empty price data')}")
            return None
        return btc_amount * price

    def get_watched_addresses(self) -> list[str]:
        """
        Every address worth following for this configuration.

        The plain addresses as configured, plus the monitoring set each key's
        last scan settled on. Read from cache only: working it out properly
        means deriving and scanning, and this is called to set up a
        subscription, not to produce a balance.
        """
        watched = []
        try:
            _, user_addresses, user_xpubs = self._parse_wallet_entries()
        except Exception as e:
            print(f"⚠️ Could not read wallet entries: {e}")
            return []

        watched.extend(a for a in user_addresses if isinstance(a, str))
        for xpub in user_xpubs:
            cache_data = self._load_optimized_balance_cache(xpub) or {}
            watched.extend(cache_data.get('monitoring_addresses') or [])

        # Order preserved, duplicates dropped: a key and a plain address can
        # name the same output.
        return list(dict.fromkeys(a for a in watched if a))

    def _poll_slice(self, monitoring_addresses: list[str], funded: list[str],
                    cursor: int) -> tuple[list[str], int]:
        """
        The addresses to check this block, and where to resume next time.

        On the user's own instance every address is checked every block. On
        anybody else's each check is spaced and takes a circuit of its own, so
        checking them all would still be running when the next block arrived.
        Instead the funded addresses are checked every time - they are few, and
        they are where a spend shows - and the rest take turns, so the whole
        set is covered over several blocks and nothing goes unwatched for long.
        """
        if self._instance_is_private() or not monitoring_addresses:
            return list(monitoring_addresses), 0

        budget = max(1, int(PUBLIC_POLL_BUDGET_SECS / PUBLIC_LOOKUP_COST_SECS))
        has_funds = set(funded)
        funded_set = [a for a in monitoring_addresses if a in has_funds]
        rest = [a for a in monitoring_addresses if a not in has_funds]

        room = max(1, budget - len(funded_set))
        if not rest:
            return funded_set[:budget], 0

        cursor %= len(rest)
        take = min(room, len(rest))
        # Wrap around the end so the rotation is continuous.
        slice_ = [rest[(cursor + i) % len(rest)] for i in range(take)]
        next_cursor = (cursor + take) % len(rest)

        blocks_for_full_sweep = max(1, -(-len(rest) // take))
        print(f"🔒 [PRIVACY] Checking {_count(len(funded_set), 'funded address', 'funded addresses')} "
              f"plus {take} of {len(rest)} others this block "
              f"(full sweep every {blocks_for_full_sweep} blocks)")
        return funded_set + slice_, next_cursor

    def _report_scan_progress(self, key: str, balance: float, scanned: int,
                              found: int, done: bool, total: int | None = None) -> None:
        """
        Announce how far a wallet scan has got.

        A scan can run for minutes, and until it ends the figure on screen is
        not the wallet's balance but whatever has been counted so far. The
        settings page uses these to keep a row marked as still scanning and to
        let the number climb as funded addresses turn up, so a freshly added
        key does not just sit at 0.00000000 looking finished and wrong.
        """
        balance = round(balance, 8)
        # A scan settles a key's gap limit first and totals its balances
        # second, and each phase counts up from nothing of its own, so the raw
        # running figure drops back when the second begins. On screen it only
        # ever climbs, for the whole of a scan. The closing event is the one
        # that carries the balance as fact and is reported exactly as it is: a
        # wallet that has spent reports less than it held before, and must.
        peaks = self._progress_peaks
        if done:
            peaks.pop(key, None)
        else:
            balance = max(balance, peaks.get(key, 0.0))
            peaks[key] = balance
        publish_scan_progress({
            'key': key,
            'balance_btc': balance,
            'scanned': scanned,
            'total': total,
            'found': found,
            'done': done,
        })

    def _instance_is_private(self) -> bool:
        """
        True when the user has confirmed the mempool instance is their own.

        The setting defaults to false and the settings page clears it whenever
        the host changes, so anything unconfirmed counts as somebody else's
        server - including a public instance reached over Tor.
        """
        return bool(self.config.get('mempool_is_private', False))

    def _lookup_pause(self) -> float:
        """Seconds to wait before the next address lookup."""
        if self._instance_is_private():
            return 0.0
        return random.uniform(*PUBLIC_LOOKUP_DELAY_RANGE)

    def _iter_address_balances(self, addresses, strict: bool = True):
        """
        Yield (address, balance) for each address, balance None if unknown.

        On the user's own instance the lookups run in parallel. On anybody
        else's they go one at a time in random order with a pause between, so
        that the wallet's addresses do not arrive there as one recognisable
        group. Callers that stop early make fewer lookups either way, which is
        why this is a generator.
        """
        addresses = list(addresses)
        if not addresses:
            return

        def fetch(address, proxies=None):
            try:
                return address, self.get_address_balance(address, strict=strict,
                                                         proxies=proxies)
            except BalanceFetchError:
                return address, None
            except Exception as e:
                print(f"⚠️ [BALANCE] Error fetching balance for {_masked(address)}: {_masked_text(str(e))}")
                return address, None

        if self._instance_is_private():
            with ThreadPoolExecutor(max_workers=min(len(addresses), PRIVATE_LOOKUP_WORKERS)) as pool:
                for future in as_completed([pool.submit(fetch, addr) for addr in addresses]):
                    yield future.result()
            return

        # Random order so that the sequence of lookups does not retrace the
        # derivation order and label the addresses as one wallet's.
        shuffled = random.sample(addresses, len(addresses))
        self._log_pacing(len(shuffled))
        with ThreadPoolExecutor(max_workers=min(len(shuffled), PUBLIC_LOOKUP_WORKERS)) as pool:
            futures = []
            for i, address in enumerate(shuffled):
                if i:
                    time.sleep(self._lookup_pause())
                futures.append(pool.submit(fetch, address, self._isolated_proxies()))
            for future in as_completed(futures):
                yield future.result()

    def _log_pacing(self, lookups):
        low, high = PUBLIC_LOOKUP_DELAY_RANGE
        how = "own circuit each" if self.mempool_proxies else "shared source address - Tor is off"
        print(f"🔒 [PRIVACY] Pacing {_count(lookups, 'lookup', 'lookups')} "
              f"over an unconfirmed instance ({low:.1f}-{high:.1f}s apart, "
              f"{PUBLIC_LOOKUP_WORKERS} at a time, random order, {how})")
        if not self.mempool_proxies:
            print("   ⚠️ Without Tor these lookups share one address, so the server "
                  "can still read them as one wallet. Use Tor, or your own instance.")

    def _first_batch_of_each_chain(self, xpub: str, address_list: list[str],
                                   batch: int = 20) -> list[str]:
        """
        The lowest-indexed addresses of both chains, for a wallet with no
        funds to watch yet.

        Slicing the head off the scanned list instead would take receive
        addresses only, because the two chains are stored one after the
        other - leaving a first payment into the change chain unnoticed
        until the next full scan.
        """
        known = set(address_list)
        heads = []
        try:
            for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
                heads += [addr for addr, _ in
                          self.address_derivation.derive_addresses(xpub, batch, chain=chain)
                          if addr in known]
        except Exception as e:
            print(f"⚠️ Could not pick a monitoring batch for {_masked(xpub)}: {e}")
        return heads or list(address_list[:batch])

    def _derive_both_chains(self, xpub: str, count: int) -> list[tuple[str, int]]:
        """
        Derive count addresses from each chain, receive chain first.

        The index in each returned tuple is the address's position in this
        list, not its derivation index, so that the two chains do not hand
        back colliding indices to callers that only need an ordering.
        """
        addresses = []
        for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
            addresses += [addr for addr, _ in
                          self.address_derivation.derive_addresses(xpub, count, chain=chain)]
        return [(addr, i) for i, addr in enumerate(addresses)]

    def _address_cache_key(self, xpub: str) -> str:
        """Cache key for an xpub's full derived address list."""
        return f"{xpub}:addresses:v{ADDRESS_CACHE_VERSION}"

    def _get_cached_address_list(self, xpub: str) -> list[str] | None:
        """An xpub's cached address list in derivation order, or None."""
        key = self._address_cache_key(xpub)
        for attempt in range(2):
            if cached := self.async_cache_manager.get_addresses(key):
                return list(cached)
            # Another process may have written it since this copy was loaded.
            if attempt == 0:
                self.async_cache_manager.reload()
        return None

    def _store_cached_address_list(self, xpub: str, addresses: list[str]) -> None:
        """Remember an xpub's derived address list, in derivation order."""
        key = self._address_cache_key(xpub)
        self.async_cache_manager.cache_addresses(key, list(addresses))
        self._prune_superseded_address_lists(xpub, key)

    def _prune_superseded_address_lists(self, xpub: str, keep_key: str) -> None:
        """
        Drop an xpub's address lists from earlier derivation schemes.

        Nothing reads them once the current list exists, and they are derived
        addresses, so leaving them behind keeps a record of the wallet that
        serves no purpose.
        """
        if dropped := self.async_cache_manager.drop_superseded(f"{xpub}:", keep_key):
            print(f"🗑️ Dropped {_count(dropped, 'superseded address list', 'superseded address lists')} for {_masked(xpub)}")

    def _invalidate_cached_addresses(self, xpub: str) -> None:
        """Drop every cached address list for an xpub, this version's and older."""
        # Substring match, so one call covers the versioned key and any
        # list left behind by an earlier derivation scheme.
        self.async_cache_manager.invalidate_cache(f"{xpub}:")

    def clear_caches(self) -> list[str]:
        """Forget every balance and derived address, stored and in memory.

        Returns the names of the stored sections that were cleared.
        """
        self._balance_cache = {}
        self.async_cache_manager.invalidate_cache()
        sections = ['wallet_balance_cache', 'optimized_balance_cache']
        for section in sections:
            self.unified_cache.clear_cache(section)
        return sections

    def scan_in_progress(self) -> bool:
        """True while a balance fetch is running."""
        return self._fetch_lock.locked()

    def force_rescan(self) -> int:
        """
        Drop everything that lets a scan answer from memory, and report how
        many extended keys were cleared.

        Three separate mechanisms keep a scan from asking the network again,
        and clearing only some of them leaves a control that cannot change the
        figure it is meant to correct:

        The cached address lists, which also fix the watched range - a payment
        to an address past the end of the current window is invisible until gap
        limit detection runs again, and it only runs when no list is cached.

        The unused-address TTL, which holds an address that has never been
        funded as still unused for hours.

        The per-block guard, which treats a second scan within one block as a
        duplicate - which is exactly what a re-scan is.
        """
        _, _, user_xpubs = self._parse_wallet_entries()
        for xpub in user_xpubs:
            self._invalidate_cached_addresses(xpub)
        self._unused_seen_at.clear()
        self._last_scanned_block = None
        print(f"🔄 Forced re-scan: cleared {_count(len(user_xpubs), 'extended key')}, "
              f"the unused-address memory and the per-block guard")
        return len(user_xpubs)

    def _addresses_in_derivation_order(self, xpub: str, addresses) -> list[str]:
        """
        The given addresses of an xpub, sorted by derivation index.

        get_xpub_addresses returns a set, so slicing it directly (such as
        "the first 20") picks arbitrary addresses: an empty wallet whose
        bootstrap search derived 1000 addresses then monitored 20 random
        ones and missed the deposit to index 2.
        """
        wanted = set(addresses)
        cached = self._get_cached_address_list(xpub)
        # Stored in derivation order already: receive chain, then change chain.
        if cached and set(cached) == wanted:
            return cached
        try:
            # Cover each chain to the full count rather than assuming the scan
            # split it evenly between them: a wallet that has never spent has
            # a long receive chain and a change chain 20 addresses deep, and
            # guessing the split wrong leaves the set unordered.
            ordered = []
            for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
                derived = self.address_derivation.derive_addresses(xpub, len(wanted), chain=chain)
                ordered += [addr for addr, idx in sorted(derived, key=lambda x: x[1])
                            if addr in wanted]
            if set(ordered) == wanted:
                return ordered
        except Exception as e:
            print(f"⚠️ Could not order addresses for {_masked(xpub)}: {e}")
        return list(addresses)

    def _get_optimized_balance_cache_key(self, xpub: str) -> str:
        """Generate cache key for optimized balance monitoring."""
        return f"optimized_balance:{hashlib.sha256(xpub.encode()).hexdigest()[:16]}"

    def _load_optimized_balance_cache(self, xpub: str) -> dict | None:
        """Load optimized balance monitoring cache."""
        return self.unified_cache.get_cache("optimized_balance_cache").get(
            self._get_optimized_balance_cache_key(xpub))

    def _save_optimized_balance_cache(self, xpub: str, cache_data: dict) -> bool:
        """Save optimized balance monitoring cache."""
        try:
            self.unified_cache.update_cache(
                "optimized_balance_cache", {self._get_optimized_balance_cache_key(xpub): cache_data})
            return True
        except Exception as e:
            print(f"⚠️ Failed to save optimized balance cache: {e}")
            return False

    def forget_optimized_balances(self, xpubs) -> bool:
        """Drop the monitoring state of keys no longer watched. Returns
        whether there was any."""
        cache = self.unified_cache.get_cache("optimized_balance_cache")
        if stale := {self._get_optimized_balance_cache_key(x) for x in xpubs} & cache.keys():
            self.unified_cache.set_cache("optimized_balance_cache",
                                         {k: v for k, v in cache.items() if k not in stale})
        return bool(stale)

    def get_optimized_xpub_balance(self, xpub: str, startup_mode: bool = False) -> float:
        """
        get_optimized_xpub_balance, one xpub at a time. A caller that waits on
        another's rescan then finds the cache it wrote and returns from it.
        """
        with self._xpub_balance_lock(xpub):
            return self._get_optimized_xpub_balance(xpub, startup_mode)

    def _get_optimized_xpub_balance(self, xpub: str, startup_mode: bool = False) -> float:
        """
        Get XPUB balance using optimized monitoring strategy:
        - A full scan is kept for FULL_SCAN_MAX_AGE_DAYS
        - Until then only the monitored addresses are checked
        - A changed balance on one of them triggers a full rescan

        Args:
            xpub: Extended public key (xpub/zpub)
            startup_mode: If True, use cached data only

        Returns:
            Balance in BTC
        """
        try:
            cache = self._load_optimized_balance_cache(xpub)
            outdated = False
            if cache and time.time() - cache.get('last_full_scan', 0) < FULL_SCAN_MAX_AGE_DAYS * 86400:
                outdated = self._scan_covers_more_addresses(xpub, cache)
                balance = None if outdated else self._balance_without_full_scan(xpub, cache, startup_mode)
                if balance is not None:
                    return balance

            if startup_mode and not outdated:
                print(f"🚀 [STARTUP] No cached balance available for {_masked(xpub)} - returning 0 to avoid blocking startup")
                return 0.0
            return self._full_balance_scan(xpub, cache)

        except Exception as e:
            print(f"⚠️ Error in optimized balance calculation: {e}")
            return self.get_xpub_balance(xpub, startup_mode)

    def _scan_covers_more_addresses(self, xpub: str, cache: dict) -> bool:
        """Whether the address list has moved on since the balance was summed.

        A longer list means the balance predates addresses the scan now covers.
        A balance of 0 BTC over any other range is stale too: an empty wallet's
        bootstrap search derives far more addresses than the scan that follows
        its first deposit.
        """
        scanned = len(self._get_cached_address_list(xpub) or ())
        summed = cache.get('final_address_count', 0)
        if not scanned:
            return False
        if scanned > summed or (cache.get('total_balance', 0.0) == 0.0 and scanned != summed):
            print(f"⚙️ [BALANCE] Gap limit now covers {_count(scanned, 'address', 'addresses')}, "
                  f"balance cache {summed} - full rescan needed")
            return True
        return False

    def _balance_without_full_scan(self, xpub: str, cache: dict, startup_mode: bool) -> float | None:
        """The cached balance if it still holds, or None when a full scan is due."""
        total = cache.get('total_balance', 0.0)
        if startup_mode and total > 0.0:
            print(f"🚀 [STARTUP] Using cached balance for {_masked(xpub)}: {total:.8f} BTC")
            return total

        if not (monitored := cache.get('monitoring_addresses', [])):
            return None
        known = cache.get('address_balances', {})
        to_check, next_cursor = self._poll_slice(
            monitored,
            [a for a, b in known.items() if b and b > 0],
            int(cache.get('monitor_cursor', 0) or 0))
        seen = {}
        for address, balance in self._iter_address_balances(to_check, strict=True):
            if balance is None:
                # Unreachable is not 0 BTC: keep the cached total and check
                # again on the next scan.
                print(f"⚠️ [EXTENDED] Could not check monitored addresses - keeping cached balance {total:.8f} BTC")
                return total
            seen[address] = balance
            before = known.get(address, 0.0)
            if abs(balance - before) > 0.00000001:  # 1 satoshi precision
                print(f"⚙️ [EXTENDED] Balance change detected on {_masked(address)}: {before:.8f} → {balance:.8f} BTC")
                self._prepare_rescan(xpub, cache, address)
                return None

        # Remember what the rotation has covered, and the balances it saw, so
        # the next block carries on from here.
        if next_cursor != cache.get('monitor_cursor'):
            cache['monitor_cursor'] = next_cursor
            cache['address_balances'] = {**known, **seen}
            self._save_optimized_balance_cache(xpub, cache)
        days_left = FULL_SCAN_MAX_AGE_DAYS - (time.time() - cache['last_full_scan']) / 86400
        print(f"✅ [EXTENDED] Cached balance valid: {total:.8f} BTC (expires in {days_left:.1f} days)")
        return total

    def _prepare_rescan(self, xpub: str, cache: dict, changed_address: str) -> None:
        """Drop what would make a rescan miss the addresses after the changed one."""
        # The address paid may be one remembered as unused, and answering from
        # that memory would end the gap limit scan too early.
        self._unused_seen_at.clear()
        monitored = cache['monitoring_addresses']
        index = monitored.index(changed_address) if changed_address in monitored else 0
        if index >= _last_batch_start(cache.get('final_address_count', len(monitored))):
            print(f"🚀 [EXPANSION] Transaction in last batch (index ~{index}) - extending the address range")
            # Without the address list, the rescan derives an extended range.
            self._invalidate_cached_addresses(xpub)
        print("⚙️ [EXTENDED] Balance change detected - triggering full rescan")

    def _full_balance_scan(self, xpub: str, previous: dict | None) -> float:
        """Ask for the balance of every address of a key, and cache the result."""
        started = time.time()
        if not (addresses := self.get_xpub_addresses(xpub, startup_mode=False)):
            print(f"⚠️ No addresses derived for {_masked(xpub)}")
            return 0.0

        print(f"🚀 [BALANCE] Scanning {_count(len(addresses), 'address', 'addresses')} for XPUB balance calculation...")
        balances, funded, scanned = {}, [], 0
        total = 0.0

        def report(balance, done=False):
            self._report_scan_progress(xpub, balance, scanned, len(funded), done,
                                       total=len(addresses))

        report(0.0)
        for address, balance in self._iter_address_balances(addresses, strict=True):
            scanned += 1
            if balance is None:
                continue
            balances[address] = balance
            if balance > 0:
                print(f"💰 [BALANCE] Found balance: {_masked(address)} = {balance:.8f} BTC")
                funded.append(address)
                total += balance
            # Every find moves the figure, so every find is reported. Otherwise
            # often enough that the row shows progress.
            if balance > 0 or scanned % 10 == 0:
                report(total)

        if failed := scanned - len(balances):
            # A partial sum would be cached as the balance for weeks. Cache
            # nothing and let the next scan try again.
            print(f"⚠️ [BALANCE] {_count(failed, 'address', 'addresses')} could not be checked - balance cache left unchanged, retrying next scan")
            known = previous.get('total_balance') if previous else None
            result = total if known is None else known
            report(result, done=True)
            return result

        self._save_optimized_balance_cache(xpub, {
            'last_full_scan': started,
            'total_balance': total,
            'monitoring_addresses': self._addresses_to_monitor(xpub, addresses, balances),
            'monitor_cursor': 0,
            'address_balances': balances,
            'final_address_count': len(addresses),
        })
        # The gap limit has been satisfied, so this figure is the wallet's
        # balance rather than a running total: the page can stop waiting.
        report(total, done=True)
        print(f"✅ [BALANCE] {_masked(xpub)}: {total:.8f} BTC on {len(funded)} of "
              f"{_count(len(addresses), 'address', 'addresses')}")
        return total

    def _addresses_to_monitor(self, xpub: str, addresses: list[str], balances: dict) -> list[str]:
        """The addresses to check between full scans.

        For a funded wallet that is every derived address, whatever its history.
        One used before and empty now can be paid again - a payer reusing an old
        invoice, or the owner handing the same address out twice - and this watch
        is the only thing that would notice.
        """
        ordered = self._addresses_in_derivation_order(xpub, addresses)
        if funded := sum(balances.get(a, 0.0) > 0 for a in ordered):
            print(f"📍 Monitoring {_count(len(ordered), 'address', 'addresses')}, {funded} funded")
            return list(ordered)
        # Nothing funded to follow: watch where a first payment would land
        # instead of every address the bootstrap search covered.
        heads = self._first_batch_of_each_chain(xpub, ordered)
        print(f"📍 No funded addresses - monitoring {_count(len(heads), 'address', 'addresses')} from the head of each chain")
        return heads

    def detect_address_conflicts(self, wallet_entries: list[str]) -> dict[str, str | list] | None:
        """
        Detect conflicts between manually added addresses and XPUB/ZPUB derived addresses.

        Args:
            wallet_entries: List of wallet entries (addresses, xpubs, zpubs)

        Returns:
            Dict with conflict details if conflicts exist, None if no conflicts
        """
        xpubs = [entry for entry in wallet_entries if entry.lower().startswith(EXTENDED_KEY_PREFIXES)]
        addresses = [entry for entry in wallet_entries if entry not in xpubs]
        if not xpubs or not addresses:
            return None

        conflicts = []
        for xpub in xpubs:
            try:
                conflicts += self._conflicts_with_xpub(xpub, addresses)
            except Exception as e:
                print(f"⚠️ Error checking conflicts for {_masked(xpub)}: {e}")
        if not conflicts:
            return None
        return {
            "has_conflicts": True,
            "conflicts": conflicts,
            "total_conflicts": len(conflicts),
            "error_message": self._format_conflict_error(conflicts)
        }

    def _conflicts_with_xpub(self, xpub: str, addresses: list[str]) -> list[dict]:
        """The addresses that an extended key derives as well."""
        derived = self.get_xpub_addresses(xpub)
        if not (duplicates := [address for address in addresses if address in derived]):
            return []
        # Both chains: a manually added address can just as easily be one of
        # the wallet's change addresses.
        index_of = {}
        for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
            for address, index in self.address_derivation.derive_addresses(xpub, 20, chain=chain):
                index_of.setdefault(address, index)
        kind = 'zpub' if xpub.lower().startswith('zpub') else 'xpub'
        return [{"address": address, "xpub": xpub, "xpub_short": f"{kind}...{xpub[-8:]}",
                 "derivation_index": index_of.get(address)} for address in duplicates]

    def _format_conflict_error(self, conflicts: list[dict]) -> str:
        """
        Format a user-friendly error message for address conflicts.

        Args:
            conflicts: List of conflict dictionaries

        Returns:
            Formatted error message
        """
        if len(conflicts) == 1:
            conflict = conflicts[0]
            index_info = f" (derivation index {conflict['derivation_index']})" if conflict['derivation_index'] is not None else ""
            return (f"Address conflict detected: '{conflict['address']}' is manually added but also "
                   f"derived from {conflict['xpub_short']}{index_info}. "
                   f"Please remove either the manual address or the XPUB/ZPUB to avoid double-counting.")
        conflict_list = []
        for conflict in conflicts:
            index_info = f" (index {conflict['derivation_index']})" if conflict['derivation_index'] is not None else ""
            conflict_list.append(f"• '{conflict['address']}' from {conflict['xpub_short']}{index_info}")

        conflicts_text = "\n".join(conflict_list)
        return (f"Multiple address conflicts detected:\n{conflicts_text}\n\n"
               f"These {len(conflicts)} addresses are both manually added and derived from XPUB/ZPUB keys. "
               f"Please remove duplicates to avoid double-counting balances.")

    def get_xpub_addresses(self, xpub: str, startup_mode: bool = False) -> set[str]:
        """
        Derive addresses from both chains of an XPUB/YPUB/ZPUB, with caching
        and gap limit detection.

        Args:
            xpub: Extended public key (xpub/ypub/zpub)
            startup_mode: If True, use cached data only and skip expensive gap limit detection

        Returns:
            Set of addresses derived from the XPUB/ZPUB
        """
        try:
            # In startup mode, skip gap limit detection and use cached data only
            if startup_mode:
                print(f"🚀 [STARTUP] Checking cached addresses for {_masked(xpub)} (gap limit detection disabled)")

                if cached_addresses := self._get_cached_address_list(xpub):
                    print(f"🚀 [STARTUP] Using cached gap limit result ({_count(len(cached_addresses), 'address', 'addresses')})")
                    return set(cached_addresses)

                print(f"⚠️ [STARTUP] No cached addresses found for {_masked(xpub)} - will use minimal derivation")
                return {addr for addr, _ in self._derive_both_chains(xpub, 5)}

            # Use gap limit detection if enabled (bypasses cache for dynamic derivation)
            if self.enable_gap_limit:
                return self._get_gap_limit_addresses(xpub)
            return self._get_fixed_addresses(xpub, 20)

        except Exception as e:
            print(f"⚠️ Error deriving addresses for XPUB/ZPUB {_masked(xpub)}: {e}")
            return set()

    def _get_gap_limit_addresses(self, xpub: str) -> set[str]:
        """The addresses the gap limit search finds, from the cache if it has run before."""
        if cached_addresses := self._get_cached_address_list(xpub):
            return set(cached_addresses)
        print(f"👁️ No cached gap limit — running detection for {_masked(xpub)}")
        addresses_with_indices, _ = self.derive_addresses_with_gap_limit(xpub)
        address_list = [addr for addr, _ in addresses_with_indices]
        self._store_cached_address_list(xpub, address_list)
        return set(address_list)

    def _get_fixed_addresses(self, xpub: str, count: int) -> set[str]:
        """The first count addresses of each chain."""
        cache_key = f"{xpub}:{count}"
        if cached_addresses := self.async_cache_manager.get_addresses(cache_key):
            return set(cached_addresses)
        address_list = [addr for addr, _ in self._derive_both_chains(xpub, count)]
        self.async_cache_manager.cache_addresses(cache_key, address_list)
        return set(address_list)

    def get_address_balance(self, address: str, strict: bool = False,
                            proxies: dict | None = None) -> float:
        """
        Get confirmed BTC balance (in BTC) of a single address.

        Args:
            address: Bitcoin address
            strict: Raise BalanceFetchError when the request fails, instead of
                returning 0.0, for callers that would cache the result

        Returns:
            Balance in BTC
        """
        if not self.address_derivation.validate_address(address):
            print(f"⚠️ Invalid address format detected: {_masked(address)} - skipping network request")
            return 0.0

        if (data := self._fetch_address_stats(address, proxies)) is None:
            if strict:
                raise BalanceFetchError(address)
            return 0.0

        # Confirmed and unconfirmed together, which is the balance a
        # wallet app shows: an incoming payment still in the mempool is
        # already part of what this wallet holds, and a pending spend is
        # already gone from it.
        return (_net_sats(data.get('chain_stats'))
                + _net_sats(data.get('mempool_stats'))) / 1e8

    def _fetch_address_stats(self, address: str, proxies: dict | None = None) -> dict | None:
        """The server's record of one address, or None when it cannot be had."""
        try:
            # Use reasonable timeout (30s) to allow for server load, widened
            # over Tor where reaching the host costs a circuit build first.
            response = self.session.get(
                f"{self.base_url}/address/{address}",
                timeout=mempool_request_timeout(30, self.mempool_proxies),
                # Per request rather than the session's copy, so a circuit
                # rotation reaches a session built once at construction.
                proxies=proxies if proxies is not None else apply_tor_identity(self.mempool_proxies),
                verify=self.mempool_verify_ssl)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.ReadTimeout:
            print(f"⚠️ Timeout fetching {_masked(address)} - skipping")
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 504:
                print(f"🚨 SERVER ERROR 504: Gateway Timeout for {_masked(address)} - Your Mempool server is overloaded or unreachable.")
            else:
                print(f"⚠️ Error fetching address {_masked(address)}: {_masked_text(str(e))}")
            print(f"   Status Code: {e.response.status_code}")
            print(f"   Response: {_masked_text(e.response.text[:200])}")
        except Exception as e:
            print(f"⚠️ Error fetching address {_masked(address)}: {_masked_text(str(e))}")
            if isinstance(e, requests.exceptions.SSLError):
                print("   🔐 SSL Error: Try setting 'mempool_verify_ssl': false in config.json")
        return None

    def get_address_usage_info(self, address: str, proxies: dict | None = None) -> dict:
        """
        Get detailed usage information for a single address.

        Args:
            address: Bitcoin address

        Returns:
            Dict with usage information. An address that could not be looked up
            reads as unused, marked with 'lookup_failed'.
        """
        if not self.address_derivation.validate_address(address):
            print(f"⚠️ Invalid address format detected: {_masked(address)} - skipping network request")
            return _unused_address_info(address)

        if (data := self._fetch_address_stats(address, proxies)) is None:
            return dict(_unused_address_info(address), lookup_failed=True)

        chain_stats = data.get('chain_stats') or {}
        mempool_stats = data.get('mempool_stats') or {}
        # Unconfirmed activity counts as usage: an address with only a
        # pending payment on it is in use, and treating it as never used
        # would let the gap limit stop short of it.
        total_received = (chain_stats.get('funded_txo_sum', 0)
                          + mempool_stats.get('funded_txo_sum', 0)) / 1e8
        total_spent = (chain_stats.get('spent_txo_sum', 0)
                       + mempool_stats.get('spent_txo_sum', 0)) / 1e8
        current_balance = total_received - total_spent
        tx_count = chain_stats.get('tx_count', 0) + mempool_stats.get('tx_count', 0)
        return {
            'address': address,
            'current_balance': current_balance,
            'total_received': total_received,
            'total_spent': total_spent,
            'tx_count': tx_count,
            'was_ever_used': total_received > 0 or tx_count > 0,
            'is_spent_address': total_received > 0 and current_balance == 0
        }

    def derive_addresses_with_gap_limit(self, xpub: str) -> tuple[list[tuple[str, int]], int]:
        """
        Enhanced gap limit detection with bootstrap mode.

        1. Bootstrap Phase: Expand until at least one address with positive balance is found
        2. Standard Phase: Apply normal gap limit logic (expand if last 20 have usage)

        Args:
            xpub: Extended public key

        Returns:
            Tuple of (addresses_with_indices, final_derivation_count)
        """
        # Check if gap limit detection is already running for this XPUB
        if xpub in self._active_gap_limit_detection:
            return self._await_gap_limit_detection(xpub)

        with self._gap_limit_lock:
            if xpub in self._active_gap_limit_detection:
                # Double-check after acquiring lock
                print(f"⏳ [BLOCKING] Gap limit detection started by another thread for {_masked(xpub)}")
                return self.derive_addresses_with_gap_limit(xpub)  # Recursive call will wait

            self._active_gap_limit_detection.add(xpub)
            print(f"🔒 [BLOCKING] Starting exclusive gap limit detection for {_masked(xpub)}")

        try:
            return self._perform_gap_limit_detection(xpub)
        finally:
            # Always remove from active set when done
            with self._gap_limit_lock:
                self._active_gap_limit_detection.discard(xpub)
                print(f"🔓 [BLOCKING] Completed gap limit detection for {_masked(xpub)}")

    def _await_gap_limit_detection(self, xpub: str) -> tuple[list[tuple[str, int]], int]:
        """Wait for the search another thread is running, and return what it cached."""
        print(f"⏳ [BLOCKING] Gap limit detection already running for {_masked(xpub)} - waiting for completion")
        while xpub in self._active_gap_limit_detection:
            time.sleep(0.5)
        print(f"✅ [BLOCKING] Gap limit detection completed for {_masked(xpub)} - proceeding with cached result")
        if cached_addresses := self._get_cached_address_list(xpub):
            return [(addr, i) for i, addr in enumerate(cached_addresses)], len(cached_addresses)
        derivation_count = 20
        return self._derive_both_chains(xpub, derivation_count), derivation_count * 2

    def _perform_gap_limit_detection(self, xpub: str) -> tuple[list[tuple[str, int]], int]:
        """
        Scan both chains of an xpub and return every address they cover.

        A wallet's balance is spread over its receive chain and its change
        chain, so a scan of one chain alone reports whatever is left on the
        receive addresses and silently omits the change - which, after any
        spend, is where most of the balance sits.

        Returns:
            Tuple of (addresses_with_indices, total_derivation_count)
        """
        if not self.enable_gap_limit:
            derivation_count = 20
            return self._derive_both_chains(xpub, derivation_count), derivation_count * 2

        merged = []
        total_count = 0
        # Carried across both chains. Each chain keeps its own record of the
        # addresses it has checked, so a total read back from one of those
        # falls to nothing the moment the second chain starts - the figure on
        # screen would climb through the receive chain and then drop.
        progress = {'balance': 0.0, 'found': 0, 'scanned': 0, 'derived': 0}
        # Opens the key's row at nothing, so the figure is seen to count up
        # from zero rather than appearing with the first batch already
        # totalled. The size given is what the two chains start out deriving,
        # which the search then grows.
        self._report_scan_progress(xpub, 0.0, 0, 0, False,
                                   total=INITIAL_CHAIN_DERIVATION * 2)
        for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
            # Bootstrap expansion hunts for funds past a long run of unused
            # addresses, which is a receive chain's problem: an imported
            # wallet can have gaps there. Change addresses are handed out one
            # per spend with no gaps, so the standard gap limit finds all of
            # them and spares the change chain a 1000-address search on every
            # wallet that has never spent.
            bootstrap = (self.enable_bootstrap_search
                         and chain == AddressDerivation.CHAIN_RECEIVE)
            addresses, count = self._scan_chain(xpub, chain, bootstrap, progress)
            label = 'receive' if chain == AddressDerivation.CHAIN_RECEIVE else 'change'
            print(f"   🔗 {label} chain: {_count(len(addresses), 'address', 'addresses')} scanned")
            merged += [addr for addr, _ in addresses]
            total_count += count

        # Position in the merged list, so the two chains cannot hand back
        # colliding derivation indices.
        return [(addr, i) for i, addr in enumerate(merged)], total_count

    def _note_scan_batch(self, xpub: str, new_addresses, all_addresses_info,
                         progress: dict | None) -> None:
        """Add a batch of checked addresses to a key's running total, and say so.

        Every address of a key is asked about while its gap limit is settled,
        so this is where a funded one first becomes known, and where nearly all
        of a scan's time goes. Reporting per batch is what lets the figure on
        the row climb while that runs instead of standing still until the
        balance pass begins.

        Counted from the batch rather than from the chain's own record of what
        it has checked: that record covers one chain, and reading a total back
        from it would start again from nothing at the second one.
        """
        if progress is None:
            return
        for address, _index in new_addresses:
            try:
                balance = float(all_addresses_info[address][1].get('current_balance') or 0)
            except (TypeError, ValueError, KeyError, IndexError):
                balance = 0.0
            progress['scanned'] += 1
            if balance > 0:
                progress['balance'] += balance
                progress['found'] += 1
        # The total is how many addresses stand derived so far. The window
        # still grows while this runs, so it is a floor on the work and never
        # a denominator to read a percentage from.
        self._report_scan_progress(xpub, progress['balance'], progress['scanned'],
                                   progress['found'], False,
                                   total=progress.get('derived') or None)

    def _scan_chain(self, xpub: str, chain: int, bootstrap: bool,
                    progress: dict | None = None) -> tuple[list[tuple[str, int]], int]:
        """
        Apply gap limit detection to a single chain of an xpub.

        Derives and checks addresses in steps until the last `gap_limit` of them
        were never used.

        Args:
            xpub: Extended public key
            chain: AddressDerivation.CHAIN_RECEIVE or CHAIN_CHANGE
            bootstrap: Keep looking past the gap limit until funds are found
            progress: Running balance, funded count and addresses checked for
                the whole key, updated and announced as each batch comes back

        Returns:
            Tuple of (addresses_with_indices, final_derivation_count)
        """
        chain_label = 'receive' if chain == AddressDerivation.CHAIN_RECEIVE else 'change'
        print(f"👁️ Gap limit detection for {_masked(xpub)} {chain_label} chain (gap: {self.gap_limit})")

        # What earlier chains of this key already derived, so the count the
        # row is given keeps rising instead of restarting at the second chain.
        chain_base = progress.get('derived', 0) if progress else 0
        count = INITIAL_CHAIN_DERIVATION
        addresses = []  # (address, index), in derivation order
        usage = {}      # address -> (index, usage_info)
        while True:
            new = self.address_derivation.derive_addresses_range(
                xpub, len(addresses), count, chain=chain)
            addresses += new
            if new:
                self._check_new_addresses(new, usage)
                if progress is not None:
                    progress['derived'] = chain_base + len(addresses)
                self._note_scan_batch(xpub, new, usage, progress)
            count, done = self._next_scan_step(addresses, usage, count, bootstrap)
            if done:
                break

        # Warn if no addresses were derived (shouldn't happen)
        if not addresses:
            print("⚠️ WARNING: No addresses were derived from XPUB - this might indicate a problem")
            addresses = self.address_derivation.derive_addresses(xpub, 20, chain=chain)
            count = 20

        infos = [info for _, info in usage.values()]
        print(f"💾 Gap limit result: {_count(len(addresses), 'address', 'addresses')} scanned, "
              f"{sum(i.get('current_balance', 0) > 0 for i in infos)} with balance, "
              f"{sum(map(_was_used, infos))} ever used")
        return addresses, count

    def _check_new_addresses(self, new: list[tuple[str, int]], usage: dict) -> None:
        """Look up freshly derived addresses and add them to `usage`.

        Asked through the batch helper, which is where the policy for these
        lookups lives: many at once against an instance the user has confirmed
        is their own, and against any other one at a time, spaced apart, each on
        a Tor circuit of its own.
        """
        print(f"   💾 Checking {_count(len(new), 'new address', 'new addresses')} "
              f"(indices {new[0][1]}-{new[-1][1]}) for usage history...")
        infos = self.get_batch_address_usage_info([address for address, _ in new])
        for i, (address, index) in enumerate(new):
            info = (infos[i] if i < len(infos) else None) or {
                'current_balance': 0, 'was_ever_used': False, 'total_received': 0}
            usage[address] = (index, info)
            if info['current_balance'] > 0 or _was_used(info):
                state = '💰 {} = {:.8f} BTC (ACTIVE)' if info['current_balance'] > 0 else '📝 {} = {:.8f} BTC (USED IN PAST)'
                print(f"   Address {index:2d}: " + state.format(_masked(address), max(0, info['current_balance'])))

    def _next_scan_step(self, addresses: list[tuple[str, int]], usage: dict,
                        count: int, bootstrap: bool) -> tuple[int, bool]:
        """How many addresses to derive next, and whether the chain is done."""
        step, limit = ((self.bootstrap_increment, self.bootstrap_max_addresses) if bootstrap
                       else (self.derivation_increment, STANDARD_SCAN_LIMIT))

        enough = len(addresses) >= self.gap_limit
        if not enough and not bootstrap:
            print(f"   ✅ Gap limit satisfied - only {_count(len(addresses), 'address', 'addresses')} derived")
            return count, True

        recently_used = any(address in usage and _was_used(usage[address][1])
                            for address, _ in addresses[-self.gap_limit:])
        if enough and not recently_used:
            any_used = any(info['current_balance'] > 0 or _was_used(info) for _, info in usage.values())
            if any_used or not bootstrap:
                print(f"   ✅ Gap limit satisfied - no usage in last {self.gap_limit} addresses")
                return count, True
            # An imported wallet can hold funds past a long run of unused
            # addresses, so the search goes on up to its limit.
            if count >= limit:
                print(f"   ⚠️ Bootstrap complete — no used addresses found (scanned {limit})")
                return count, True
            return count + step, False

        count += step
        if count > limit:
            print(f"   ⚠️ Scan limit reached at {_count(count, 'address', 'addresses')} - "
                  f"proceeding with the addresses found")
            return count, True
        return count, False

    def _get_secure_wallet_entries(self) -> list[str | dict]:
        """
        The wallet entries of the secure configuration.

        Returns:
            List of entries: objects with address, comment and type, or plain strings
        """
        try:
            config = self.secure_config_manager.load_secure_config() or {}
            if entries := config.get("wallet_balance_addresses_with_comments"):
                if self._last_logged_entry_count != len(entries):
                    print(f"🔐 Loaded {len(entries)} wallet entries with comments from secure configuration")
                    self._last_logged_entry_count = len(entries)
                return entries

            # Logged once rather than per call: this runs on every block.
            if self._last_logged_entry_count != 0:
                print("🔐 No wallet entries found in secure configuration")
                self._last_logged_entry_count = 0
            return []

        except Exception as e:
            print(f"❌ Error loading secure wallet config: {e}")
            return []

    def _parse_wallet_entries(self) -> tuple[list[str | dict], list[str], list[str]]:
        """
        Sort the configured wallet entries into plain addresses and extended keys.

        Returns:
            Tuple of (entries, user_addresses, user_xpubs)
        """
        entries = self._get_secure_wallet_entries()
        keys = [entry.get("address") if isinstance(entry, dict) else entry for entry in entries]
        keys = [key for key in keys if isinstance(key, str)]
        xpubs = [key for key in keys if key.lower().startswith(EXTENDED_KEY_PREFIXES)]
        return entries, [key for key in keys if key not in xpubs], xpubs

    def get_xpub_balance(self, xpub: str, startup_mode: bool = False) -> float:
        """
        Get the BTC balance of an XPUB/YPUB/ZPUB wallet by deriving addresses.

        Covers both chains and counts unconfirmed funds, so it matches what a
        wallet app reports for the same key.

        Args:
            xpub: Extended public key (xpub/ypub/zpub)
            startup_mode: If True, use cached data only and skip expensive gap limit detection

        Returns:
            Balance in BTC
        """
        name = _masked(xpub)
        cache_key = f"balance:{xpub}"
        try:
            if startup_mode:
                print(f"🚀 [STARTUP] Using cached balance for {name} (gap limit detection skipped)")
            else:
                balance, timestamp = self._balance_cache.get(cache_key, (0.0, 0))
                if time.time() - timestamp < self._balance_cache_timeout:
                    print(f"⚙️ [CACHE] Using cached balance for {name} ({balance:.8f} BTC)")
                    return balance
                print(f"💰 Calculating balance for {name} by deriving addresses")

            total = self._compute_xpub_balance(xpub, startup_mode)
            if total is None:
                return 0.0
            if not startup_mode:
                self._balance_cache[cache_key] = (total, time.time())
                print(f"💾 [CACHE] Stored balance for {name} (valid for {self._balance_cache_timeout}s)")
            return total
        except Exception as e:
            print(f"⚠️ Error calculating balance for XPUB/ZPUB {name}: {e}")
            return 0.0

    def _compute_xpub_balance(self, xpub: str, startup_mode: bool) -> float | None:
        """Total BTC on the addresses of a key; None if none could be derived."""
        name = _masked(xpub)
        if not (addresses := self.get_xpub_addresses(xpub, startup_mode=startup_mode)):
            print(f"⚠️ No addresses derived for {name}")
            return None
        total, funded = self._sum_address_balances(xpub, addresses)
        print(f"✅ XPUB/ZPUB {name} total: {total:.8f} BTC from {funded}/{_count(len(addresses), 'address', 'addresses')}")
        return total

    def _sum_address_balances(self, xpub: str, addresses) -> tuple[float, int]:
        """(total BTC, addresses that hold any), reporting progress on the way."""
        count = len(addresses)
        print(f"🚀 Fetching balances for {_count(count, 'address', 'addresses')}...")
        total = 0.0
        scanned = funded = 0
        self._report_scan_progress(xpub, total, scanned, funded, False, total=count)
        for _, balance in self._iter_address_balances(addresses, strict=False):
            scanned += 1
            if balance:
                total += balance
                funded += 1
            if balance or scanned % 10 == 0:
                self._report_scan_progress(xpub, total, scanned, funded, False, total=count)
        self._report_scan_progress(xpub, total, count, funded, True, total=count)
        return total, funded

    def fetch_wallet_balances(self, startup_mode: bool = False, current_block: int | None = None,
                              force: bool = False) -> dict[str, str | float | int | list] | None:
        """
        Fetch wallet balances with deduplication to avoid double-counting addresses.
        Includes conflict detection to prevent manually added addresses that are also
        derived from XPUB/ZPUB keys.

        Args:
            startup_mode (bool): If True, use cached data only and skip expensive gap limit detection
            current_block (int): Current block height - used to prevent scanning same block multiple times
            force (bool): Scan even if this block was scanned already, because
                something other than a new block says the balance may have moved

        Returns:
            The dict built by _wallet_result(), or {"error": message} if the
            fetch failed, with the "conflicts" if those were the reason
        """
        # Use lock to prevent concurrent balance fetching
        if not self._fetch_lock.acquire(blocking=False):
            print("⏳ Wallet balance fetch already in progress, skipping duplicate request")
            return {"error": "Balance fetch in progress"}

        try:
            # Check block-based debouncing (prevent scanning same block multiple times)
            if current_block and not force and self._last_scanned_block == current_block:
                print(f"⏸️ Wallet already scanned for block {current_block}, skipping duplicate scan")
                return {"error": f"Already scanned block {current_block}"}
            if current_block:
                self._last_scanned_block = current_block
                print(f"📊 Starting wallet scan for new block {current_block}")
            return self._scan_wallets(startup_mode)
        except Exception as e:
            return {"error": f"Failed to fetch wallet balances: {e}"}
        finally:
            self._fetch_lock.release()

    def _scan_wallets(self, startup_mode: bool) -> dict:
        """Look up every configured address and key, and cache the result."""
        entries, user_addresses, user_xpubs = self._parse_wallet_entries()
        if not entries:
            # Zero configured entries is a real result, not a failure: the
            # balance of nothing is nothing. Cached as such, so that no reader
            # goes on showing the last non-empty scan.
            self.update_cache(self._wallet_result([], [], 0))
            return {"error": "No wallet addresses, XPUBs, or ZPUBs configured"}

        print(f"📊 Wallet scan: {_count(len(user_xpubs), 'extended key')}, "
              f"{_count(len(user_addresses), 'address', 'addresses')}")

        # The plain addresses first. Each costs one lookup, while deriving an
        # extended key's addresses can run for minutes against an instance that
        # paces them. Each is reported as it settles, keyed by the address
        # itself: the broadcast at the end carries only the funded ones, so
        # nothing else would unmark the row of an address sitting at zero.
        balances = {}
        for address in user_addresses:
            balances[address] = balance = self.get_address_balance(address)
            self._report_scan_progress(address, balance, 1, 1 if balance > 0 else 0, True, total=1)

        # Detection derives every extended key in full to see which addresses it
        # covers, which is the slow part. It runs before any balance is
        # totalled, which is what it guards.
        conflicts = self.detect_address_conflicts(
            [entry["address"] if isinstance(entry, dict) else entry for entry in entries])
        if conflicts and conflicts.get("has_conflicts"):
            return {"error": conflicts["error_message"], "conflicts": conflicts}

        covered = set()
        for xpub in user_xpubs:
            covered.update(self.get_xpub_addresses(xpub))
        separate = [address for address in user_addresses if address not in covered]
        if duplicates := len(user_addresses) - len(separate):
            print(f"⚙️ Filtered out {duplicates} duplicate addresses already covered by XPUB/ZPUB")

        comments = {entry.get("address"): entry["comment"] for entry in entries
                    if isinstance(entry, dict) and "comment" in entry}

        result = self._wallet_result(
            [{"address": address, "balance_btc": balances[address],
              "comment": comments.get(address, "Address")}
             for address in separate if balances[address] > 0],
            self._fetch_xpub_balances(user_xpubs, comments, startup_mode),
            duplicates)
        self.update_cache(result)
        return result

    def _fetch_xpub_balances(self, xpubs: list[str], comments: dict, startup_mode: bool) -> list[dict]:
        """The funded extended keys and their balances, several keys at a time."""
        def fetch(xpub):
            try:
                balance = self.get_optimized_xpub_balance(xpub, startup_mode=startup_mode)
            except Exception as e:
                print(f"❌ [PARALLEL] Error processing {_masked(xpub)}: {e}")
                return None
            print(f"✅ [PARALLEL] {_masked(xpub)} completed: {balance:.8f} BTC")
            if balance <= 0:
                return None
            key_type = "zpub" if xpub.lower().startswith("zpub") else "xpub"
            return {
                "xpub": xpub,
                "xpub_short": f"{key_type}...{xpub[-8:]}",
                "balance_btc": balance,
                "comment": comments.get(xpub, "Hardware Wallet")
            }

        if len(xpubs) > 1:
            with ThreadPoolExecutor(max_workers=min(len(xpubs), 5)) as executor:
                results = list(executor.map(fetch, xpubs))
        else:
            results = [fetch(xpub) for xpub in xpubs]
        return [result for result in results if result]

    def _wallet_result(self, addresses: list[dict], xpubs: list[dict], duplicates: int) -> dict:
        """
        A complete scan result. Readers take the cache as one once it carries no
        error, so every result has every key.
        """
        total_btc = sum(entry["balance_btc"] for entry in addresses + xpubs)
        currency = self.config.get("wallet_balance_currency", "EUR")
        return {
            "addresses": addresses,
            "xpubs": xpubs,
            "total_btc": total_btc,
            "total_fiat": (self._convert_to_fiat(total_btc, currency) or 0.0) if total_btc > 0 else 0.0,
            "fiat_currency": currency,
            "unit": self.config.get("wallet_balance_unit", "BTC"),
            "duplicates_removed": duplicates,
            "show_fiat": True
        }

    def update_cache(self, wallet_data):
        """Keep the result of a scan for get_cached_wallet_balances()."""
        self.unified_cache.set_cache("wallet_balance_cache", wallet_data)

    def get_cached_wallet_balances(self):
        """The result of the last scan, or None."""
        return self.unified_cache.get_cache("wallet_balance_cache") or None
