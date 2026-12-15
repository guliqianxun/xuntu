"""Zero-dependency RFC 8032 Ed25519 signing and verification.

Implemented purely with Python standard library (`hashlib.sha512`, `secrets`,
arbitrary-precision integers) so desktop Sidecar builds stay free of extra
native crypto dependencies while remaining 100% wire-compatible with Rust
(`ed25519-dalek`), OpenSSL, and `cryptography`.
"""

from __future__ import annotations

import hashlib
import secrets

_P = (1 << 255) - 19
_L = (1 << 252) + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)

_Point = tuple[int, int, int, int]  # Extended homogeneous coordinates (X, Y, Z, T)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _mod_inv(x: int) -> int:
    return pow(x % _P, _P - 2, _P)


def _xrecover(y: int) -> int | None:
    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    x = (u * pow(v, 3, _P) * pow((u * pow(v, 7, _P)) % _P, (_P - 5) // 8, _P)) % _P
    vx2 = (v * x * x) % _P
    if vx2 == u:
        return x
    if vx2 == (-u) % _P:
        return (x * _I) % _P
    return None


_BY = (4 * _mod_inv(5)) % _P
_BX_CAND = _xrecover(_BY)
assert _BX_CAND is not None
_BX = _P - _BX_CAND if (_BX_CAND & 1) else _BX_CAND
_BASE: _Point = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY: _Point = (0, 1, 1, 0)


def _point_add(p: _Point, q: _Point) -> _Point:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return (
        (e * f) % _P,
        (g * h) % _P,
        (f * g) % _P,
        (e * h) % _P,
    )


def _point_double(p: _Point) -> _Point:
    x1, y1, z1, _t1 = p
    a = (x1 * x1) % _P
    b = (y1 * y1) % _P
    c = (2 * z1 * z1) % _P
    h = (a + b) % _P
    e = (h - ((x1 + y1) * (x1 + y1)) % _P) % _P
    g = (a - b) % _P
    f = (c + g) % _P
    return (
        (e * f) % _P,
        (g * h) % _P,
        (f * g) % _P,
        (e * h) % _P,
    )


def _scalar_mul(point: _Point, scalar: int) -> _Point:
    acc = _IDENTITY
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            acc = _point_add(acc, addend)
        addend = _point_double(addend)
        k >>= 1
    return acc


def _point_equal(p: _Point, q: _Point) -> bool:
    x1, y1, z1, _ = p
    x2, y2, z2, _ = q
    if (x1 * z2 - x2 * z1) % _P != 0:
        return False
    if (y1 * z2 - y2 * z1) % _P != 0:
        return False
    return True


def _encode_point(p: _Point) -> bytes:
    x, y, z, _ = p
    zi = _mod_inv(z)
    ax = (x * zi) % _P
    ay = (y * zi) % _P
    encoded = bytearray(ay.to_bytes(32, "little"))
    if ax & 1:
        encoded[31] |= 0x80
    return bytes(encoded)


def _decode_point(data: bytes) -> _Point | None:
    if len(data) != 32:
        return None
    y_int = int.from_bytes(data, "little")
    sign = (y_int >> 255) & 1
    y = y_int & ((1 << 255) - 1)
    if y >= _P:
        return None
    x = _xrecover(y)
    if x is None:
        return None
    if x == 0 and sign == 1:
        return None
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _clamp_scalar(digest_low: bytes) -> int:
    buf = bytearray(digest_low)
    buf[0] &= 248
    buf[31] &= 127
    buf[31] |= 64
    return int.from_bytes(buf, "little")


def generate_keypair() -> tuple[bytes, bytes]:
    """Generate a random 32-byte Ed25519 private seed and 32-byte public key."""
    seed = secrets.token_bytes(32)
    return seed, public_key_from_seed(seed)


def public_key_from_seed(seed: bytes) -> bytes:
    """Derive the 32-byte Ed25519 public key from a 32-byte private seed."""
    if len(seed) != 32:
        raise ValueError("Ed25519 private seed must be exactly 32 bytes")
    digest = _sha512(seed)
    a = _clamp_scalar(digest[:32])
    return _encode_point(_scalar_mul(_BASE, a))


def sign(seed: bytes, message: bytes) -> bytes:
    """Create a 64-byte RFC 8032 Ed25519 signature over `message`."""
    if len(seed) != 32:
        raise ValueError("Ed25519 private seed must be exactly 32 bytes")
    digest = _sha512(seed)
    a = _clamp_scalar(digest[:32])
    prefix = digest[32:]
    pub = _encode_point(_scalar_mul(_BASE, a))

    r = int.from_bytes(_sha512(prefix + message), "little") % _L
    r_encoded = _encode_point(_scalar_mul(_BASE, r))
    k = int.from_bytes(_sha512(r_encoded + pub + message), "little") % _L
    s = (r + k * a) % _L
    return r_encoded + s.to_bytes(32, "little")


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify a 64-byte RFC 8032 Ed25519 signature against a 32-byte public key."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a_point = _decode_point(public_key)
    if a_point is None:
        return False
    r_bytes = signature[:32]
    r_point = _decode_point(r_bytes)
    if r_point is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    k = int.from_bytes(_sha512(r_bytes + public_key + message), "little") % _L
    lhs = _scalar_mul(_BASE, s)
    rhs = _point_add(r_point, _scalar_mul(a_point, k))
    return _point_equal(lhs, rhs)
