"""Minimal zero-dependency QR Code generator (Byte mode, EC-L, Versions 1-4) for terminal display."""

from __future__ import annotations

from typing import List, Optional, Tuple

# Version specs for Error Correction Level L (1 block for V1-V4):
# (version, size, total_data_codewords, ec_codewords, alignment_centers)
_VERSION_SPECS: List[Tuple[int, int, int, int, Tuple[int, ...]]] = [
    (1, 21, 19, 7, ()),
    (2, 25, 34, 10, (6, 18)),
    (3, 29, 55, 15, (6, 22)),
    (4, 33, 80, 20, (6, 26)),
]

# Precomputed GF(256) tables with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11d)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: List[int], ec_count: int) -> List[int]:
    gen = _rs_generator_poly(ec_count)
    buf = list(data) + [0] * ec_count
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data) :]


def _format_bits_ecl(mask: int) -> int:
    # EC level L = 01 (2 bits), mask = 3 bits
    data = (0b01 << 3) | (mask & 0b111)
    rem = data << 10
    for i in range(14, 9, -1):
        if rem & (1 << i):
            rem ^= 0b10100110111 << (i - 10)
    return ((data << 10) | rem) ^ 0b101010000010010


def _encode_data(payload: bytes, data_codewords: int) -> List[int]:
    bits: List[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8)  # Character count (8 bits for versions 1-9)
    for b in payload:
        push(b, 8)

    capacity_bits = data_codewords * 8
    terminator = min(4, capacity_bits - len(bits))
    push(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    out: List[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        out.append(byte)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(out) < data_codewords:
        out.append(pad_bytes[idx & 1])
        idx += 1
    return out


def _place_finder(grid: List[List[int]], func: List[List[bool]], r0: int, c0: int) -> None:
    size = len(grid)
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = r0 + dr, c0 + dc
            if 0 <= r < size and 0 <= c < size:
                in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                on_border = dr in (0, 6) or dc in (0, 6)
                in_core = 2 <= dr <= 4 and 2 <= dc <= 4
                grid[r][c] = 1 if (in_outer and (on_border or in_core)) else 0
                func[r][c] = True


def _place_alignment(grid: List[List[int]], func: List[List[bool]], cr: int, cc: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = cr + dr, cc + dc
            dark = max(abs(dr), abs(dc)) != 1
            grid[r][c] = 1 if dark else 0
            func[r][c] = True


def _write_format(grid: List[List[int]], func: List[List[bool]], mask: int) -> None:
    size = len(grid)
    bits = _format_bits_ecl(mask)
    # Bit 14 is MSB, placed first
    seq = [(bits >> (14 - i)) & 1 for i in range(15)]

    # Top-left around finder
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    # Split between bottom-left and top-right
    coords_b = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for i, (r, c) in enumerate(coords_a):
        grid[r][c] = seq[i]
        func[r][c] = True
    for i, (r, c) in enumerate(coords_b):
        grid[r][c] = seq[i]
        func[r][c] = True


def _mask_cond(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty(grid: List[List[int]]) -> int:
    n = len(grid)
    score = 0
    # Rule 1: adjacent same-color runs >= 5
    for r in range(n):
        run = 1
        for c in range(1, n):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(n):
        run = 1
        for r in range(1, n):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Rule 4: dark/light balance
    dark = sum(sum(row) for row in grid)
    pct = (dark * 100) // (n * n)
    score += abs(pct - 50) // 5 * 10
    return score


def make_qr_matrix(text: str) -> Optional[List[List[int]]]:
    """Encode a UTF-8 string into a QR boolean matrix (1=dark, 0=light)."""
    payload = text.encode("utf-8")
    spec = None
    for s in _VERSION_SPECS:
        # 4-bit mode + 8-bit length + 8*N bits <= data_codewords*8
        if len(payload) <= s[2] - 2:
            spec = s
            break
    if spec is None:
        return None

    version, size, data_cw, ec_cw, align = spec
    data = _encode_data(payload, data_cw)
    ec = _rs_remainder(data, ec_cw)
    codewords = data + ec

    base = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    # Finder patterns + separators
    _place_finder(base, func, 0, 0)
    _place_finder(base, func, 0, size - 7)
    _place_finder(base, func, size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        base[6][i] = val
        func[6][i] = True
        base[i][6] = val
        func[i][6] = True

    # Alignment patterns
    for cr in align:
        for cc in align:
            if not func[cr][cc]:
                _place_alignment(base, func, cr, cc)

    # Dark module
    base[4 * version + 9][8] = 1
    func[4 * version + 9][8] = True

    # Reserve format info cells
    _write_format(base, func, 0)

    # Place data + EC bits in zigzag upward/downward columns
    all_bits: List[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            all_bits.append((cw >> shift) & 1)

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    base[r][c] = all_bits[bit_idx] if bit_idx < len(all_bits) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2

    # Choose lowest-penalty mask
    best_grid = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_cond(mask, r, c):
                    cand[r][c] ^= 1
        _write_format(cand, func, mask)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    return best_grid


def render_terminal_qr(text: str, border: int = 2) -> Optional[str]:
    """Render a compact terminal QR code using Unicode half-blocks (black-on-white)."""
    matrix = make_qr_matrix(text)
    if matrix is None:
        return None

    n = len(matrix)
    padded: List[List[int]] = []
    empty_row = [0] * (n + border * 2)
    for _ in range(border):
        padded.append(empty_row)
    for row in matrix:
        padded.append([0] * border + row + [0] * border)
    for _ in range(border):
        padded.append(empty_row)

    # Invert colors for dark terminal readability: white quiet zone = full light block
    lines: List[str] = []
    h = len(padded)
    w = len(padded[0])
    for r in range(0, h, 2):
        top = padded[r]
        bot = padded[r + 1] if r + 1 < h else empty_row
        chars = []
        for c in range(w):
            # 1 = dark QR module, 0 = white background
            t_white = top[c] == 0
            b_white = bot[c] == 0
            if t_white and b_white:
                chars.append("█")
            elif t_white and not b_white:
                chars.append("▀")
            elif not t_white and b_white:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)
