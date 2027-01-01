"""The two public entry points producing the web and e-ink images from a single layout pass, including the cached-meme fast path.
"""

import os

# Info block types in their default order, with the setting that shows each.
# The donation block is not listed: it also needs a donation to show, and
# where it goes depends on the entry point.
INFO_BLOCK_SETTINGS = {
    'price': 'show_btc_price_block',
    'countdown': 'show_countdown_block',
    'halving': 'show_halving_block',
    'network': 'show_network_block',
    'difficulty': 'show_difficulty_block',
    'bitaxe': 'show_bitaxe_block',
    'wallet': 'show_wallet_balances_block',
}

NETWORK_BLOCK_TYPES = ('countdown', 'halving', 'network', 'difficulty')


def enabled_info_blocks(config):
    """The info block types switched on in the config, in default order."""
    return [t for t, setting in INFO_BLOCK_SETTINGS.items() if config.get(setting, True)]


def needs_network_stats(config, block_types=None):
    """Whether any shown block draws on network stats.

    block_types narrows the question to the blocks picked for a layout.
    """
    return any(t in NETWORK_BLOCK_TYPES and (block_types is None or t in block_types)
               for t in enabled_info_blocks(config))


class DualImageMixin:
    """The two public entry points producing the web and e-ink images from a single layout pass, including the cached-meme fast path."""

    def _fee_and_height(self, block_height, mempool_api, precached_fee):
        """The configured fee, and the height to print: the block being drawn
        whenever the caller names one, the chain tip otherwise."""
        if precached_fee and block_height is not None:
            return precached_fee.get(self.config.get("fee_parameter", "minimumFee"), 1), block_height
        fee, tip = self.get_fee_and_block_info(mempool_api)
        return fee, block_height if block_height is not None else tip

    def _wallet_block_data(self):
        """The cached balances, with their fiat value at the current price."""
        data = self.wallet_api.get_cached_wallet_balances()
        if data is None or data.get("error"):
            print("⚠️ [IMG] No cached wallet data available or error occurred, using default values")
            return {"total_btc": 0, "total_fiat": 0, "fiat_currency": "USD", "addresses": [], "xpubs": []}
        if data.get("total_btc") is not None:
            fiat = self.wallet_api._convert_to_fiat(data["total_btc"], data.get("fiat_currency", "USD"))
            # Without a price, the value of the last scan still stands.
            if fiat is not None:
                data["total_fiat"] = fiat
        return data

    def _build_info_block(self, block_type, block_height, price=None, bitaxe=None, network=None):
        """The (render function, data) entry for one block type, or None when
        it is switched off or has nothing to show."""
        if block_type == 'donation':
            donation = getattr(self, '_donation_data', None)
            if donation and self.config.get("show_donation_block", False):
                return self.render_donation_block, donation
            return None
        if not self.config.get(INFO_BLOCK_SETTINGS[block_type], True):
            return None
        if block_type == 'price':
            return self.render_btc_price_block, price or self.btc_price_api.fetch_btc_price()
        if block_type == 'countdown':
            return self.render_countdown_block, self._compute_supply_stats(block_height)
        if block_type == 'halving':
            return self.render_halving_block, self._compute_halving_stats(block_height, network)
        if block_type == 'network':
            return self.render_network_block, network or {}
        if block_type == 'difficulty':
            return self.render_difficulty_block, network or {}
        if block_type == 'bitaxe':
            return self.render_bitaxe_block, bitaxe or self.bitaxe_api.fetch_bitaxe_stats()
        return self.render_wallet_balances_block, self._wallet_block_data()

    def _render_web_and_eink(self, block_height, block_hash, mempool_api, shared_data, skip_hash_frame=False):
        """Draw both images from the same data. The e-ink image is None when
        no panel is connected."""
        self._apply_layout_settings()
        web_img = self._render_image_with_shared_data(
            block_height, block_hash, mempool_api, shared_data,
            web_quality=True, skip_hash_frame=skip_hash_frame
        )

        eink_img = None
        if self.e_ink_enabled:
            if self.config.get("opsec_mode_enabled", False):
                # OPSec mode: show a random family/cover photo instead of BTC data
                eink_img = self.render_opsec_eink_image()
            else:
                eink_img = self._render_image_with_shared_data(
                    block_height, block_hash, mempool_api, shared_data,
                    web_quality=False, skip_hash_frame=skip_hash_frame
                )
        return web_img, eink_img

    def render_dual_images(self, block_height, block_hash, mempool_api=None, override_content_path=None,
                           preserve_info_blocks=None, precached_price=None, precached_bitaxe=None,
                           precached_fee=None, precached_network=None, skip_hash_frame=False):
        """
        Render both web-quality and e-ink optimized images efficiently.
        Optimized to share common elements and reduce API calls.

        Args:
            block_height (str): Current Bitcoin block height
            block_hash (str): Current Bitcoin block hash
            mempool_api (MempoolAPI, optional): Mempool API instance for formatting
            override_content_path (str, optional): Force specific meme/image path
            preserve_info_blocks (list, optional): List of block types to preserve ['wallet', 'bitaxe', 'price']
            precached_price (dict, optional): Pre-cached price data to avoid API call
            precached_bitaxe (dict, optional): Pre-cached Bitaxe data to avoid API call
            precached_fee (dict, optional): Pre-cached fee recommendations to avoid API call
            precached_network (dict, optional): Pre-cached network stats to avoid API call
            skip_hash_frame (bool): Leave the hash frame out, to be patched in once the hash is known

        Returns:
            tuple: (web_image, eink_image, content_path, displayed_blocks) - PIL.Image objects, content path, and displayed block types
        """
        holiday_info = self.get_today_btc_holiday()
        configured_fee, api_block_height = self._fee_and_height(block_height, mempool_api, precached_fee)

        # A path chosen ahead of time can be gone by now - a meme deleted or
        # synced away, a Nostr card cleaned up. Replace it before the layout:
        # the layout would otherwise fit the info blocks around no image, and
        # the fallback then drew a full-height one over them, while the e-ink
        # pass, asking again, could get nothing at all.
        content_path = override_content_path
        if content_path and not os.path.exists(content_path):
            print(f"⚠️ Selected image {content_path} no longer exists — picking another")
            content_path = None
            preserve_info_blocks = None
        if not content_path:
            content_path = self.pick_random_meme()

        # Which block types to build, in display order:
        #   None  = all enabled blocks (a meme-first layout then randomises)
        #   []    = meme fills screen — nothing to build
        #   list  = preserved from an existing layout, or pre-selected to fit the meme
        if preserve_info_blocks is not None:
            active_types = preserve_info_blocks
            print(f"🎭 Preserving info block layout: {active_types}")
        else:
            active_types = self._preselect_info_blocks(content_path, block_height)
            if active_types is not None and not active_types:
                print("ℹ️ Meme fills available space — skipping info block data fetch")

        network = None
        if needs_network_stats(self.config, active_types):
            network = precached_network or (mempool_api.get_network_stats() if mempool_api else None)

        if active_types is None:
            # The balances always come last, below a donation.
            block_types = [t for t in INFO_BLOCK_SETTINGS if t != 'wallet'] + ['donation', 'wallet']
        else:
            block_types = active_types
        info_blocks = []
        displayed_blocks = []
        for block_type in block_types:
            entry = self._build_info_block(block_type, block_height, price=precached_price,
                                           bitaxe=precached_bitaxe, network=network)
            if entry:
                info_blocks.append(entry)
                displayed_blocks.append(block_type)

        shared_data = {
            "holiday_info": holiday_info,
            "configured_fee": configured_fee,
            "precached_fee": precached_fee,
            "api_block_height": api_block_height,
            "meme_path": content_path,
            "info_blocks": info_blocks,
            "preserve_layout": preserve_info_blocks is not None,
            # A choice made above is final: the renderer does not shuffle it.
            "selected_info_blocks": info_blocks if active_types else None,
        }
        web_img, eink_img = self._render_web_and_eink(
            block_height, block_hash, mempool_api, shared_data, skip_hash_frame)

        print(f"✅ Image generated for block {block_height}")
        # The layout may have replaced an image it could not read.
        return web_img, eink_img, shared_data["meme_path"] or content_path, displayed_blocks

    def render_dual_images_with_cached_meme(self, block_height, block_hash, cached_meme_path, mempool_api=None,
                                             precached_price=None, precached_bitaxe=None, precached_fee=None,
                                             precached_network=None):
        """
        Render both web-quality and e-ink optimized images using a specific cached meme.
        Used when configuration changes require image refresh but meme should stay the same.

        Args:
            block_height (str): Current Bitcoin block height
            block_hash (str): Current Bitcoin block hash
            cached_meme_path (str): Path to the cached meme to use
            mempool_api (MempoolAPI, optional): Mempool API instance for formatting
            precached_price (dict, optional): Pre-cached price data as fallback
            precached_bitaxe (dict, optional): Pre-cached Bitaxe data as fallback
            precached_fee (dict, optional): Pre-cached fee data as fallback
            precached_network (dict, optional): Pre-cached network stats as fallback

        Returns:
            tuple: (web_image, eink_image, meme_path) - Both PIL.Image objects and used meme path
        """
        config = self.config
        holiday_info = self.get_today_btc_holiday()
        configured_fee, api_block_height = self._fee_and_height(block_height, mempool_api, precached_fee)

        # When the meme-first layout is active, check upfront whether any info block
        # could actually fit below the cached meme. If not, skip all data fetching —
        # except for a guaranteed donation, which the renderer reserves space for.
        donation = getattr(self, '_donation_data', None)
        donation_guaranteed = (isinstance(donation, dict) and bool(donation.get('_guaranteed'))
                               and config.get("show_donation_block", False))
        block_types = [*INFO_BLOCK_SETTINGS, 'donation']
        if (config.get("prioritize_large_scaled_meme", False) and cached_meme_path is not None
                and not donation_guaranteed
                and not self._info_blocks_can_fit(cached_meme_path, block_height)):
            print("ℹ️ Meme fills available space — skipping info block data fetch")
            block_types = []

        network = precached_network
        if network is None and mempool_api and needs_network_stats(config, block_types):
            network = mempool_api.get_network_stats()

        entries = (self._build_info_block(t, block_height, price=precached_price,
                                          bitaxe=precached_bitaxe, network=network)
                   for t in block_types)
        shared_data = {
            "holiday_info": holiday_info,
            "configured_fee": configured_fee,
            "precached_fee": precached_fee,
            "api_block_height": api_block_height,
            "meme_path": cached_meme_path,
            "info_blocks": [e for e in entries if e],
        }
        web_img, eink_img = self._render_web_and_eink(block_height, block_hash, mempool_api, shared_data)

        # The layout may have replaced an image it could not read.
        return web_img, eink_img, shared_data["meme_path"] or cached_meme_path
