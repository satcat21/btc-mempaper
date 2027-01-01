"""
Wallet Balance API Module

Handles fetching Bitcoin wallet balances from addresses and XPUBs with 
deduplication logic to avoid double-counting addresses already included in XPUBs.
Uses local address derivation from XPUB/ZPUB keys for better control.

"""

import requests
import urllib3
import traceback
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from utils.technical_config import (build_mempool_api_url, build_mempool_proxies,
                                    build_isolated_mempool_proxies,
                                    apply_tor_identity, mempool_request_timeout)
import hashlib
import json
import time
import os
import threading
import random
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Union, Tuple, Set


def _last_batch_start(count):
    """Index of the first address in the last derived batch of 20."""
    return max(0, ((count - 1) // 20) * 20)


def _was_used(info):
    """Whether an address has any history, from its usage info."""
    return info.get('was_ever_used', False) or info.get('total_received', 0) > 0


def _count(n, singular, plural=None):
    """'1 address', '2 addresses' - a count with a noun that agrees with it.

    The wallet log lines are read by operators diagnosing a scan, and a scan
    that reports 1 addresses reads like a bug in the counting rather than in
    the wording.
    """
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


# Optional import for secure config - graceful fallback if not available
try:
    from managers.secure_config_manager import SecureConfigManager
    SECURE_CONFIG_AVAILABLE = True
except ImportError:
    SECURE_CONFIG_AVAILABLE = False

# Optional import for privacy utilities - graceful fallback if not available
try:
    from privacy_utils import BitcoinPrivacyMasker, print_privacy_safe
    PRIVACY_UTILS_AVAILABLE = True
except ImportError:
    PRIVACY_UTILS_AVAILABLE = False
    # Fallback to regular print if privacy utils not available
    def print_privacy_safe(message, **kwargs):
        print(message)

from lib.address_derivation import AddressDerivation

# Disable SSL warnings for self-signed certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# XPUB Derivation Constants - Technical parameters that rarely need changing
XPUB_GAP_LIMIT = 20                    # Number of consecutive unused addresses to stop derivation
XPUB_ENABLE_BOOTSTRAP_SEARCH = True    # Enable enhanced bootstrap search for used addresses
XPUB_BOOTSTRAP_INCREMENT = 20          # How many addresses to add per bootstrap iteration
# Ceiling for the bootstrap hunt, only reached by a key with no used address
# anywhere - every lookup it makes is one that finds nothing. Matches
# TechnicalConfig.XPUB_BOOTSTRAP_MAX_ADDRESSES, which the settings page
# validates and which overrides this; the two disagreed, and this was the one
# in force. Raise it from settings to import a wallet whose early addresses
# were skipped.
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

# Optional import for async cache - graceful fallback if not available
try:
    from managers.config_observer import get_async_cache_manager
    ASYNC_CACHE_AVAILABLE = True
except ImportError:
    ASYNC_CACHE_AVAILABLE = False

# Optional import for secure cache - graceful fallback if not available
try:
    from managers.secure_cache_manager import SecureCacheManager
    SECURE_CACHE_AVAILABLE = True
except ImportError:
    SECURE_CACHE_AVAILABLE = False

# Optional import for unified secure cache - graceful fallback if not available
try:
    from managers.unified_secure_cache import get_unified_cache
    UNIFIED_CACHE_AVAILABLE = True
except ImportError:
    UNIFIED_CACHE_AVAILABLE = False

# Import mempool API for address stats
from lib.btc_price_api import BitcoinPriceAPI


# Listeners that want to follow a wallet scan while it runs. Registered here
# rather than handed to an instance because ImageRenderer - and with it the
# WalletBalanceAPI it owns - is rebuilt whenever the configuration changes,
# and a listener attached to one instance would stop being called.
# How many addresses a chain opens its gap limit search with. The search grows
# the window from here, so this is only ever a floor on the work.
INITIAL_CHAIN_DERIVATION = 20

# How long a full scan's result is trusted while none of its addresses change.
FULL_SCAN_MAX_AGE_DAYS = 50

# Where the search of one chain stops when bootstrap expansion is off.
STANDARD_SCAN_LIMIT = 500

_scan_progress_listeners: List = []
_scan_progress_lock = threading.Lock()


def add_scan_progress_listener(callback) -> None:
    """Call callback(event dict) as wallet scans progress."""
    with _scan_progress_lock:
        if callback not in _scan_progress_listeners:
            _scan_progress_listeners.append(callback)


def publish_scan_progress(event: Dict) -> None:
    """Hand a scan progress event to every listener."""
    with _scan_progress_lock:
        listeners = list(_scan_progress_listeners)
    for callback in listeners:
        try:
            callback(event)
        except Exception as e:
            print(f"⚠️ Scan progress listener failed: {e}")


def _unused_address_info(address: str) -> Dict:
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


def _net_sats(stats: Optional[Dict]) -> int:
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

    def get_batch_address_usage_info(self, addresses: List[str], batch_size: int = None) -> List[Dict]:
        """
        Fetch usage info for a batch of addresses.
        Args:
            addresses: List of Bitcoin addresses
            batch_size: Optional batch size (ignored in this implementation)
        Returns:
            List of usage info dicts for each address
        """
        # Who answers decides the pacing. These hit the same endpoint and name
        # the same addresses as a balance lookup, so against an instance that
        # is not the user's own a burst of them groups a wallet just as plainly
        # and they go one at a time, spaced apart, each on its own circuit.
        # The user's own instance is told everything anyway, and this is the
        # path a gap limit scan spends nearly all of its time in, so there it
        # runs many at once with no pacing at all.
        # Results stay in the order asked for, because the caller matches them
        # to addresses by index.
        results: List[Optional[Dict]] = [None] * len(addresses)
        private = self._instance_is_private()
        isolate = not private and bool(self.mempool_proxies)

        to_ask = []
        for i, address in enumerate(addresses):
            remembered = self._remembered_as_unused(address)
            if remembered is not None:
                results[i] = remembered
            else:
                to_ask.append(i)

        if to_ask and private:
            import concurrent.futures
            workers = min(len(to_ask), PRIVATE_LOOKUP_WORKERS)

            def _ask(index):
                return index, self.get_address_usage_info(addresses[index])

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                for index, info in pool.map(_ask, to_ask):
                    results[index] = info
                    # Recorded here rather than in the worker, so the shared
                    # usage memory is only ever written from one thread.
                    self._remember_usage(addresses[index], info)
        else:
            for n, index in enumerate(to_ask):
                if n:
                    time.sleep(self._lookup_pause())
                proxies = (build_isolated_mempool_proxies(self.config)
                           if isolate else None)
                info = self.get_address_usage_info(addresses[index], proxies=proxies)
                self._remember_usage(addresses[index], info)
                results[index] = info

        skipped = len(addresses) - len(to_ask)
        if skipped:
            print(f"   💤 {_count(skipped, 'address', 'addresses')} already known "
                  f"to have no history - not asked again")
        return results

    def _remembered_as_unused(self, address: str) -> Optional[Dict]:
        """A stand-in result for an address known to have no history, or None.

        Only ever returned for an address with no history whatsoever. One that
        has been used is never answered from here, because its balance can
        change and the answer would go stale.
        """
        seen = self._unused_seen_at.get(address)
        if seen is None:
            return None
        if time.time() - seen > self.address_ignore_interval_hours * 3600:
            self._unused_seen_at.pop(address, None)
            return None
        return _unused_address_info(address)

    def _remember_usage(self, address: str, info: Dict) -> None:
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
    
    def __init__(self, config: Dict = None, use_async_cache: bool = True):
        """
        Initialize Wallet Balance API client.
        
        Args:
            config: Application configuration dictionary
            use_async_cache: Whether to use async cache manager (if available)
        """
        self.config = config or {}
        # Shared with the price block when an ImageRenderer owns this client, so
        # that one cached response serves both.
        self.price_api = BitcoinPriceAPI(self.config)
        self._wallet_cache = None
        # -1 = nothing logged yet, so the first result always reports.
        self._last_logged_entry_count = -1

        # Initialize secure configuration manager
        if SECURE_CONFIG_AVAILABLE:
            self.secure_config_manager = SecureConfigManager()
        else:
            self.secure_config_manager = None
            print("⚠️ Secure configuration unavailable - using fallback mode")
        
        # Get mempool configuration with HTTPS support
        mempool_host = self.config.get("mempool_host", "127.0.0.1")
        mempool_port = self.config.get("mempool_rest_port", 443)
        mempool_use_https = self.config.get("mempool_use_https", False)
        self.mempool_verify_ssl = self.config.get("mempool_verify_ssl", True)
        
        self.base_url = build_mempool_api_url(mempool_host, mempool_port, mempool_use_https)

        # Tor routing for the mempool host, if enabled. This is the client that
        # queries derived addresses, so it is the one that matters most for privacy.
        self.mempool_proxies = build_mempool_proxies(self.config)

        # Initialize requests session with robust retry logic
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
        
        # Initialize address derivation with caching
        self.address_derivation = AddressDerivation()
        
        # Add lock to prevent concurrent balance fetching
        self._fetch_lock = threading.Lock()
        
        # Add block-height tracking to prevent scanning same block multiple times
        self._last_scanned_block = None
        
        
        # Balance caching with timestamps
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
        self._unused_seen_at: Dict[str, float] = {}
        
        self.enable_bootstrap_search = bool(self.config.get('xpub_enable_bootstrap_search',
                                                            XPUB_ENABLE_BOOTSTRAP_SEARCH))
        self.bootstrap_increment = int(self.config.get('xpub_bootstrap_increment',
                                                       XPUB_BOOTSTRAP_INCREMENT))
        self.bootstrap_max_addresses = int(self.config.get('xpub_bootstrap_max_addresses',
                                                           XPUB_BOOTSTRAP_MAX_ADDRESSES))
        
        # Debug gap limit settings - only show if this API will actually be used
        # Note: This message is logged at init time, actual usage determined by config later
        
        
        # Set up caching strategy
        self.use_async_cache = use_async_cache and ASYNC_CACHE_AVAILABLE
        self.use_unified_cache = UNIFIED_CACHE_AVAILABLE
        
        # Always try to initialize unified cache for wallet balance cache
        if self.use_unified_cache:
            try:
                self.unified_cache = get_unified_cache()
            except Exception as e:
                print(f"⚠️ Failed to initialize unified cache: {e}")
                self.use_unified_cache = False
        
        if self.use_async_cache:
            # Use async cache manager for optimal performance (address derivation).
            # Shared across the process: one is built per WalletBalanceAPI otherwise,
            # and each starts a worker thread that never ends.
            self.async_cache_manager = get_async_cache_manager()
        
        # Always initialize fallback cache (needed for _get_cached_addresses method)
        if not self.use_async_cache:
            # Fallback to individual secure cache or empty cache for address data
            self.cache_file = "cache/wallet_address_cache.json"
            
            if SECURE_CACHE_AVAILABLE:
                self.secure_cache_manager = SecureCacheManager(self.cache_file)
                self.address_cache = self.secure_cache_manager.load_cache()
            else:
                print("❌ Secure cache unavailable - using empty cache")
                self.address_cache = {}
        else:
            # Initialize empty fallback cache for compatibility
            self.address_cache = {}
            self.cache_file = "cache/wallet_address_cache.json"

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
    
    def get_watched_addresses(self) -> List[str]:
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

    def _poll_slice(self, monitoring_addresses: List[str], funded: List[str],
                    cursor: int) -> Tuple[List[str], int]:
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
        funded_set = [a for a in monitoring_addresses if a in set(funded)]
        rest = [a for a in monitoring_addresses if a not in set(funded_set)]

        room = max(1, budget - len(funded_set))
        if not rest:
            return funded_set[:budget], 0

        cursor = cursor % len(rest) if rest else 0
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
                              found: int, done: bool, total: Optional[int] = None) -> None:
        """
        Announce how far a wallet scan has got.

        A scan can run for minutes, and until it ends the figure on screen is
        not the wallet's balance but whatever has been counted so far. The
        settings page uses these to keep a row marked as still scanning and to
        let the number climb as funded addresses turn up, so a freshly added
        key does not just sit at 0.00000000 looking finished and wrong.
        """
        balance = round(float(balance), 8)
        # A scan settles a key's gap limit first and totals its balances
        # second, and each phase counts up from nothing of its own, so the raw
        # running figure drops back when the second begins. On screen it only
        # ever climbs, for the whole of a scan. The closing event is the one
        # that carries the balance as fact and is reported exactly as it is: a
        # wallet that has spent reports less than it held before, and must.
        peaks = getattr(self, '_progress_peaks', None)
        if peaks is None:
            peaks = self._progress_peaks = {}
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
            'done': bool(done),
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
                print(f"⚠️ [BALANCE] Error fetching balance for {address}: {e}")
                return address, None

        if self._instance_is_private():
            import concurrent.futures
            workers = min(len(addresses), PRIVATE_LOOKUP_WORKERS)
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(fetch, addr) for addr in addresses]
                for future in concurrent.futures.as_completed(futures):
                    yield future.result()
            return

        # Random order so that the sequence of lookups does not retrace the
        # derivation order and label the addresses as one wallet's.
        shuffled = random.sample(addresses, len(addresses))
        low, high = PUBLIC_LOOKUP_DELAY_RANGE
        isolate = bool(self.mempool_proxies)
        how = "own circuit each" if isolate else "shared source address - Tor is off"
        print(f"🔒 [PRIVACY] Pacing {_count(len(shuffled), 'lookup', 'lookups')} "
              f"over an unconfirmed instance ({low:.1f}-{high:.1f}s apart, "
              f"{PUBLIC_LOOKUP_WORKERS} at a time, random order, {how})")
        if not isolate:
            print("   ⚠️ Without Tor these lookups share one address, so the server "
                  "can still read them as one wallet. Use Tor, or your own instance.")

        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(shuffled), PUBLIC_LOOKUP_WORKERS)) as pool:
            futures = []
            for i, address in enumerate(shuffled):
                if i:
                    time.sleep(self._lookup_pause())
                # A fresh SOCKS identity per lookup, so each leaves by its own
                # circuit and the set does not read as one client's.
                proxies = (build_isolated_mempool_proxies(self.config)
                           if isolate else None)
                futures.append(pool.submit(fetch, address, proxies))
            for future in concurrent.futures.as_completed(futures):
                yield future.result()

    def _first_batch_of_each_chain(self, xpub: str, address_list: List[str],
                                   batch: int = 20) -> List[str]:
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
            print(f"⚠️ Could not pick a monitoring batch for {xpub[:20]}...: {e}")
        return heads or list(address_list[:batch])

    def _derive_both_chains(self, xpub: str, count: int) -> List[Tuple[str, int]]:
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

    def _get_cached_address_list(self, xpub: str) -> Optional[List[str]]:
        """An xpub's cached address list in derivation order, or None."""
        if not (self.use_async_cache and getattr(self, 'async_cache_manager', None)):
            return None
        key = self._address_cache_key(xpub)
        for attempt in range(2):
            cached = self.async_cache_manager.get_addresses(key)
            if cached:
                return list(cached)
            # Another process may have written it since this copy was loaded.
            if attempt == 0 and hasattr(self.async_cache_manager, 'secure_cache_manager'):
                self.async_cache_manager.cache = self.async_cache_manager.secure_cache_manager.load_cache()
        return None

    def _store_cached_address_list(self, xpub: str, addresses: List[str]) -> None:
        """Remember an xpub's derived address list, in derivation order."""
        if not (self.use_async_cache and getattr(self, 'async_cache_manager', None)):
            return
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
        manager = getattr(self, 'async_cache_manager', None)
        cache = getattr(manager, 'cache', None)
        if not isinstance(cache, dict):
            return
        stale = [k for k in list(cache)
                 if isinstance(k, str) and k.startswith(f"{xpub}:") and k != keep_key]
        if not stale:
            return
        for k in stale:
            cache.pop(k, None)
        print(f"🗑️ Dropped {_count(len(stale), 'superseded address list', 'superseded address lists')} for {xpub[:20]}...")
        save = getattr(manager, '_save_cache', None)
        if callable(save):
            save()

    def _invalidate_cached_addresses(self, xpub: str) -> None:
        """Drop every cached address list for an xpub, this version's and older."""
        if getattr(self, 'async_cache_manager', None):
            # Substring match, so one call covers the versioned key and any
            # list left behind by an earlier derivation scheme.
            self.async_cache_manager.invalidate_cache(f"{xpub}:")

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

    def _addresses_in_derivation_order(self, xpub: str, addresses) -> List[str]:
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
            print(f"⚠️ Could not order addresses for {xpub[:20]}...: {e}")
        return list(addresses)

    def _get_optimized_balance_cache_key(self, xpub: str) -> str:
        """Generate cache key for optimized balance monitoring."""
        return f"optimized_balance:{hashlib.sha256(xpub.encode()).hexdigest()[:16]}"
    
    def _load_optimized_balance_cache(self, xpub: str) -> Optional[Dict]:
        """Load optimized balance monitoring cache."""
        cache_key = self._get_optimized_balance_cache_key(xpub)
        
        try:
            if self.use_unified_cache:
                # Load from unified secure cache
                optimized_cache = self.unified_cache.get_cache("optimized_balance_cache")
                return optimized_cache.get(cache_key)
            else:
                # Fallback to individual file
                cache_file = "cache/optimized_balance_cache.json"
                if os.path.exists(cache_file):
                    with open(cache_file, 'r') as f:
                        cache_data = json.load(f)
                        return cache_data.get(cache_key)
        except Exception as e:
            print(f"⚠️ Failed to load optimized balance cache: {e}")
        
        return None
    
    def _save_optimized_balance_cache(self, xpub: str, cache_data: Dict) -> bool:
        """Save optimized balance monitoring cache."""
        cache_key = self._get_optimized_balance_cache_key(xpub)
        
        try:
            if self.use_unified_cache:
                # Save to unified secure cache
                optimized_cache = self.unified_cache.get_cache("optimized_balance_cache")
                optimized_cache[cache_key] = cache_data
                self.unified_cache.set_cache("optimized_balance_cache", optimized_cache)
            else:
                # Fallback to individual file
                cache_file = "cache/optimized_balance_cache.json"
                
                # Ensure cache directory exists
                os.makedirs(os.path.dirname(cache_file), exist_ok=True)
                
                # Load existing cache
                existing_cache = {}
                if os.path.exists(cache_file):
                    with open(cache_file, 'r') as f:
                        existing_cache = json.load(f)
                
                # Update cache
                existing_cache[cache_key] = cache_data
                
                # Save updated cache
                with open(cache_file, 'w') as f:
                    json.dump(existing_cache, f, indent=2)
                
            return True
        except Exception as e:
            print(f"⚠️ Failed to save optimized balance cache: {e}")
            return False
    
    def forget_optimized_balances(self, xpubs) -> bool:
        """Drop the monitoring state of keys no longer watched. Returns
        whether there was any."""
        if not self.use_unified_cache:
            return False
        cache = self.unified_cache.get_cache("optimized_balance_cache")
        stale = {self._get_optimized_balance_cache_key(x) for x in xpubs} & cache.keys()
        if stale:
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
                if not outdated:
                    balance = self._balance_without_full_scan(xpub, cache, startup_mode)
                    if balance is not None:
                        return balance

            if startup_mode and not outdated:
                print(f"🚀 [STARTUP] No cached balance available for {xpub[:20]}... - returning 0 to avoid blocking startup")
                return 0.0
            return self._full_balance_scan(xpub, cache)

        except Exception as e:
            print(f"⚠️ Error in optimized balance calculation: {e}")
            # Fallback to regular balance calculation
            return self.get_xpub_balance(xpub, startup_mode)

    def _scan_covers_more_addresses(self, xpub: str, cache: Dict) -> bool:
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

    def _balance_without_full_scan(self, xpub: str, cache: Dict, startup_mode: bool) -> Optional[float]:
        """The cached balance if it still holds, or None when a full scan is due."""
        total = cache.get('total_balance', 0.0)
        if startup_mode and total > 0.0:
            print(f"🚀 [STARTUP] Using cached balance for {xpub[:20]}...: {total:.8f} BTC")
            return total

        monitored = cache.get('monitoring_addresses', [])
        if not monitored:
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
                print(f"⚙️ [EXTENDED] Balance change detected on {address[:10]}...{address[-10:]}: {before:.8f} → {balance:.8f} BTC")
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

    def _prepare_rescan(self, xpub: str, cache: Dict, changed_address: str) -> None:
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

    def _full_balance_scan(self, xpub: str, previous: Optional[Dict]) -> float:
        """Ask for the balance of every address of a key, and cache the result."""
        started = time.time()
        addresses = self.get_xpub_addresses(xpub, startup_mode=False)
        if not addresses:
            print(f"⚠️ No addresses derived for {xpub[:20]}...")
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
                print(f"💰 [BALANCE] Found balance: {address[:10]}...{address[-10:]} = {balance:.8f} BTC")
                funded.append(address)
                total += balance
            # Every find moves the figure, so every find is reported. Otherwise
            # often enough that the row shows progress.
            if balance > 0 or scanned % 10 == 0:
                report(total)

        failed = scanned - len(balances)
        if failed:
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
        print(f"✅ [BALANCE] {xpub[:20]}...: {total:.8f} BTC on {len(funded)} of "
              f"{_count(len(addresses), 'address', 'addresses')}")
        return total

    def _addresses_to_monitor(self, xpub: str, addresses: List[str], balances: Dict) -> List[str]:
        """The addresses to check between full scans.

        For a funded wallet that is every derived address, whatever its history.
        One used before and empty now can be paid again - a payer reusing an old
        invoice, or the owner handing the same address out twice - and this watch
        is the only thing that would notice.
        """
        ordered = self._addresses_in_derivation_order(xpub, addresses)
        funded = sum(1 for a in ordered if balances.get(a, 0.0) > 0)
        if funded:
            print(f"📍 Monitoring {_count(len(ordered), 'address', 'addresses')}, {funded} funded")
            return list(ordered)
        # Nothing funded to follow: watch where a first payment would land
        # instead of every address the bootstrap search covered.
        heads = self._first_batch_of_each_chain(xpub, ordered)
        print(f"📍 No funded addresses - monitoring {_count(len(heads), 'address', 'addresses')} from the head of each chain")
        return heads
    
    def _save_address_cache(self) -> bool:
        """Save address derivation cache to file."""
        if hasattr(self, 'secure_cache_manager') and SECURE_CACHE_AVAILABLE:
            # Use secure cache manager
            return self.secure_cache_manager.save_cache(self.address_cache)
        else:
            print("❌ Secure cache manager not available - cannot save cache")
            return False
    
    def _get_cache_key(self, extended_key: str, count: int, start_index: int = 0) -> str:
        """Generate cache key for derivation parameters."""
        key_data = f"{extended_key}:{count}:{start_index}"
        return hashlib.sha256(key_data.encode()).hexdigest()[:16]
    
    def _get_cached_addresses(self, extended_key: str, count: int, start_index: int = 0) -> Optional[List[Tuple[str, int]]]:
        """Get derived addresses from cache if available."""
        cache_key = self._get_cache_key(extended_key, count, start_index)
        
        if cache_key in self.address_cache:
            cached_entry = self.address_cache[cache_key]
            # Verify cache entry is valid
            if (cached_entry.get("count") == count and 
                cached_entry.get("start_index") == start_index and
                "addresses" in cached_entry):
                
                # Convert back to tuples
                return [(addr, idx) for addr, idx in cached_entry["addresses"]]
        
        return None
    
    def _cache_addresses(self, extended_key: str, count: int, addresses: List[Tuple[str, int]], 
                        derivation_time: float, start_index: int = 0) -> None:
        """Cache derived addresses for future use."""
        cache_key = self._get_cache_key(extended_key, count, start_index)
        
        self.address_cache[cache_key] = {
            "extended_key_prefix": extended_key[:20] + "...",
            "count": count,
            "start_index": start_index,
            "addresses": addresses,  # List of [address, index] pairs
            "cached_at": time.time(),
            "derivation_time": derivation_time
        }
        
        # Save cache to disk (async would be better, but keeping it simple)
        self._save_address_cache()
    
    def detect_address_conflicts(self, wallet_entries: List[str]) -> Optional[Dict[str, Union[str, List]]]:
        """
        Detect conflicts between manually added addresses and XPUB/ZPUB derived addresses.
        
        Args:
            wallet_entries: List of wallet entries (addresses, xpubs, zpubs)
            
        Returns:
            Dict with conflict details if conflicts exist, None if no conflicts
        """
        try:
            # Separate XPUBs/ZPUBs and regular addresses
            user_xpubs = [entry for entry in wallet_entries if entry.lower().startswith(EXTENDED_KEY_PREFIXES)]
            user_addresses = [entry for entry in wallet_entries if not entry.lower().startswith(EXTENDED_KEY_PREFIXES)]
            
            if not user_xpubs or not user_addresses:
                return None  # No potential for conflicts
            
            
            # Map each derived address to its source XPUB/ZPUB
            address_to_xpub = {}
            conflicts = []
            
            for xpub in user_xpubs:
                try:
                    derived_addresses = self.get_xpub_addresses(xpub)
                    xpub_short = f"{'zpub' if xpub.lower().startswith('zpub') else 'xpub'}...{xpub[-8:]}"
                    
                    # Check each user address against derived addresses
                    for user_addr in user_addresses:
                        if user_addr in derived_addresses:
                            conflicts.append({
                                "address": user_addr,
                                "xpub": xpub,
                                "xpub_short": xpub_short,
                                "derivation_index": None  # Will be filled below
                            })
                            address_to_xpub[user_addr] = xpub
                    
                    # For conflicts, find the derivation index
                    if conflicts:
                        derivation_count = 20
                        # Both chains: a manually added address can just as
                        # easily be one of the wallet's change addresses.
                        addr_to_index = {}
                        for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
                            for addr, idx in self.address_derivation.derive_addresses(
                                    xpub, derivation_count, chain=chain):
                                addr_to_index.setdefault(addr, idx)
                        
                        for conflict in conflicts:
                            if conflict["xpub"] == xpub and conflict["address"] in addr_to_index:
                                conflict["derivation_index"] = addr_to_index[conflict["address"]]
                
                except Exception as e:
                    print(f"⚠️ Error checking conflicts for {xpub[:20]}...: {e}")
                    continue
            
            if conflicts:
                return {
                    "has_conflicts": True,
                    "conflicts": conflicts,
                    "total_conflicts": len(conflicts),
                    "error_message": self._format_conflict_error(conflicts)
                }
            
            return None
            
        except Exception as e:
            print(f"⚠️ Error detecting address conflicts: {e}")
            return None
    
    def _format_conflict_error(self, conflicts: List[Dict]) -> str:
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
        else:
            conflict_list = []
            for conflict in conflicts:
                index_info = f" (index {conflict['derivation_index']})" if conflict['derivation_index'] is not None else ""
                conflict_list.append(f"• '{conflict['address']}' from {conflict['xpub_short']}{index_info}")
            
            conflicts_text = "\n".join(conflict_list)
            return (f"Multiple address conflicts detected:\n{conflicts_text}\n\n"
                   f"These {len(conflicts)} addresses are both manually added and derived from XPUB/ZPUB keys. "
                   f"Please remove duplicates to avoid double-counting balances.")

    def get_xpub_addresses(self, xpub: str, startup_mode: bool = False) -> Set[str]:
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
                print(f"🚀 [STARTUP] Checking cached addresses for {xpub[:20]}... (gap limit detection disabled)")
                
                cached_addresses = self._get_cached_address_list(xpub)
                if cached_addresses:
                    print(f"🚀 [STARTUP] Using cached gap limit result ({_count(len(cached_addresses), 'address', 'addresses')})")
                    return set(cached_addresses)
                
                print(f"⚠️ [STARTUP] No cached addresses found for {xpub[:20]}... - will use minimal derivation")
                # Return minimal addresses for startup (just derive 5 addresses quickly)
                return self._get_addresses_with_simple_cache(xpub, 5)
            
            # Use gap limit detection if enabled (bypasses cache for dynamic derivation)
            if self.enable_gap_limit:
                # Check for cached results first to avoid re-running expensive detection
                cached_addresses = self._get_cached_address_list(xpub)
                if cached_addresses:
                    return set(cached_addresses)

                print(f"👁️ No cached gap limit — running detection for {xpub[:20]}...")
                addresses_with_indices, final_count = self.derive_addresses_with_gap_limit(xpub)
                
                address_list = [addr for addr, idx in addresses_with_indices]
                self._store_cached_address_list(xpub, address_list)
                
                return set(address_list)
            
            # Fallback to regular derivation
            derivation_count = 20
            
            # Use async cache if available
            if self.use_async_cache:
                return self._get_addresses_with_async_cache(xpub, derivation_count)
            else:
                return self._get_addresses_with_simple_cache(xpub, derivation_count)
            
        except Exception as e:
            print(f"⚠️ Error deriving addresses for XPUB/ZPUB {xpub[:20]}...: {e}")
            return set()
    
    def _get_addresses_with_async_cache(self, xpub: str, derivation_count: int) -> Set[str]:
        """Get addresses using async cache manager."""
        
        # If gap limit detection is enabled, check for cached gap limit results first
        if self.enable_gap_limit:
            cached_addresses = self._get_cached_address_list(xpub)
            if cached_addresses:
                return set(cached_addresses)

            # No cached results - run gap limit detection
            start_time = time.time()
            
            try:
                addresses_with_indices, final_count = self.derive_addresses_with_gap_limit(xpub)
                derivation_time = time.time() - start_time
                
                address_list = [addr for addr, idx in addresses_with_indices]
                self._store_cached_address_list(xpub, address_list)
                print(f"💾 Cached {_count(len(address_list), 'address', 'addresses')} (gap limit, {derivation_time:.1f}s)")
                
                return set(address_list)
                
            except Exception as e:
                print(f"⚠️ Gap limit detection failed for {xpub[:20]}...: {e}")
                print(f"⚙️ Falling back to regular derivation ({_count(derivation_count, 'address', 'addresses')})")
                # Fall through to regular caching logic below
        
        # Regular async caching (gap limit disabled or fallback)
        cache_key = f"{xpub}:{derivation_count}"
        
        # Check if addresses are already cached
        cached_addresses = self.async_cache_manager.get_addresses(cache_key)
        if cached_addresses:
            print(f"🚀 Async cache HIT for {xpub[:20]}... ({_count(derivation_count, 'address', 'addresses')})")
            return set(cached_addresses)
        
        # Cache miss - derive addresses and cache them
        print(f"💻 Async cache MISS for {xpub[:20]}... - deriving {_count(derivation_count, 'address', 'addresses')}...")
        start_time = time.time()
        
        derived_addresses = self._derive_both_chains(xpub, derivation_count)
        derivation_time = time.time() - start_time
        
        # Convert to address list for caching
        address_list = [addr for addr, idx in derived_addresses]
        
        # Store in async cache
        self.async_cache_manager.cache_addresses(cache_key, address_list)
        print(f"💾 Async cached {_count(len(address_list), 'address', 'addresses')} (derived in {derivation_time:.3f}s)")
        
        return set(address_list)
    
    def _get_addresses_with_simple_cache(self, xpub: str, derivation_count: int) -> Set[str]:
        """Get addresses using simple cache (fallback)."""
        # Try to get from cache first
        cached_addresses = self._get_cached_addresses(xpub, derivation_count)
        
        if cached_addresses is not None:
            print(f"🚀 Simple cache HIT for {xpub[:20]}... ({_count(derivation_count, 'address', 'addresses')})")
            return {addr for addr, idx in cached_addresses}
        
        # Cache miss - derive addresses
        print(f"💾 Simple cache MISS for {xpub[:20]}... - deriving {_count(derivation_count, 'address', 'addresses')}...")
        start_time = time.time()
        
        derived_addresses = self._derive_both_chains(xpub, derivation_count)
        
        derivation_time = time.time() - start_time
        
        # Cache the results
        self._cache_addresses(xpub, derivation_count, derived_addresses, derivation_time)
        
        address_set = {addr for addr, idx in derived_addresses}
        
        print(f"💾 Simple cached {_count(len(address_set), 'address', 'addresses')} (derived in {derivation_time:.3f}s)")
        
        return address_set
    
    def get_address_balance(self, address: str, strict: bool = False,
                            proxies: Optional[Dict] = None) -> float:
        """
        Get confirmed BTC balance (in BTC) of a single address.

        Args:
            address: Bitcoin address
            strict: Raise BalanceFetchError when the request fails, instead of
                returning 0.0, for callers that would cache the result

        Returns:
            Balance in BTC
        """
        # Debug: Check if address is actually an object (this should NOT happen)
        if isinstance(address, dict):
            print(f"🚨 ERROR: get_address_balance received a dict instead of string: {address}")
            print("🚨 Call stack:")
            traceback.print_stack()
            # Try to extract address from the object
            if 'address' in address:
                print(f"🔧 Attempting to extract address: {address['address']}")
                address = address['address']
            else:
                print(f"❌ Cannot extract address from object: {address}")
                return 0.0
        elif not isinstance(address, str):
            print(f"🚨 ERROR: get_address_balance received non-string type {type(address)}: {address}")
            return 0.0
            
        # Validate address format before making request
        if not self.address_derivation.validate_address(address):
            print(f"⚠️ Invalid address format detected: {address} - skipping network request")
            return 0.0

        data = self._fetch_address_stats(address, proxies)
        if data is None:
            if strict:
                raise BalanceFetchError(address)
            return 0.0

        # Confirmed and unconfirmed together, which is the balance a
        # wallet app shows: an incoming payment still in the mempool is
        # already part of what this wallet holds, and a pending spend is
        # already gone from it.
        return (_net_sats(data.get('chain_stats'))
                + _net_sats(data.get('mempool_stats'))) / 1e8

    def _fetch_address_stats(self, address: str, proxies: Optional[Dict] = None) -> Optional[Dict]:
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
            print(f"⚠️ Timeout fetching {address[:10]}... - skipping")
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 504:
                print(f"🚨 SERVER ERROR 504: Gateway Timeout for {address[:10]}... - Your Mempool server is overloaded or unreachable.")
            else:
                print(f"⚠️ Error fetching address {address}: {e}")
            print(f"   Status Code: {e.response.status_code}")
            print(f"   Response: {e.response.text[:200]}")
        except Exception as e:
            print(f"⚠️ Error fetching address {address}: {e}")
            if isinstance(e, requests.exceptions.SSLError):
                print("   🔐 SSL Error: Try setting 'mempool_verify_ssl': false in config.json")
        return None

    def get_address_usage_info(self, address: str, proxies: Optional[Dict] = None) -> Dict:
        """
        Get detailed usage information for a single address.

        Args:
            address: Bitcoin address

        Returns:
            Dict with usage information. An address that could not be looked up
            reads as unused, marked with 'lookup_failed'.
        """
        # Validate address format before making request
        if not self.address_derivation.validate_address(address):
            print(f"⚠️ Invalid address format detected: {address} - skipping network request")
            return _unused_address_info(address)

        data = self._fetch_address_stats(address, proxies)
        if data is None:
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
    
    def derive_addresses_with_gap_limit(self, xpub: str) -> Tuple[List[Tuple[str, int]], int]:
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
            print(f"⏳ [BLOCKING] Gap limit detection already running for {xpub[:20]}... - waiting for completion")
            # Wait for the active detection to complete
            while xpub in self._active_gap_limit_detection:
                time.sleep(0.5)
            print(f"✅ [BLOCKING] Gap limit detection completed for {xpub[:20]}... - proceeding with cached result")
            # Return cached result
            cached_addresses = self._get_cached_address_list(xpub)
            if cached_addresses:
                addresses_with_indices = [(addr, i) for i, addr in enumerate(cached_addresses)]
                return addresses_with_indices, len(cached_addresses)
            # Fallback if no cached result found
            derivation_count = 20
            return self._derive_both_chains(xpub, derivation_count), derivation_count * 2
        
        # Acquire lock and mark as active
        with self._gap_limit_lock:
            if xpub in self._active_gap_limit_detection:
                # Double-check after acquiring lock
                print(f"⏳ [BLOCKING] Gap limit detection started by another thread for {xpub[:20]}...")
                return self.derive_addresses_with_gap_limit(xpub)  # Recursive call will wait
            
            # Mark this XPUB as having active gap limit detection
            self._active_gap_limit_detection.add(xpub)
            if PRIVACY_UTILS_AVAILABLE:
                masked_xpub = BitcoinPrivacyMasker.mask_xpub(xpub)
                print(f"🔒 [BLOCKING] Starting exclusive gap limit detection for {masked_xpub}...")
            else:
                print(f"🔒 [BLOCKING] Starting exclusive gap limit detection for {xpub[:20]}...")
        
        try:
            return self._perform_gap_limit_detection(xpub)
        finally:
            # Always remove from active set when done
            with self._gap_limit_lock:
                self._active_gap_limit_detection.discard(xpub)
                print(f"🔓 [BLOCKING] Completed gap limit detection for {xpub[:20]}...")
    
    def _perform_gap_limit_detection(self, xpub: str) -> Tuple[List[Tuple[str, int]], int]:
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
            # Fall back to regular derivation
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
                         progress: Optional[Dict]) -> None:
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
                    progress: Optional[Dict] = None) -> Tuple[List[Tuple[str, int]], int]:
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
        key_label = BitcoinPrivacyMasker.mask_xpub(xpub) if PRIVACY_UTILS_AVAILABLE else f"{xpub[:20]}..."
        print(f"👁️ Gap limit detection for {key_label} {chain_label} chain (gap: {self.gap_limit})")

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
            # Fallback to basic derivation
            addresses = self.address_derivation.derive_addresses(xpub, 20, chain=chain)
            count = 20

        infos = [info for _, info in usage.values()]
        print(f"💾 Gap limit result: {_count(len(addresses), 'address', 'addresses')} scanned, "
              f"{sum(1 for i in infos if i.get('current_balance', 0) > 0)} with balance, "
              f"{sum(1 for i in infos if _was_used(i))} ever used")
        return addresses, count

    def _check_new_addresses(self, new: List[Tuple[str, int]], usage: Dict) -> None:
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
                label = (BitcoinPrivacyMasker.mask_address(address) if PRIVACY_UTILS_AVAILABLE
                         else f"{address[:20]}...")
                state = '💰 {} = {:.8f} BTC (ACTIVE)' if info['current_balance'] > 0 else '📝 {} = {:.8f} BTC (USED IN PAST)'
                print(f"   Address {index:2d}: " + state.format(label, max(0, info['current_balance'])))

    def _next_scan_step(self, addresses: List[Tuple[str, int]], usage: Dict,
                        count: int, bootstrap: bool) -> Tuple[int, bool]:
        """How many addresses to derive next, and whether the chain is done."""
        step, limit = ((self.bootstrap_increment, self.bootstrap_max_addresses) if bootstrap
                       else (self.derivation_increment, STANDARD_SCAN_LIMIT))

        enough = len(addresses) >= self.gap_limit
        if not enough and not bootstrap:
            print(f"   ✅ Gap limit satisfied - only {_count(len(addresses), 'address', 'addresses')} derived")
            return count, True

        recently_used = sum(1 for address, _ in addresses[-self.gap_limit:]
                            if address in usage and _was_used(usage[address][1]))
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
    
    def _get_secure_wallet_entries(self) -> List[Union[str, Dict]]:
        """
        Securely load wallet addresses and XPUBs from encrypted configuration.
        Supports both old format (strings) and new format (objects with address/comment/type).
        
        Returns:
            List of wallet addresses and XPUBs (strings or objects)
        """
        if not self.secure_config_manager:
            # Fallback to config file if secure config unavailable
            print("⚠️ Secure config unavailable, using fallback from regular config")
            return []
        
        try:
            # Load secure configuration
            secure_config = self.secure_config_manager.load_secure_config()
            if not secure_config:
                print("⚠️ Failed to load secure config, using fallback")
                return []
            
            # Try new format first (objects with comments)
            wallet_entries_with_comments = secure_config.get("wallet_balance_addresses_with_comments", [])
            if wallet_entries_with_comments:
                if self._last_logged_entry_count != len(wallet_entries_with_comments):
                    print(f"🔐 Loaded {len(wallet_entries_with_comments)} wallet entries with comments from secure configuration")
                    self._last_logged_entry_count = len(wallet_entries_with_comments)
                return wallet_entries_with_comments

            # No fallback - only use modern table format. Logged once rather than
            # per call: this runs on every block, and with no wallets configured
            # it would otherwise repeat the same non-event forever.
            if self._last_logged_entry_count != 0:
                print("🔐 No wallet entries found in secure configuration")
                self._last_logged_entry_count = 0
            return []
                
        except Exception as e:
            print(f"❌ Error loading secure wallet config: {e}")
            print("⚠️ Using fallback from regular config")
            return []

    def _parse_wallet_entries(self) -> Tuple[List[Union[str, Dict]], List[str], List[str]]:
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
        # Debug: Check if xpub is actually an object (this should NOT happen)
        if isinstance(xpub, dict):
            print(f"🚨 ERROR: get_xpub_balance received a dict instead of string: {xpub}")
            print("🚨 Call stack:")
            traceback.print_stack()
            # Try to extract xpub from the object
            if 'address' in xpub:
                print(f"🔧 Attempting to extract xpub: {xpub['address']}")
                xpub = xpub['address']
            else:
                print(f"❌ Cannot extract xpub from object: {xpub}")
                return 0.0
        elif not isinstance(xpub, str):
            print(f"🚨 ERROR: get_xpub_balance received non-string type {type(xpub)}: {xpub}")
            return 0.0
            
        import time
        try:
            # Check balance cache first (except in startup mode where we want minimal processing)
            if not startup_mode:
                cache_key = f"balance:{xpub}"
                cached_data = self._balance_cache.get(cache_key)
                if cached_data:
                    cached_balance, timestamp = cached_data
                    if time.time() - timestamp < self._balance_cache_timeout:
                        print(f"⚙️ [CACHE] Using cached balance for {xpub[:20]}... ({cached_balance:.8f} BTC)")
                        return cached_balance
            
            if startup_mode:
                print(f"🚀 [STARTUP] Using cached balance for {xpub[:20]}... (gap limit detection skipped)")
            else:
                print(f"💰 Calculating balance for {xpub[:20]}... by deriving addresses")
            
            # Get all derived addresses
            addresses = self.get_xpub_addresses(xpub, startup_mode=startup_mode)
            
            if not addresses:
                print(f"⚠️ No addresses derived for {xpub[:20]}...")
                return 0.0
            
            # Calculate total balance from all addresses (in parallel for better performance)
            total_balance = 0.0
            addresses_with_balance = 0
            
            if len(addresses) > 1:  # Use parallel processing for 2+ addresses (was 10)
                print(f"🚀 Fetching balances for {_count(len(addresses), 'address', 'addresses')}...")
                scanned = 0
                self._report_scan_progress(xpub, 0.0, 0, 0, False, total=len(addresses))
                for address, balance in self._iter_address_balances(addresses, strict=False):
                    scanned += 1
                    if balance:
                        total_balance += balance
                        addresses_with_balance += 1
                        self._report_scan_progress(xpub, total_balance, scanned,
                                                   addresses_with_balance, False,
                                                   total=len(addresses))
                    elif scanned % 10 == 0:
                        self._report_scan_progress(xpub, total_balance, scanned,
                                                   addresses_with_balance, False,
                                                   total=len(addresses))
            else:
                # Sequential processing for smaller address sets
                for address in addresses:
                    balance = self.get_address_balance(address)
                    if balance > 0:
                        total_balance += balance
                        addresses_with_balance += 1
            
            self._report_scan_progress(xpub, total_balance, len(addresses),
                                       addresses_with_balance, True,
                                       total=len(addresses))
            print(f"✅ XPUB/ZPUB {xpub[:20]}... total: {total_balance:.8f} BTC from {addresses_with_balance}/{_count(len(addresses), 'address', 'addresses')}")
            
            # Cache the balance for future requests (but not in startup mode)
            if not startup_mode:
                cache_key = f"balance:{xpub}"
                self._balance_cache[cache_key] = (total_balance, time.time())
                print(f"💾 [CACHE] Stored balance for {xpub[:20]}... (valid for {self._balance_cache_timeout}s)")
            
            return total_balance
            
        except Exception as e:
            print(f"⚠️ Error calculating balance for XPUB/ZPUB {xpub[:20]}...: {e}")
            return 0.0
    
    def fetch_wallet_balances(self, startup_mode: bool = False, current_block: int = None,
                              force: bool = False) -> Optional[Dict[str, Union[str, float, int, List]]]:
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

    def _scan_wallets(self, startup_mode: bool) -> Dict:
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
        duplicates = len(user_addresses) - len(separate)
        if duplicates:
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

    def _fetch_xpub_balances(self, xpubs: List[str], comments: Dict, startup_mode: bool) -> List[Dict]:
        """The funded extended keys and their balances, several keys at a time."""
        def fetch(xpub):
            try:
                balance = self.get_optimized_xpub_balance(xpub, startup_mode=startup_mode)
            except Exception as e:
                print(f"❌ [PARALLEL] Error processing {xpub[:20]}...: {e}")
                return None
            print(f"✅ [PARALLEL] {xpub[:20]}... completed: {balance:.8f} BTC")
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

    def _wallet_result(self, addresses: List[Dict], xpubs: List[Dict], duplicates: int) -> Dict:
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
        self._wallet_cache = wallet_data
        
        if self.use_unified_cache:
            # Save to unified secure cache (single log, no duplicates)
            self.unified_cache.set_cache("wallet_balance_cache", wallet_data)
        elif hasattr(self, 'secure_cache_manager') and SECURE_CACHE_AVAILABLE:
            self.secure_cache_manager.save_cache(wallet_data)
        # Removed verbose cache update logs to reduce noise

    def get_cached_wallet_balances(self):
        if self.use_unified_cache:
            # Load from unified secure cache
            cache = self.unified_cache.get_cache("wallet_balance_cache")
            if cache:
                self._wallet_cache = cache
                return cache
        elif hasattr(self, 'secure_cache_manager') and SECURE_CACHE_AVAILABLE:
            cache = self.secure_cache_manager.load_cache()
            if cache:
                self._wallet_cache = cache
                return cache
        else:
            # No fallback to individual file - secure cache only
            print("⚠️ Unified secure cache not available - no cached wallet balance")
        
        return None
