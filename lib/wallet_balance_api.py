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
from typing import Dict, List, Optional, Union, Tuple, Set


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
from lib.mempool_api import MempoolAPI


# Listeners that want to follow a wallet scan while it runs. Registered here
# rather than handed to an instance because ImageRenderer - and with it the
# WalletBalanceAPI it owns - is rebuilt whenever the configuration changes,
# and a listener attached to one instance would stop being called.
# How many addresses a chain opens its gap limit search with. The search grows
# the window from here, so this is only ever a floor on the work.
INITIAL_CHAIN_DERIVATION = 20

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
        return {
            'address': address,
            'current_balance': 0,
            'total_received': 0,
            'total_spent': 0,
            'tx_count': 0,
            'was_ever_used': False,
            'is_spent_address': False,
        }

    def _remember_usage(self, address: str, info: Dict) -> None:
        """Note an address as having no history, or forget that it had none."""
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
        self._wallet_cache = None
        # -1 = nothing logged yet, so the first result always reports.
        self._last_logged_entry_count = -1

        # Initialize secure configuration manager
        if SECURE_CONFIG_AVAILABLE:
            self.secure_config_manager = SecureConfigManager()
        else:
            self.secure_config_manager = None
            print(f"⚠️ Secure configuration unavailable - using fallback mode")
        
        # Get mempool configuration with HTTPS support
        mempool_host = self.config.get("mempool_host", "127.0.0.1")
        mempool_port = self.config.get("mempool_rest_port", 443)
        mempool_use_https = self.config.get("mempool_use_https", False)
        self.mempool_verify_ssl = self.config.get("mempool_verify_ssl", True)
        
        self.base_url = build_mempool_api_url(mempool_host, mempool_port, mempool_use_https)

        # Tor routing for the mempool host, if enabled. This is the client that
        # queries derived addresses, so it is the one that matters most for privacy.
        self.mempool_proxies = build_mempool_proxies(self.config)

        # Initialize mempool API client
        self.mempool_api = MempoolAPI(
            host=mempool_host,
            port=str(mempool_port),
            use_https=mempool_use_https,
            verify_ssl=self.mempool_verify_ssl,
            username=self.config.get("mempool_username") or None,
            password=self.config.get("mempool_password") or None,
            proxies=self.mempool_proxies
        )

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
                print(f"❌ Secure cache unavailable - using empty cache")
                self.address_cache = {}
        else:
            # Initialize empty fallback cache for compatibility
            self.address_cache = {}
            self.cache_file = "cache/wallet_address_cache.json"

    def _convert_to_fiat(self, btc_amount, fiat_currency):
        """
        Convert BTC amount to fiat using current price from BitcoinPriceAPI.
        Args:
            btc_amount (float): Amount in BTC
            fiat_currency (str): Fiat currency code (e.g., 'USD', 'EUR')
        Returns:
            float: Fiat value
        """
        try:
            from lib.btc_price_api import BitcoinPriceAPI
            
            # Create temporary config with the wallet-specific currency
            temp_config = dict(self.config)
            temp_config['btc_price_currency'] = fiat_currency
            
            price_api = BitcoinPriceAPI(temp_config)
            price_data = price_api.fetch_btc_price()

            # Format price_data as human-friendly string
            if price_data and isinstance(price_data, dict):
                price_str = (
                    f"Price: {price_data.get('price_in_selected_currency', 'N/A')} {price_data.get('currency', '')} | "
                    f"USD: {price_data.get('usd_price', 'N/A')} | "
                    f"Moscow Time: {price_data.get('moscow_time', 'N/A')}"
                )
            else:
                price_str = str(price_data)
            if price_data and 'error' not in price_data:
                price = price_data.get('price_in_selected_currency', 0)
                if price and price > 0:
                    result = btc_amount * price
                    return result
                else:
                    print(f"⚠️ Price data issue: received price={price}, unable to calculate conversion")
                    return 0.0
            else:
                error_msg = price_data.get('error', 'Unknown error') if price_data else 'No price data returned'
                print(f"❌ Price API error: {error_msg}")
                return 0.0
        except Exception as e:
            print(f"❌ Fiat conversion error: {e}")
            traceback.print_exc()
            return 0.0
    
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
                cache_file = f"cache/optimized_balance_cache.json"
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
                cache_file = f"cache/optimized_balance_cache.json"
                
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
        - Full scan cached for configurable days (default: 50 days)
        - During cache validity: only monitor funded addresses + next N addresses (default: 5)
        - Trigger full rescan if any monitored address balance changes
        - Reset cache timer after successful full rescan
        
        Args:
            xpub: Extended public key (xpub/zpub)
            startup_mode: If True, use cached data only
            
        Returns:
            Balance in BTC
        """
        try:
            # Check if optimized monitoring is enabled
            # if not self.config.get('enable_optimized_balance_monitoring', True):
            #     print(f"⚙️ [STANDARD] Optimized monitoring disabled - using standard method")
            #     return self.get_xpub_balance(xpub, startup_mode)
            
            
            # Get configuration values
            cache_days = 50
            buffer_addresses = 5
            
            # Load optimized cache
            cache_data = self._load_optimized_balance_cache(xpub)
            current_time = time.time()
            cache_valid_seconds = cache_days * 24 * 60 * 60  # Convert days to seconds
            
            # Initialize fresh_addresses_found flag
            fresh_addresses_found = False
            
            # Check if we have a valid full scan cache
            if cache_data and (current_time - cache_data.get('last_full_scan', 0)) < cache_valid_seconds:
                # cache_age_days = (current_time - cache_data['last_full_scan']) / (24 * 60 * 60)
                
                # Check if we have fresh address data from gap limit that might invalidate balance cache
                # This check should happen BEFORE monitoring, regardless of startup_mode
                total_balance = cache_data.get('total_balance', 0.0)
                cached_address_count = cache_data.get('final_address_count', 0)
                
                # A newer address list than the balance was summed over means
                # the balance predates addresses the scan now covers.
                cached_addresses = self._get_cached_address_list(xpub)
                if cached_addresses:
                    scanned = len(cached_addresses)
                    if scanned > cached_address_count:
                        fresh_addresses_found = True
                        print(f"⚙️ [BALANCE] Fresh gap limit data found ({_count(scanned, 'address', 'addresses')} vs {cached_address_count} in balance cache) - full rescan needed")
                    # A 0 BTC cache built over a different address range
                    # than the current gap limit scan is stale: an empty
                    # wallet's bootstrap search derives far more addresses
                    # than the scan that follows its first deposit.
                    elif total_balance == 0.0 and scanned != cached_address_count:
                        fresh_addresses_found = True
                        print(f"⚙️ [BALANCE] Balance cache shows 0 BTC over {cached_address_count} addresses, gap limit now covers {_count(scanned, 'address', 'addresses')} - full rescan needed")
                
                # In startup mode, check if cache is still valid for balance calculation
                if startup_mode:
                    # Only use cached balance if NO fresh address data found AND balance > 0
                    if not fresh_addresses_found and total_balance > 0.0:
                        print(f"🚀 [STARTUP] Using cached balance for {xpub[:20]}...: {total_balance:.8f} BTC")
                        return total_balance
                    # Fall through to full scan section
                
                # Get monitoring addresses (funded + next N) and cached balances
                monitoring_addresses = cache_data.get('monitoring_addresses', [])
                cached_balances = cache_data.get('address_balances', {})
                
                # Only do optimized monitoring if NO fresh addresses found (regardless of startup_mode)
                if not fresh_addresses_found and monitoring_addresses:
                    
                    # Check if any monitored address balance has changed
                    balance_changed = False
                    bootstrap_expansion_needed = False
                    current_monitored_balances = {}
                    
                    # Get the current address range info for expansion detection
                    total_derived = cache_data.get('final_address_count', len(monitoring_addresses))
                    last_batch_start = max(0, ((total_derived - 1) // 20) * 20)  # Start of last batch
                    
                    # The lookups may come back in any order, so an address's
                    # place in the derived list has to be looked up, not counted.
                    position = {addr: i for i, addr in enumerate(monitoring_addresses)}
                    to_check, next_cursor = self._poll_slice(
                        monitoring_addresses,
                        [a for a, b in cached_balances.items() if b and b > 0],
                        int(cache_data.get('monitor_cursor', 0) or 0))
                    for addr, current_balance in self._iter_address_balances(
                            to_check, strict=True):
                        if current_balance is None:
                            # Unreachable is not 0 BTC: keep the cached total and
                            # check again on the next scan.
                            total_balance = cache_data.get('total_balance', 0.0)
                            print(f"⚠️ [EXTENDED] Could not check monitored addresses - keeping cached balance {total_balance:.8f} BTC")
                            return total_balance
                        current_monitored_balances[addr] = current_balance
                        cached_balance = cached_balances.get(addr, 0.0)
                        
                        if abs(current_balance - cached_balance) > 0.00000001:  # 1 satoshi precision
                            print(f"⚙️ [EXTENDED] Balance change detected on {addr[:10]}...{addr[-10:]}: {cached_balance:.8f} → {current_balance:.8f} BTC")
                            balance_changed = True
                            
                            # Check if this address is in the last batch (trigger bootstrap expansion)
                            address_index = position.get(addr, 0)
                            if address_index >= last_batch_start:
                                print(f"🚀 [EXPANSION] Transaction detected in last batch (index ~{address_index}) - bootstrap expansion needed!")
                                bootstrap_expansion_needed = True
                            break
                    
                    if not balance_changed:
                        # All monitored addresses unchanged - return cached total
                        total_balance = cache_data.get('total_balance', 0.0)
                        # Remember what the rotation has covered, and the
                        # balances it saw, so the next block carries on from
                        # here instead of re-checking the same addresses.
                        if next_cursor != cache_data.get('monitor_cursor'):
                            cache_data['monitor_cursor'] = next_cursor
                            merged = dict(cached_balances)
                            merged.update(current_monitored_balances)
                            cache_data['address_balances'] = merged
                            self._save_optimized_balance_cache(xpub, cache_data)
                        cache_days_remaining = ((cache_valid_seconds - (current_time - cache_data['last_full_scan'])) / (24 * 60 * 60))
                        print(f"✅ [EXTENDED] Cached balance valid: {total_balance:.8f} BTC (expires in {cache_days_remaining:.1f} days)")
                        return total_balance
                    else:
                        if bootstrap_expansion_needed:
                            print(f"⚙️ [EXPANSION] Transaction in last batch detected - triggering bootstrap expansion!")
                            # Clear the address list so the rescan re-derives
                            # with an extended range instead of reusing it.
                            self._invalidate_cached_addresses(xpub)
                            print(f"🗑️ [EXPANSION] Cleared cached addresses to trigger bootstrap expansion")
                        print(f"⚙️ [EXTENDED] Balance change detected - triggering full rescan")
            
            # If in startup mode and no valid cache AND no fresh addresses, return 0 to avoid blocking startup
            if startup_mode and not fresh_addresses_found:
                print(f"🚀 [STARTUP] No cached balance available for {xpub[:20]}... - returning 0 to avoid blocking startup")
                return 0.0
                
            # Perform full scan (either first run, cache expired, or balance change detected)
            
            # Get all addresses using gap limit detection - force gap limit for comprehensive scanning
            if self.enable_gap_limit:
                print(f"👁️ [BALANCE] Using gap limit detection for comprehensive balance scan...")
                start_time = time.time()
                addresses = self.get_xpub_addresses(xpub, startup_mode=False)
                scan_time = time.time() - start_time
                print(f"👁️ [BALANCE] Gap limit scan completed in {scan_time:.1f}s → {_count(len(addresses), 'address', 'addresses')}")
                
            else:
                addresses = self.get_xpub_addresses(xpub, startup_mode=False)
            if not addresses:
                print(f"⚠️ No addresses derived for {xpub[:20]}...")
                return 0.0
            
            # Calculate balances for all addresses
            address_balances = {}
            funded_addresses = []
            failed_addresses = []
            total_balance = 0.0
            previous_total = cache_data.get('total_balance') if cache_data else None

            print(f"🚀 [BALANCE] Scanning {_count(len(addresses), 'address', 'addresses')} for XPUB balance calculation...")

            scanned = 0
            self._report_scan_progress(xpub, 0.0, 0, 0, False, total=len(addresses))
            for address, balance in self._iter_address_balances(addresses, strict=True):
                scanned += 1
                if balance is None:
                    failed_addresses.append(address)
                    continue
                address_balances[address] = balance
                try:
                    balance_float = float(balance)
                except (ValueError, TypeError):
                    print(f"⚠️ Non-numeric balance for address {address}: {balance}")
                    balance_float = 0.0
                if balance_float > 0:
                    print(f"💰 [BALANCE] Found balance: {address[:10]}...{address[-10:]} = {balance_float:.8f} BTC")
                    funded_addresses.append(address)
                    total_balance += balance_float
                    # Every find moves the figure, so every find is reported.
                    self._report_scan_progress(xpub, total_balance, scanned,
                                               len(funded_addresses), False,
                                               total=len(addresses))
                elif scanned % 10 == 0:
                    # Otherwise often enough that the row shows progress.
                    self._report_scan_progress(xpub, total_balance, scanned,
                                               len(funded_addresses), False,
                                               total=len(addresses))

            if failed_addresses:
                # A partial sum would be cached as the balance for 50 days.
                # Cache nothing and let the next scan try again.
                print(f"⚠️ [BALANCE] {_count(len(failed_addresses), 'address', 'addresses')} could not be checked - balance cache left unchanged, retrying next scan")
                if previous_total is not None:
                    print(f"   Keeping previous balance {previous_total:.8f} BTC")
                    self._report_scan_progress(xpub, previous_total, scanned,
                                               len(funded_addresses), True,
                                               total=len(addresses))
                    return previous_total
                print(f"   No previous balance - showing partial result {total_balance:.8f} BTC")
                self._report_scan_progress(xpub, total_balance, scanned,
                                           len(funded_addresses), True,
                                           total=len(addresses))
                return total_balance

            # Sort addresses by derivation index to determine monitoring range
            address_list = self._addresses_in_derivation_order(xpub, addresses)
            
            # Monitoring watches every derived address of a funded wallet,
            # whatever each one's history. An address used before and empty now
            # can be paid again - a payer reusing an old invoice, or the owner
            # handing the same address out twice - and between full scans this
            # watch is the only thing that would notice.
            #
            # Which addresses those are is decided from the balances the scan
            # just fetched. Asking the server again, per address, to sort them
            # into used and never-used bought nothing that changes the outcome
            # and doubled both the time a scan takes and the number of times
            # the wallet's addresses are named to whoever answers.
            monitoring_addresses = []
            total_derived = len(address_list)
            last_batch_start = max(0, ((total_derived - 1) // 20) * 20)  # Start of last batch
            funded_count = sum(1 for a in address_list if address_balances.get(a, 0.0) > 0)

            if funded_count and total_derived:
                monitoring_addresses = list(address_list)
                print(f"📍 Monitoring {_count(len(monitoring_addresses), 'address', 'addresses')}")
                print(f"   💰 Funded: {funded_count}")
                print(f"   ⭕ Empty: {total_derived - funded_count} (watched for incoming payments)")
                print(f"   🎯 Last batch: indices {last_batch_start}-{total_derived-1} (monitoring for new transactions)")
            else:
                # Nothing funded to follow: watch where a first payment would
                # land instead of every address the bootstrap search covered.
                monitoring_addresses = self._first_batch_of_each_chain(xpub, address_list)
                print(f"📍 No funded addresses - monitoring {_count(len(monitoring_addresses), 'address', 'addresses')} from the head of each chain")
            
            # Save optimized cache with extended monitoring info
            cache_data = {
                'last_full_scan': current_time,
                'total_balance': total_balance,
                'monitoring_addresses': monitoring_addresses,
                'monitor_cursor': 0,
                'address_balances': address_balances,
                'scan_address_count': len(addresses),
                'funded_address_count': len(funded_addresses),
                'cache_days': cache_days,
                'buffer_addresses': buffer_addresses,
                'final_address_count': len(addresses),  # Total derived addresses from bootstrap
                'extended_monitoring': True,  # Flag indicating extended monitoring is active
                'monitoring_strategy': 'extended_with_last_batch'  # Strategy description
            }
            
            self._save_optimized_balance_cache(xpub, cache_data)
            
            # The gap limit has been satisfied, so this figure is the wallet's
            # balance rather than a running total: the page can stop waiting.
            self._report_scan_progress(xpub, total_balance, len(addresses),
                                       len(funded_addresses), True,
                                       total=len(addresses))
            print(f"✅ [BALANCE] Final balance calculation complete for {xpub[:20]}...")
            print(f"   💾 Total addresses scanned: {len(addresses)}")
            print(f"   💰 Addresses with balance: {len(funded_addresses)}")
            print(f"   💾 Total balance found: {total_balance:.8f} BTC")
            if funded_addresses:
                print(f"   🏆 Funded addresses:")
                for addr in funded_addresses[:5]:  # Show first 5
                    balance = address_balances.get(addr, 0)
                    print(f"      {addr[:10]}...{addr[-10:]} = {balance:.8f} BTC")
                if len(funded_addresses) > 5:
                    print(f"      ... and {len(funded_addresses) - 5} more")
            
            return total_balance
            
        except Exception as e:
            print(f"⚠️ Error in optimized balance calculation: {e}")
            # Fallback to regular balance calculation
            return self.get_xpub_balance(xpub, startup_mode)
    
    def _save_address_cache(self) -> bool:
        """Save address derivation cache to file."""
        if hasattr(self, 'secure_cache_manager') and SECURE_CACHE_AVAILABLE:
            # Use secure cache manager
            return self.secure_cache_manager.save_cache(self.address_cache)
        else:
            print(f"❌ Secure cache manager not available - cannot save cache")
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
    
    def get_cache_stats(self) -> Dict:
        """Get address derivation cache statistics."""
        total_entries = len(self.address_cache)
        total_addresses = sum(len(entry["addresses"]) for entry in self.address_cache.values())
        
        if total_entries > 0:
            total_derivation_time = sum(entry.get("derivation_time", 0) for entry in self.address_cache.values())
            avg_derivation_time = total_derivation_time / total_entries
            
            # Calculate cache file size
            cache_size = 0
            if os.path.exists(self.cache_file):
                cache_size = os.path.getsize(self.cache_file)
        else:
            total_derivation_time = 0
            avg_derivation_time = 0
            cache_size = 0
        
        return {
            "total_entries": total_entries,
            "total_addresses": total_addresses,
            "total_derivation_time": total_derivation_time,
            "avg_derivation_time": avg_derivation_time,
            "cache_file_size": cache_size,
            "cache_file": self.cache_file
        }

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

        try:
            url = f"{self.base_url}/address/{address}"
            # Use reasonable timeout (30s) to allow for server load, widened
            # over Tor where reaching the host costs a circuit build first.
            response = self.session.get(
                url, timeout=mempool_request_timeout(30, self.mempool_proxies),
                # Per request rather than the session's copy, so a circuit
                # rotation reaches a session built once at construction.
                proxies=proxies if proxies is not None else apply_tor_identity(self.mempool_proxies),
                verify=self.mempool_verify_ssl)
            response.raise_for_status()
            data = response.json()
            
            # Confirmed and unconfirmed together, which is the balance a
            # wallet app shows: an incoming payment still in the mempool is
            # already part of what this wallet holds, and a pending spend is
            # already gone from it.
            return (_net_sats(data.get('chain_stats'))
                    + _net_sats(data.get('mempool_stats'))) / 1e8
        except requests.exceptions.ReadTimeout as e:
            print(f"⚠️ Timeout fetching balance for {address[:10]}... - skipping")
            if strict:
                raise BalanceFetchError(address) from e
            return 0.0
        except Exception as e:
            if isinstance(e, requests.exceptions.HTTPError) and e.response.status_code == 504:
                print(f"🚨 SERVER ERROR 504: Gateway Timeout for {address[:10]}... - Your Mempool server is overloaded or unreachable.")
            else:
                print(f"⚠️ Error fetching balance for address {address}: {e}")
            
            if isinstance(e, requests.exceptions.HTTPError):
                print(f"   Status Code: {e.response.status_code}")
                print(f"   Response: {e.response.text[:200]}")
            if strict:
                raise BalanceFetchError(address) from e
            return 0.0

    def get_address_usage_info(self, address: str, proxies: Optional[Dict] = None) -> Dict:
        """
        Get detailed usage information for a single address.
        
        Args:
            address: Bitcoin address
            
        Returns:
            Dict with usage information
        """
        # Validate address format before making request
        if not self.address_derivation.validate_address(address):
            print(f"⚠️ Invalid address format detected: {address} - skipping network request")
            return {
                'address': address,
                'current_balance': 0,
                'total_received': 0,
                'total_spent': 0,
                'tx_count': 0,
                'was_ever_used': False,
                'is_spent_address': False
            }

        try:
            url = f"{self.base_url}/address/{address}"
            # Use reasonable timeout (30s) to allow for server load, widened
            # over Tor where reaching the host costs a circuit build first.
            response = self.session.get(
                url, timeout=mempool_request_timeout(30, self.mempool_proxies),
                # Per request rather than the session's copy, so a circuit
                # rotation reaches a session built once at construction.
                proxies=proxies if proxies is not None else apply_tor_identity(self.mempool_proxies),
                verify=self.mempool_verify_ssl)
            response.raise_for_status()
            data = response.json()
            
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
        except requests.exceptions.ReadTimeout:
            print(f"⚠️ Timeout fetching usage for {address[:10]}... - skipping (likely invalid/unused)")
            return {
                'address': address,
                'current_balance': 0,
                'total_received': 0,
                'total_spent': 0,
                'tx_count': 0,
                'was_ever_used': False,
                'is_spent_address': False
            }
        except Exception as e:
            if isinstance(e, requests.exceptions.HTTPError) and e.response.status_code == 504:
                print(f"🚨 SERVER ERROR 504: Gateway Timeout for {address[:10]}... - Your Mempool server is overloaded or unreachable.")
            else:
                print(f"⚠️ Error fetching usage info for address {address}: {e}")
            
            if isinstance(e, requests.exceptions.HTTPError):
                print(f"   Status Code: {e.response.status_code}")
                print(f"   Response: {e.response.text[:200]}")
            elif isinstance(e, requests.exceptions.SSLError):
                print(f"   🔐 SSL Error: Try setting 'mempool_verify_ssl': false in config.json")
            return {
                'address': address,
                'current_balance': 0,
                'total_received': 0,
                'total_spent': 0,
                'tx_count': 0,
                'was_ever_used': False,
                'is_spent_address': False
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
        
        Args:
            xpub: Extended public key
            chain: AddressDerivation.CHAIN_RECEIVE or CHAIN_CHANGE
            bootstrap: Whether to expand the search until funds are found
            progress: Running balance, funded count and addresses checked for
                the whole key, updated and announced as each batch comes back
            
        Returns:
            Tuple of (addresses_with_indices, final_derivation_count)
        """
        
        # Get initial derivation count from config
        initial_count = INITIAL_CHAIN_DERIVATION
        current_count = initial_count
        
        # What earlier chains of this key already derived, so the count the
        # row is given keeps rising instead of restarting at the second chain.
        chain_base = progress.get('derived', 0) if progress else 0
        chain_label = 'receive' if chain == AddressDerivation.CHAIN_RECEIVE else 'change'
        if PRIVACY_UTILS_AVAILABLE:
            masked_xpub = BitcoinPrivacyMasker.mask_xpub(xpub)
            print(f"👁️ Gap limit detection for {masked_xpub} {chain_label} chain (gap: {self.gap_limit})")
        else:
            print(f"👁️ Gap limit detection for {xpub[:20]}... {chain_label} chain (gap: {self.gap_limit})")

        # Store all address information across iterations
        bootstrap_complete = False
        all_addresses_info = {}  # address -> (index, usage_info)
        addresses_with_indices = []  # Accumulated addresses across iterations
        last_derived_count = 0  # Track how many addresses we've already derived

        if bootstrap:
            
            while not bootstrap_complete:
                # Only derive NEW addresses that we haven't derived yet
                if current_count > last_derived_count:
                    if last_derived_count == 0:
                        # First iteration - derive initial batch
                        new_addresses_batch = self.address_derivation.derive_addresses(
                            xpub, current_count, chain=chain)
                        addresses_with_indices = new_addresses_batch
                    else:
                        # Subsequent iterations - derive only the additional addresses needed
                        increment_needed = current_count - last_derived_count
                        new_addresses_batch = self.address_derivation.derive_addresses_range(
                            xpub, last_derived_count, current_count, chain=chain)
                        addresses_with_indices.extend(new_addresses_batch)
                    last_derived_count = current_count
                
                # Extract NEW addresses that were just derived (only the ones not yet processed)
                new_addresses = []
                for address, index in addresses_with_indices:
                    if address not in all_addresses_info:
                        new_addresses.append((address, index))
                
                if new_addresses:
                    # Extract just the NEW addresses for batch processing
                    new_addresses_only = [addr for addr, idx in new_addresses]
                    
                    # Use batch processing for better performance on NEW addresses only
                    print(f"   💾 Batch checking {len(new_addresses_only)} NEW addresses (indices {new_addresses[0][1]}-{new_addresses[-1][1]}) for usage history...")
                    batch_usage_list = self.get_batch_address_usage_info(new_addresses_only, batch_size=20)
                    
                    # Convert list to dict for easier lookup
                    batch_usage_info = {}
                    for i, address in enumerate(new_addresses_only):
                        if i < len(batch_usage_list):
                            batch_usage_info[address] = batch_usage_list[i]
                    
                    # Store new address information
                    for address, index in new_addresses:
                        usage_info = batch_usage_info.get(address, {
                            'current_balance': 0, 
                            'was_ever_used': False,
                            'total_received': 0
                        })
                        all_addresses_info[address] = (index, usage_info)

                    if progress is not None:
                        progress['derived'] = chain_base + len(addresses_with_indices)
                    self._note_scan_batch(xpub, new_addresses,
                                          all_addresses_info, progress)
                
                # Analyze ALL addresses (existing + new) for summary, but only display NEW ones
                positive_balance_count = 0
                ever_used_count = 0
                total_balance_found = 0
                
                if new_addresses:
                    print(f"   📋 Addresses {new_addresses[0][1]}-{new_addresses[-1][1]}:")

                    for address, index in new_addresses:
                        _, usage_info = all_addresses_info[address]

                        balance = usage_info['current_balance']
                        ever_used = usage_info.get('was_ever_used', False) or usage_info.get('total_received', 0) > 0

                        if balance > 0:
                            if PRIVACY_UTILS_AVAILABLE:
                                masked_address = BitcoinPrivacyMasker.mask_address(address)
                                print(f"   💰 Address {index:2d}: {masked_address} = {balance:.8f} BTC (ACTIVE)")
                            else:
                                print(f"   💰 Address {index:2d}: {address[:20]}... = {balance:.8f} BTC (ACTIVE)")
                        elif ever_used:
                            if PRIVACY_UTILS_AVAILABLE:
                                masked_address = BitcoinPrivacyMasker.mask_address(address)
                                print(f"   📝 Address {index:2d}: {masked_address} = 0.00000000 BTC (USED IN PAST)")
                            else:
                                print(f"   📝 Address {index:2d}: {address[:20]}... = 0.00000000 BTC (USED IN PAST)")
                        else:
                            if PRIVACY_UTILS_AVAILABLE:
                                masked_address = BitcoinPrivacyMasker.mask_address(address)
                                print(f"   ⭕ Address {index:2d}: {masked_address} = 0.00000000 BTC (NEVER USED)")
                            else:
                                print(f"   ⭕ Address {index:2d}: {address[:20]}... = 0.00000000 BTC (NEVER USED)")
                
                # Calculate totals from ALL addresses processed so far
                for address, (index, usage_info) in all_addresses_info.items():
                    balance = usage_info['current_balance']
                    ever_used = usage_info.get('was_ever_used', False) or usage_info.get('total_received', 0) > 0
                    
                    if balance > 0:
                        positive_balance_count += 1
                        total_balance_found += balance
                    elif ever_used:
                        ever_used_count += 1
                
                # Check gap limit: Are any of the last [gap_limit] addresses ever used?
                if len(addresses_with_indices) >= self.gap_limit:
                    last_addresses = addresses_with_indices[-self.gap_limit:]
                    used_in_last_batch = 0
                    
                    for address, index in last_addresses:
                        if address in all_addresses_info:
                            _, usage_info = all_addresses_info[address]
                            ever_used = usage_info.get('was_ever_used', False) or usage_info.get('total_received', 0) > 0
                            if ever_used:
                                used_in_last_batch += 1
                    
                    print(f"   💾 Gap check: {used_in_last_batch}/{self.gap_limit} used in last {self.gap_limit} | Total: {positive_balance_count} active, {ever_used_count} past, {len(all_addresses_info)} scanned")
                    
                    total_used_addresses = positive_balance_count + ever_used_count
                    
                    if used_in_last_batch == 0:
                        # Gap limit satisfied, but check if we've found ANY used addresses during bootstrap
                        if total_used_addresses > 0:
                            print(f"   ✅ Gap limit satisfied — {total_used_addresses} used addresses found, {self.gap_limit} consecutive unused")
                            bootstrap_complete = True
                        else:
                            # No used addresses found yet - continue bootstrap search up to max limit
                            if current_count >= self.bootstrap_max_addresses:
                                print(f"   ⚠️ Bootstrap complete — no used addresses found (scanned {self.bootstrap_max_addresses})")
                                bootstrap_complete = True
                            else:
                                current_count += self.bootstrap_increment
                    else:
                        current_count += self.bootstrap_increment
                        
                        # Safety limit for bootstrap
                        if current_count > self.bootstrap_max_addresses:
                            print(f"   ⚠️ Bootstrap safety limit reached at {_count(current_count, 'address', 'addresses')}")
                            print(f"   ⚠️ Proceeding with current addresses found")
                            bootstrap_complete = True
                else:
                    # Not enough addresses for gap limit check yet
                    print(f"   ⚙️ Need more addresses for gap limit check → expanding by {self.bootstrap_increment}")
                    current_count += self.bootstrap_increment
                    
                    # Safety limit
                    if current_count > self.bootstrap_max_addresses:
                        print(f"   ⚠️ Bootstrap safety limit reached at {_count(current_count, 'address', 'addresses')}")
                        bootstrap_complete = True
        else:
            print(f"⏭️ Bootstrap search disabled - using standard gap limit logic")
            
            # Standard gap limit detection when bootstrap is disabled
            while True:
                # Derive addresses for current count
                addresses_with_indices = self.address_derivation.derive_addresses(
                    xpub, current_count, chain=chain)
                
                # Only check NEW addresses that haven't been processed yet
                new_addresses = []
                for address, index in addresses_with_indices:
                    if address not in all_addresses_info:
                        new_addresses.append((address, index))
                
                if new_addresses:
                    # Check usage for NEW addresses only
                    print(f"   💾 Checking {len(new_addresses)} NEW addresses (indices {new_addresses[0][1]}-{new_addresses[-1][1]}) for usage...")
                    
                    # Asked through the batch helper, which is where the
                    # policy for these lookups lives: many at once against an
                    # instance the user has confirmed is their own, and against
                    # any other one at a time, spaced apart, each on a Tor
                    # circuit of its own. Asking here directly took neither
                    # part of that - a fixed pause between every address
                    # whoever was answering, and no circuit isolation at all,
                    # so a public instance saw the whole set arrive as one
                    # client's. The change chain always comes through here,
                    # since bootstrap expansion is a receive-chain measure.
                    new_addresses_only = [addr for addr, _ in new_addresses]
                    batch_usage_list = self.get_batch_address_usage_info(new_addresses_only)
                    for i, (address, index) in enumerate(new_addresses):
                        usage_info = (batch_usage_list[i]
                                      if i < len(batch_usage_list) and batch_usage_list[i]
                                      else {'current_balance': 0,
                                            'was_ever_used': False,
                                            'total_received': 0})
                        all_addresses_info[address] = (index, usage_info)

                    if progress is not None:
                        progress['derived'] = chain_base + len(addresses_with_indices)
                    self._note_scan_batch(xpub, new_addresses,
                                          all_addresses_info, progress)
                
                # Check gap limit: Are any of the last [gap_limit] addresses used?
                if len(addresses_with_indices) >= self.gap_limit:
                    last_addresses = addresses_with_indices[-self.gap_limit:]
                    
                    # Check usage for last addresses
                    used_in_last_batch = 0
                    for address, index in last_addresses:
                        if address in all_addresses_info:
                            _, usage_info = all_addresses_info[address]
                            # Use consistent logic: check both was_ever_used and total_received
                            ever_used = usage_info.get('was_ever_used', False) or usage_info.get('total_received', 0) > 0
                            if ever_used:
                                used_in_last_batch += 1
                    
                    if used_in_last_batch > 0:
                        # Found usage in last batch → derive more
                        print(f"   ⚙️ Found {used_in_last_batch}/{self.gap_limit} used addresses in last batch → deriving {self.derivation_increment} more")
                        current_count += self.derivation_increment
                        
                        # Safety limit for standard phase
                        if current_count > 500:
                            print(f"   ⚠️ Standard phase safety limit reached at {_count(current_count, 'address', 'addresses')}")
                            break
                    else:
                        # No usage in last batch → gap limit satisfied
                        print(f"   ✅ Gap limit satisfied - no usage in last {self.gap_limit} addresses")
                        break
                else:
                    # Not enough addresses to check gap limit
                    print(f"   ✅ Gap limit satisfied - only {_count(len(addresses_with_indices), 'address', 'addresses')} derived")
                    break

        # Convert stored address info back to the expected format (address, index) tuples
        final_addresses = []
        for address, (index, usage_info) in sorted(all_addresses_info.items(), key=lambda x: x[1][0]):
            final_addresses.append((address, index))
        
        # Warn if no addresses were derived (shouldn't happen)
        if not final_addresses:
            print(f"⚠️ WARNING: No addresses were derived from XPUB - this might indicate a problem")
            # Fallback to basic derivation
            final_addresses = self.address_derivation.derive_addresses(xpub, 20, chain=chain)
            current_count = 20
        
        # Report final results with detailed summary
        total_addresses = len(final_addresses)
        positive_balance_addresses = sum(1 for _, (_, info) in all_addresses_info.items() if info.get('current_balance', 0) > 0)
        used_addresses = sum(1 for _, (_, info) in all_addresses_info.items() if info.get('was_ever_used', False) or info.get('total_received', 0) > 0)
        
        print(f"💾 Gap limit result: {_count(total_addresses, 'address', 'addresses')} scanned, {positive_balance_addresses} with balance, {used_addresses} ever used")
        
        return final_addresses, current_count
    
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

    def _parse_wallet_entries(self) -> Tuple[List[Dict], List[str], List[str]]:
        """
        Parse wallet entries from secure config, supporting both old and new format.
        
        Returns:
            Tuple of (entries_with_comments, user_addresses, user_xpubs)
        """
        # Try new format first (with comments) from secure config
        wallet_entries_with_comments = []
        
        if self.secure_config_manager:
            try:
                secure_config = self.secure_config_manager.load_secure_config()
                if secure_config:
                    wallet_entries_with_comments = secure_config.get("wallet_balance_addresses_with_comments", [])
            except Exception as e:
                print(f"⚠️ Error loading secure config for comments: {e}")
        
        # Fallback to regular config for comments format
        if not wallet_entries_with_comments:
            wallet_entries_with_comments = []

        if wallet_entries_with_comments:
            # New format with comments
            user_addresses = []
            user_xpubs = []
            
            for entry in wallet_entries_with_comments:
                if isinstance(entry, dict) and "address" in entry:
                    address = entry["address"]
                    if address.lower().startswith(EXTENDED_KEY_PREFIXES):
                        user_xpubs.append(address)
                    else:
                        user_addresses.append(address)
                else:
                    # Fallback for malformed entries
                    if isinstance(entry, str):
                        if entry.lower().startswith(EXTENDED_KEY_PREFIXES):
                            user_xpubs.append(entry)
                        else:
                            user_addresses.append(entry)
            
            return wallet_entries_with_comments, user_addresses, user_xpubs
        
        # Fallback to old format (simple list) from secure config
        wallet_entries = self._get_secure_wallet_entries()
        
        # Convert to new format for compatibility
        entries_with_comments = []
        user_addresses = []
        user_xpubs = []
        
        for entry in wallet_entries:
            if isinstance(entry, str):
                # Auto-detect type
                entry_type = "xpub" if entry.lower().startswith(EXTENDED_KEY_PREFIXES) else "address"
                
                entries_with_comments.append({
                    "address": entry,
                    "comment": f"Imported {entry_type}",
                    "type": entry_type
                })
                
                if entry.lower().startswith(EXTENDED_KEY_PREFIXES):
                    user_xpubs.append(entry)
                else:
                    user_addresses.append(entry)
        
        return entries_with_comments, user_addresses, user_xpubs
    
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
            import concurrent.futures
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
    
    def fetch_wallet_balances(self, startup_mode: bool = False, current_block: int = None) -> Optional[Dict[str, Union[str, float, int, List]]]:
        """
        Fetch wallet balances with deduplication to avoid double-counting addresses.
        Includes conflict detection to prevent manually added addresses that are also
        derived from XPUB/ZPUB keys.
        
        Args:
            startup_mode (bool): If True, use cached data only and skip expensive gap limit detection
            current_block (int): Current block height - used to prevent scanning same block multiple times
        
        Returns:
            Dict containing:
            - addresses: List of individual address balances
            - xpubs: List of XPUB wallet balances  
            - total_btc: Total balance in BTC
            - total_fiat: Total balance in fiat (if enabled)
            - fiat_currency: Fiat currency used
            - unit: Display unit (BTC/sats)
            - duplicates_removed: Count of duplicate addresses removed
            - error: Error message if fetch failed or conflicts detected
            - conflicts: Conflict details if present
        """
        # Use lock to prevent concurrent balance fetching
        if not self._fetch_lock.acquire(blocking=False):
            print("⏳ Wallet balance fetch already in progress, skipping duplicate request")
            return {"error": "Balance fetch in progress"}
        
        try:
            # Check block-based debouncing (prevent scanning same block multiple times)
            if current_block and self._last_scanned_block == current_block:
                print(f"⏸️ Wallet already scanned for block {current_block}, skipping duplicate scan")
                return {"error": f"Already scanned block {current_block}"}
            
            # Update last scanned block
            if current_block:
                self._last_scanned_block = current_block
                print(f"📊 Starting wallet scan for new block {current_block}")
            
            # Parse wallet entries (supports both old and new format)
            entries_with_comments, user_addresses, user_xpubs = self._parse_wallet_entries()
            
            if not entries_with_comments:
                # Zero configured entries is a real result, not a failure: the
                # balance of nothing is nothing. Returning early without saying
                # so left the last non-empty scan in the cache, and every reader
                # of get_cached_wallet_balances - the config preview above all -
                # kept serving that stale total for as long as the cache lived.
                # Same keys as a successful scan below: readers take the cache as
                # a complete result once it carries no error, so a short dict
                # crashes whichever consumer reaches for a field it dropped.
                self.update_cache({
                    "addresses": [],
                    "xpubs": [],
                    "total_btc": 0.0,
                    "total_fiat": 0.0,
                    "fiat_currency": self.config.get("wallet_balance_currency", "EUR"),
                    "unit": self.config.get("wallet_balance_unit", "BTC"),
                    "duplicates_removed": 0,
                    "show_fiat": True,
                })
                return {"error": "No wallet addresses, XPUBs, or ZPUBs configured"}
            
            print(f"📊 Wallet scan: {_count(len(user_xpubs), 'extended key')}, "
                  f"{_count(len(user_addresses), 'address', 'addresses')}")
            
            # 1. Ask about the plain addresses first. Each costs one lookup,
            # while deriving an extended key's addresses can run for minutes
            # against an instance that paces them, so a one-call row settles
            # ahead of that work rather than waiting on it.
            # Each is reported as it settles, keyed by the address itself: the
            # balance broadcast at the end carries only the funded ones and is
            # matched to rows by the key they carry, so an address sitting at
            # zero appears in nothing that would otherwise unmark its row.
            address_balance_by_addr = {}
            for address in user_addresses:
                balance = self.get_address_balance(address)
                address_balance_by_addr[address] = balance
                self._report_scan_progress(address, balance, 1,
                                           1 if balance > 0 else 0, True, total=1)

            # Extract simple list for conflict detection (backwards compatibility)
            simple_wallet_list = [entry["address"] if isinstance(entry, dict) else entry for entry in entries_with_comments]

            # Checked after the single-call rows have reported. Detection
            # derives every extended key in full to see which addresses it
            # covers, and that derivation is the slow part of a scan - so it
            # runs behind the plain lookups, which each cost one call and
            # otherwise wait on work that has nothing to do with them. It still
            # runs before any balance is totalled, which is what it guards.
            conflicts = self.detect_address_conflicts(simple_wallet_list)
            if conflicts and conflicts.get("has_conflicts"):
                return {"error": conflicts["error_message"], "conflicts": conflicts}

            # 2. Fetch all addresses from all XPUBs/ZPUBs
            all_xpub_addresses = set()
            for xpub in user_xpubs:
                xpub_addresses = self.get_xpub_addresses(xpub)
                all_xpub_addresses.update(xpub_addresses)
            
            # 3. Filter out duplicate addresses that belong to any XPUB/ZPUB  
            filtered_addresses = [addr for addr in user_addresses if addr not in all_xpub_addresses]
            duplicates_count = len(user_addresses) - len(filtered_addresses)
            
            if duplicates_count > 0:
                print(f"⚙️ Filtered out {duplicates_count} duplicate addresses already covered by XPUB/ZPUB")
            
            # 4. Keep the balances of the addresses no extended key covers
            address_balances = []
            for address in filtered_addresses:
                balance = address_balance_by_addr[address]
                if balance > 0:  # Only include addresses with positive balance
                    # Find comment for this address
                    comment = "Address"
                    for entry in entries_with_comments:
                        if isinstance(entry, dict) and entry.get("address") == address:
                            comment = entry.get("comment", "Address")
                            break
                    
                    address_balances.append({
                        "address": address,
                        "balance_btc": balance,
                        "comment": comment
                    })
            
            # 5. Fetch balances for XPUBs/ZPUBs with comments (in parallel)
            import concurrent.futures
            
            def fetch_single_xpub_balance(xpub_info):
                """Fetch balance for a single XPUB/ZPUB with error handling."""
                xpub, entries_with_comments, startup_mode = xpub_info
                try:
                    balance = self.get_optimized_xpub_balance(xpub, startup_mode=startup_mode)
                    
                    if balance > 0:  # Only include XPUBs/ZPUBs with positive balance
                        # Find comment for this XPUB
                        comment = "Hardware Wallet"
                        for entry in entries_with_comments:
                            if isinstance(entry, dict) and entry.get("address") == xpub:
                                comment = entry.get("comment", "Hardware Wallet")
                                break
                        
                        # Determine key type for display
                        key_type = "zpub" if xpub.lower().startswith("zpub") else "xpub"
                        result = {
                            "xpub": xpub,
                            "xpub_short": f"{key_type[:4]}...{xpub[-8:]}",
                            "balance_btc": balance,
                            "comment": comment
                        }
                        print(f"✅ [PARALLEL] {xpub[:20]}... completed: {balance:.8f} BTC")
                        return result
                    else:
                        print(f"⚪ [PARALLEL] {xpub[:20]}... completed: 0 BTC (no balance)")
                        return None
                except Exception as e:
                    print(f"❌ [PARALLEL] Error processing {xpub[:20]}...: {e}")
                    return None
            
            # Prepare XPUB info for parallel processing
            xpub_info_list = [(xpub, entries_with_comments, startup_mode) for xpub in user_xpubs]
            
            if len(user_xpubs) > 1:
                # Use ThreadPoolExecutor for parallel processing
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(user_xpubs), 5)) as executor:
                    # Submit all tasks
                    future_to_xpub = {executor.submit(fetch_single_xpub_balance, xpub_info): xpub_info[0] 
                                     for xpub_info in xpub_info_list}
                    
                    # Collect results as they complete
                    xpub_balances = []
                    for future in concurrent.futures.as_completed(future_to_xpub):
                        result = future.result()
                        if result:
                            xpub_balances.append(result)
                
                # Removed duplicate completion message - only shown once per complete wallet refresh
            else:
                # Single wallet - use sequential processing
                xpub_balances = []
                for xpub_info in xpub_info_list:
                    result = fetch_single_xpub_balance(xpub_info)
                    if result:
                        xpub_balances.append(result)
            
            # 5. Calculate total balance
            total_btc = (sum(addr["balance_btc"] for addr in address_balances) + 
                        sum(xpub["balance_btc"] for xpub in xpub_balances))
            
            # 6. Get fiat conversion using wallet-specific currency
            fiat_currency = self.config.get("wallet_balance_currency", "EUR")  # Use wallet-specific currency
            total_fiat = None
            
            if total_btc > 0:
                total_fiat = self._convert_to_fiat(total_btc, fiat_currency)
                # if total_fiat:
                #     print(f"✅ Conversion successful: {total_fiat:.2f} {fiat_currency}")
                # else:
                if total_fiat is None:
                    print(f"❌ Conversion failed for {fiat_currency}")
                    total_fiat = 0.0  # Set to 0 if conversion fails
            else:
                # Zero balance - show 0.00 in fiat currency
                total_fiat = 0.0
                print(f"💰 Zero balance - showing 0.00 {fiat_currency}")
            
            # 7. Determine display unit
            unit = self.config.get("wallet_balance_unit", "BTC")
            
            fetched_data = {
                "addresses": address_balances,
                "xpubs": xpub_balances,
                "total_btc": total_btc,
                "total_fiat": total_fiat,
                "fiat_currency": fiat_currency,
                "unit": unit,
                "duplicates_removed": duplicates_count,
                "show_fiat": True  # Always show fiat now that we have wallet-specific currency
            }

            self.update_cache(fetched_data)
            return fetched_data
        
        except Exception as e:
            return {"error": f"Failed to fetch wallet balances: {e}"}
        finally:
            # Always release the lock
            self._fetch_lock.release()
    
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
