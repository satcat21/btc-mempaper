"""
Bitcoin Address Derivation Module

Derives Bitcoin addresses from xpub/ypub/zpub keys using pure Python
implementation. Supports P2PKH (legacy), P2SH-P2WPKH (wrapped segwit) and
P2WPKH (native segwit) address formats.

Each account key has two chains under it: chain 0 holds the addresses handed
out to receive with, chain 1 the change addresses a wallet pays its own
remainder to. A balance is the sum of both, so callers that total a wallet
have to ask for both.

"""

import hashlib
import hmac
import threading
import time
import struct
from utils.privacy_utils import BitcoinPrivacyMasker


# secp256k1
_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
      0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)

# Every derivation multiplies the same point G, so G is multiplied once, up
# front, by every digit at every digit position. A scalar multiply is then one
# table lookup and addition per digit with no doublings. The additions run in
# Jacobian coordinates, which need no modular inverse until the very end: the
# affine formulas spent one 256-bit exponentiation per step, ~380 per address,
# and on a Pi Zero that was seconds of CPU for each address.
#
# The window trades table size for digits: 6 bits means 43 rows of 63 points
# instead of 64 rows of 15, and a third fewer additions per address. The table
# is built once per process and a wallet scan derives hundreds of addresses
# under it, so the larger build pays for itself well inside a single scan.
_WINDOW = 6
_G_TABLE: list[list[tuple[int, int]]] | None = None
_G_TABLE_LOCK = threading.Lock()


# Deriving addresses is arithmetic with no I/O in it, and the server runs on a
# single cooperatively scheduled worker that only changes task when something
# waits on I/O. A long derivation therefore holds the whole process: the
# settings page's socket stops being answered mid-scan, times out, and drops -
# which is why a scan could finish correctly while the page that asked for it
# never heard, and showed the right figure only after a reload.
# Standing aside every so often costs almost nothing and keeps the socket,
# the web server and the display worker answering while a scan runs.
_YIELD_EVERY = 16


def _breathe() -> None:
    """Let anything else that is waiting run."""
    time.sleep(0)


_BECH32_ALPHABET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _batch_inverse(values: list[int]) -> list[int]:
    """
    The modular inverse of every value, for the cost of one inversion.

    Montgomery's trick: the running products let each inverse be recovered
    with a few multiplications once the product of them all has been inverted.
    An inversion is a 256-bit exponentiation and a multiplication is not, so
    for a batch of any size this is worth far more than it costs.
    """
    if not values:
        return []
    prefix = []
    acc = 1
    for v in values:
        prefix.append(acc)
        acc = acc * v % _P
    inv = pow(acc, -1, _P)
    out = [0] * len(values)
    for i in range(len(values) - 1, -1, -1):
        out[i] = prefix[i] * inv % _P
        inv = inv * values[i] % _P
    return out


def _to_affine_batch(points) -> list[tuple[int, int]]:
    """Jacobian points as affine ones, with one inversion for all of them."""
    inverses = _batch_inverse([z for _, _, z in points])
    return [(x * zinv * zinv % _P, y * zinv * zinv * zinv % _P)
            for (x, y, _), zinv in zip(points, inverses)]


def _build_g_table() -> list[list[tuple[int, int]]]:
    # Enough rows to cover a 256-bit scalar. Dividing without rounding up drops
    # the top digits whenever the window does not divide 256, which derives
    # wrong addresses in silence.
    rows = (256 + _WINDOW - 1) // _WINDOW
    per_row = (1 << _WINDOW) - 1
    points = []          # every entry, Jacobian
    base = _G            # affine base of the current row
    for r in range(rows):
        point = (base[0], base[1], 1)
        points.append(point)
        for _ in range(per_row - 1):
            point = _jacobian_add_affine(point, base)
            points.append(point)
        _breathe()
        if r + 1 < rows:
            # 2^WINDOW * base, affine, to build the next row from.
            base = _to_affine(_jacobian_add_affine(point, base))
    affine = _to_affine_batch(points)
    return [affine[i * per_row:(i + 1) * per_row] for i in range(rows)]


def _g_table() -> list[list[tuple[int, int]]]:
    global _G_TABLE
    if _G_TABLE is None:
        with _G_TABLE_LOCK:
            if _G_TABLE is None:
                _G_TABLE = _build_g_table()
    return _G_TABLE


def _jacobian_add_affine(p, q):
    """Jacobian point p plus affine point q (either may be None)."""
    if q is None:
        return p
    if p is None:
        return (q[0], q[1], 1)
    x1, y1, z1 = p
    x2, y2 = q
    z1z1 = z1 * z1 % _P
    u2 = x2 * z1z1 % _P
    s2 = y2 * z1 * z1z1 % _P
    h = (u2 - x1) % _P
    r = (s2 - y1) % _P
    if h == 0:
        if r != 0:
            return None  # p == -q
        # p == q: double
        ysq = y1 * y1 % _P
        s = 4 * x1 * ysq % _P
        m = 3 * x1 * x1 % _P
        x3 = (m * m - 2 * s) % _P
        return (x3, (m * (s - x3) - 8 * ysq * ysq) % _P, 2 * y1 * z1 % _P)
    hh = h * h % _P
    hhh = h * hh % _P
    v = x1 * hh % _P
    x3 = (r * r - hhh - 2 * v) % _P
    return (x3, (r * (v - x3) - y1 * hhh) % _P, z1 * h % _P)


_PARENT_POINTS: dict = {}
_PARENT_POINTS_LOCK = threading.Lock()
_MAX_PARENT_POINTS = 64


def _parent_point(parent_key: bytes) -> tuple[int, int]:
    """
    The public key as a curve point, decompressing it at most once.

    Recovering y from x is a 256-bit exponentiation, and every address under
    one chain is derived from the same parent - so doing it per address spent
    an exponentiation apiece to recompute an answer that never changed.
    """
    if (point := _PARENT_POINTS.get(parent_key)) is not None:
        return point
    if len(parent_key) != 33:
        raise ValueError("Invalid public key format")
    x = int.from_bytes(parent_key[1:], 'big')
    y_squared = (pow(x, 3, _P) + 7) % _P
    y = pow(y_squared, (_P + 1) // 4, _P)
    if y % 2 != parent_key[0] - 2:
        y = _P - y
    point = (x, y)
    with _PARENT_POINTS_LOCK:
        if len(_PARENT_POINTS) >= _MAX_PARENT_POINTS:
            _PARENT_POINTS.clear()
        _PARENT_POINTS[parent_key] = point
    return point


def _compress_point(point: tuple[int, int]) -> bytes:
    """A curve point in compressed SEC form."""
    x, y = point
    return bytes([0x02 if y % 2 == 0 else 0x03]) + x.to_bytes(32, 'big')


def _to_affine(p):
    if p is None:
        return None
    x, y, z = p
    zinv = pow(z, -1, _P)
    zinv2 = zinv * zinv % _P
    return (x * zinv2 % _P, y * zinv2 * zinv % _P)


def _mul_g(k: int):
    """k * G, as a Jacobian point (None for the point at infinity)."""
    table = _g_table()
    mask = (1 << _WINDOW) - 1
    result = None
    i = 0
    while k:
        if digit := k & mask:
            result = _jacobian_add_affine(result, table[i][digit - 1])
        k >>= _WINDOW
        i += 1
    return result


class AddressDerivation:
    """Bitcoin address derivation from extended public keys."""

    BASE58_ALPHABET = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'

    # Derived addresses never change for a given key and index, and callers
    # re-derive from index 0 on every pass (a gap-limit search asks for 20,
    # then 40, then 60 ...). Remember them instead of redoing the curve math.
    _MAX_CACHED_ADDRESSES = 20000

    # Chain 0 holds receive addresses, chain 1 the change addresses a wallet
    # sends its own remainder to. Both carry spendable funds.
    CHAIN_RECEIVE = 0
    CHAIN_CHANGE = 1

    def __init__(self):
        """Initialize address derivation."""
        # (extended key, chain) -> (chain pubkey, chain code, address format)
        self._chain_cache: dict[tuple[str, int], tuple[bytes, bytes, str]] = {}
        # (extended key, chain, index) -> address
        self._address_cache: dict[tuple[str, int, int], str] = {}

    def _base58_decode(self, s: str) -> bytes:
        """Decode base58 string to bytes."""
        decoded = 0
        multi = 1
        s = s[::-1]
        for char in s:
            decoded += multi * self.BASE58_ALPHABET.index(char)
            multi *= 58

        h = f'{decoded:x}'
        if len(h) % 2:
            h = f'0{h}'
        res = bytes.fromhex(h)

        text = s[::-1]
        pad = len(text) - len(text.lstrip('1'))
        return b'\x00' * pad + res

    def _base58_encode(self, b: bytes) -> str:
        """Encode bytes to base58 string."""
        decoded = int.from_bytes(b, 'big')

        encoded = ''
        while decoded > 0:
            decoded, remainder = divmod(decoded, 58)
            encoded = self.BASE58_ALPHABET[remainder] + encoded

        pad = len(b) - len(b.lstrip(b'\x00'))
        return '1' * pad + encoded

    def _hash160(self, data: bytes) -> bytes:
        """Perform RIPEMD160(SHA256(data))."""
        sha256_hash = hashlib.sha256(data).digest()
        rmd160 = hashlib.new('ripemd160')
        rmd160.update(sha256_hash)
        return rmd160.digest()

    def _checksum(self, data: bytes) -> bytes:
        """Calculate 4-byte checksum for base58check encoding."""
        return hashlib.sha256(hashlib.sha256(data).digest()).digest()[:4]

    def _base58check_encode(self, version: int, payload: bytes) -> str:
        """Encode with version byte and checksum."""
        data = bytes([version]) + payload
        checksum = self._checksum(data)
        return self._base58_encode(data + checksum)

    def _bech32_polymod(self, values: list[int]) -> int:
        """Bech32 polymod function."""
        GEN = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
        chk = 1
        for value in values:
            top = chk >> 25
            chk = (chk & 0x1ffffff) << 5 ^ value
            for i in range(5):
                chk ^= GEN[i] if ((top >> i) & 1) else 0
        return chk

    def _bech32_hrp_expand(self, hrp: str) -> list[int]:
        """Expand HRP for bech32."""
        return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]

    def _bech32_verify_checksum(self, hrp: str, data: list[int]) -> bool:
        """Verify bech32 checksum."""
        return self._bech32_polymod(self._bech32_hrp_expand(hrp) + data) == 1

    def _bech32_create_checksum(self, hrp: str, data: list[int]) -> list[int]:
        """Create bech32 checksum."""
        values = self._bech32_hrp_expand(hrp) + data
        polymod = self._bech32_polymod(values + [0, 0, 0, 0, 0, 0]) ^ 1
        return [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]

    def _bech32_encode(self, hrp: str, data: list[int]) -> str:
        """Encode bech32 address."""
        combined = data + self._bech32_create_checksum(hrp, data)
        return hrp + '1' + ''.join([_BECH32_ALPHABET[d] for d in combined])

    def _convertbits(self, data: list[int], frombits: int, tobits: int, pad: bool = True) -> list[int] | None:
        """Convert between bit groups."""
        acc = 0
        bits = 0
        ret = []
        maxv = (1 << tobits) - 1
        max_acc = (1 << (frombits + tobits - 1)) - 1
        for value in data:
            if value < 0 or (value >> frombits):
                return None
            acc = ((acc << frombits) | value) & max_acc
            bits += frombits
            while bits >= tobits:
                bits -= tobits
                ret.append((acc >> bits) & maxv)
        if pad:
            if bits:
                ret.append((acc << (tobits - bits)) & maxv)
        elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
            return None
        return ret

    def _pubkey_to_p2pkh_address(self, pubkey: bytes) -> str:
        """Convert public key to P2PKH (legacy) address."""
        hash160 = self._hash160(pubkey)
        return self._base58check_encode(0x00, hash160)  # 0x00 = mainnet P2PKH

    def _pubkey_to_p2wpkh_address(self, pubkey: bytes) -> str:
        """Convert public key to P2WPKH (segwit) address."""
        hash160 = self._hash160(pubkey)
        if (converted := self._convertbits(list(hash160), 8, 5)) is None:
            raise ValueError("Failed to convert bits for bech32 encoding")
        return self._bech32_encode('bc', [0] + converted)

    def _pubkey_to_p2sh_p2wpkh_address(self, pubkey: bytes) -> str:
        """Convert public key to P2SH-wrapped P2WPKH (ypub) address."""
        # The address commits to the redeem script, which is itself the
        # version-0 witness program for the key.
        redeem_script = b'\x00\x14' + self._hash160(pubkey)
        return self._base58check_encode(0x05, self._hash160(redeem_script))

    def _derive_child_key(self, parent_key: bytes, parent_chain_code: bytes, index: int) -> tuple[bytes, bytes]:
        """Derive child key using BIP32."""
        if index >= 2**31:
            raise ValueError("Hardened derivation not supported for public keys")

        # Create data for HMAC
        data = parent_key + struct.pack('>I', index)

        hmac_result = hmac.new(parent_chain_code, data, hashlib.sha512).digest()

        child_key_int = int.from_bytes(hmac_result[:32], 'big')
        child_chain_code = hmac_result[32:]
        if child_key_int >= _N:
            raise ValueError("Invalid child key derivation")

        # Child public key point: parent + k*G, left in Jacobian coordinates
        child_point = _to_affine(
            _jacobian_add_affine(_mul_g(child_key_int), _parent_point(parent_key)))

        if child_point is None:
            raise ValueError("Invalid child key derivation")

        return _compress_point(child_point), child_chain_code

    def _child_point_jacobian(self, parent_key: bytes, parent_chain_code: bytes,
                              index: int):
        """
        The child public key as a Jacobian point, with no inversion done.

        Deriving one address at a time spends an inversion apiece converting
        the point to affine. Handing the point back un-inverted lets a caller
        deriving many of them share a single inversion across the batch.
        """
        if index >= 2**31:
            raise ValueError("Hardened derivation not supported for public keys")
        hmac_result = hmac.new(parent_chain_code,
                               parent_key + struct.pack('>I', index),
                               hashlib.sha512).digest()
        if (child_key_int := int.from_bytes(hmac_result[:32], 'big')) >= _N:
            raise ValueError("Invalid child key derivation")
        if (point := _jacobian_add_affine(_mul_g(child_key_int), _parent_point(parent_key))) is None:
            raise ValueError("Invalid child key derivation")
        return point, hmac_result[32:]

    def parse_extended_key(self, extended_key: str) -> tuple[bytes, bytes, str]:
        """
        Parse extended public key (xpub/ypub/zpub) and return public key, chain code, and format.

        Args:
            extended_key: Extended public key string

        Returns:
            Tuple of (public_key, chain_code, format)
            format is 'p2pkh' for xpub, 'p2sh_p2wpkh' for ypub, 'p2wpkh' for zpub
        """
        try:
            decoded = self._base58_decode(extended_key)

            payload = decoded[:-4]
            checksum = decoded[-4:]
            if self._checksum(payload) != checksum:
                raise ValueError("Invalid checksum")

            version = struct.unpack('>I', payload[:4])[0]
            chain_code = payload[13:45]
            public_key = payload[45:78]

            if version == 0x0488B21E:  # xpub (mainnet P2PKH)
                address_format = 'p2pkh'
            elif version == 0x049D7CB2:  # ypub (mainnet P2SH-P2WPKH)
                address_format = 'p2sh_p2wpkh'
            elif version == 0x04B24746:  # zpub (mainnet P2WPKH)
                address_format = 'p2wpkh'
            else:
                raise ValueError(f"Unsupported extended key version: {version:08x}")

            return public_key, chain_code, address_format

        except Exception as e:
            raise ValueError(f"Failed to parse extended key: {e}") from e

    def _chain_parent(self, extended_key, chain):
        """(public key, chain code, address format) of one chain of a key."""
        if (parent := self._chain_cache.get((extended_key, chain))) is None:
            public_key, chain_code, address_format = self.parse_extended_key(extended_key)
            parent = (*self._derive_child_key(public_key, chain_code, chain), address_format)
            self._chain_cache[(extended_key, chain)] = parent
        return parent

    def _child_points(self, parent_key, parent_chain_code, chain, indices):
        """(index, Jacobian point) of every child key that can be derived."""
        points = []
        for i in indices:
            try:
                points.append((i, self._child_point_jacobian(parent_key, parent_chain_code, i)[0]))
                if len(points) % _YIELD_EVERY == 0:
                    _breathe()
            except Exception as e:
                print(f"⚠️ Failed to derive address at chain {chain} index {i}: {e}")
        return points

    def derive_addresses(self, extended_key: str, count: int, start_index: int = 0,
                         chain: int = CHAIN_RECEIVE) -> list[tuple[str, int]]:
        """
        Derive addresses from one chain of an extended public key.

        Args:
            extended_key: Extended public key (xpub/ypub/zpub)
            count: Number of addresses to derive
            start_index: Starting derivation index (default: 0)
            chain: CHAIN_RECEIVE (0) or CHAIN_CHANGE (1)

        Returns:
            List of (address, index) tuples
        """
        try:
            chain_key, chain_chaincode, address_format = self._chain_parent(extended_key, chain)
            encode = {
                'p2pkh': self._pubkey_to_p2pkh_address,
                'p2sh_p2wpkh': self._pubkey_to_p2sh_p2wpkh_address,
                'p2wpkh': self._pubkey_to_p2wpkh_address,
            }.get(address_format)
            if encode is None:
                print(f"⚠️ Unsupported address format: {address_format}")
                return []

            found = {i: self._address_cache.get((extended_key, chain, i))
                     for i in range(start_index, start_index + count)}
            # All points first, so that they share the one inversion each would
            # have cost.
            points = self._child_points(chain_key, chain_chaincode, chain,
                                        [i for i, address in found.items() if address is None])
            for n, ((i, _), point) in enumerate(zip(points, _to_affine_batch([pt for _, pt in points])), 1):
                if len(self._address_cache) >= self._MAX_CACHED_ADDRESSES:
                    self._address_cache.clear()
                found[i] = self._address_cache[(extended_key, chain, i)] = encode(_compress_point(point))
                if n % _YIELD_EVERY == 0:
                    _breathe()
            return [(address, i) for i, address in found.items() if address is not None]

        except Exception as e:
            print(f"❌ Error deriving addresses from {BitcoinPrivacyMasker.mask_xpub(extended_key)}: {e}")
            return []

    def derive_addresses_range(self, extended_key: str, start_index: int, end_index: int,
                               chain: int = CHAIN_RECEIVE) -> list[tuple[str, int]]:
        """
        Derive addresses from one chain of an extended public key for a range.

        Args:
            extended_key: Extended public key (xpub/ypub/zpub)
            start_index: Starting derivation index (inclusive)
            end_index: Ending derivation index (exclusive)
            chain: CHAIN_RECEIVE (0) or CHAIN_CHANGE (1)

        Returns:
            List of (address, index) tuples for the range
        """
        if end_index <= start_index:
            return []

        count = end_index - start_index
        return self.derive_addresses(extended_key, count, start_index, chain)

    def validate_address(self, address: str) -> bool:
        """Whether this is a Bitcoin address (P2PKH, P2SH or P2WPKH) with a correct checksum."""
        if not address:
            return False
        try:
            if address.startswith('bc1'):
                hrp, _, data = address.rpartition('1')
                return hrp == 'bc' and self._bech32_verify_checksum(
                    hrp, [_BECH32_ALPHABET.index(char) for char in data])
            decoded = self._base58_decode(address)
            return self._checksum(decoded[:-4]) == decoded[-4:]
        except (ValueError, TypeError, AttributeError):
            return False
