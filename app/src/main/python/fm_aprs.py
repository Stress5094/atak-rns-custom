"""APRS / Bell 202 AFSK: the FM link's fast modem, with codec2 as its fallback.

WHAT GOES OVER THE AIR. One AX.25 UI frame per burst, destination "RTAK",
source the station callsign (or NOCALL), no digipeater path, PID 0xF0, and the
info field is exactly the RTAK mesh frame codec2 would have carried -- same
encryption, same envelope, same MTU. Only the modem changes, so everything
above it (chat, positions, heard-digests, resends) is untouched by which modem
a burst used. A receiver decodes both modems all the time (see fm_link), so two
nodes never have to agree on which one is in use.

NO DIGIPEATER PATH, deliberately: an APRS digipeater only repeats a frame whose
path asks for it, so these frames are not relayed onto the APRS network even
on 144.390. They are still readable by any APRS decoder as an AX.25 frame to
"RTAK" with an opaque payload.

WHY APRS AT ALL, and why not alone. Measured on the 2026-12 bench
(archive/rtak/docs/open-questions.md): a real TAK position report is 0.72 s on
air as APRS against 2.95 s as codec2, about 4x faster. But in the channel
simulation APRS needed ~9 dB and codec2 ~1 dB, and APRS falls off a cliff below
that (20/20 at 10 dB, 0-1/20 at 8 dB) where codec2 degrades gently. So APRS
while the link is strong, codec2 when it is not -- fm_modem_select decides.

THE RECEIVER is RadioFoundry's twist-tolerant demodulator (MIT, Copyright (c)
2026 The RadioFoundry Authors, `tools/aprs_afsk_check.py`, via the
aprs-modem-test fork's aprs_decoder.py), restructured to stream: every filter,
the bit-clock and the HDLC framer carry their state from one chunk to the
next, so each sample is demodulated once instead of re-decoding a sliding
window. The seven space-tone gains are the point of that decoder: the wired
phone/radio path measured ~6 dB of mark/space twist, which a single-gain
receiver does not survive.

IT ALSO SAYS WHEN IT FAILED. Four consecutive HDLC flags are an APRS preamble
(2^-32 per bit position in noise -- one false sighting in weeks), and flags
survive a much weaker signal than a whole CRC-checked frame does. So "preamble
heard, no frame decoded" is the earliest evidence that APRS is losing the
link, and it is what fm_modem_select drops to codec2 on. The same sighting
drives listen-before-transmit, which fm_carrier cannot do for APRS: it is
tuned to the codec2 tones.

THE RECEIVE RATE IS 48 kHz IN, 9.6 kHz INSIDE. The phone's capture path
distorted Bell 202 at 8 kHz (the 1200 Hz mark arrived near 1110 Hz and the
2200 Hz space was gone, 2026-12-06), so Kotlin captures at the USB card's
native 48 kHz and this module decimates by 5 with its own filter. 9.6 kHz is
8 samples per bit, which is what the bit-clock was written for.
"""

import numpy as np

BAUD = 1200
MARK_HZ = 1200.0
SPACE_HZ = 2200.0

DEST_CALL = "RTAK"
DEFAULT_SRC = "NOCALL"
CONTROL_UI = 0x03
PID_NO_L3 = 0xF0

# TXDELAY: flags before the frame. 300 ms is the APRS convention and what the
# bench bursts used. Under VOX the codec2 lead-in is longer (the audio is what
# keys the radio), and the preamble stretches to match -- see build_burst().
PREAMBLE_S = 0.30
TAIL_FLAGS = 3
AMPLITUDE = 0.99            # codec2 bursts are full scale; match their level

AX25_MAX_INFO = 256

DEMOD_FS = 9600
SAMPLES_PER_BIT = DEMOD_FS // BAUD          # 8
GAINS = (1.0, 0.7, 1.4, 0.5, 2.0, 0.35, 2.8)
PLL_GAIN = 0.25

FLAG = "01111110"
PREAMBLE_FLAGS = 4          # consecutive flags that count as "APRS on the air"
# After the last flag seen, how long the channel still reads busy. A frame body
# carries no flags: 125 B of content is ~1.0 s of bits, so this covers the
# longest frame this link sends, plus the closing flags.
BUSY_HOLD_S = 1.2
# A burst is judged this long after its last flag or frame. Longer than
# BUSY_HOLD_S so a frame still in flight is never called a failure.
VERDICT_AFTER_S = 1.5
DEDUP_S = 5.0
MAX_BITS = 8 * 400          # framer buffer bound, with no flag in sight


# ---------------------------------------------------------------------------
# AX.25 framing.
# ---------------------------------------------------------------------------

def fcs(data):
    """CRC-16-CCITT, reflected (X.25), init 0xFFFF, final XOR 0xFFFF."""
    crc = 0xFFFF
    for byte in bytes(data):
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def _addr(call, ssid, last):
    call = (call or DEFAULT_SRC).upper()
    out = bytearray((ord(c) << 1) & 0xFF for c in call.ljust(6)[:6])
    out.append(0x60 | ((ssid & 0x0F) << 1) | (1 if last else 0))
    return bytes(out)


def _split_ssid(callsign):
    call, _, ssid = (callsign or "").partition("-")
    try:
        return call, int(ssid) if ssid else 0
    except ValueError:
        return call, 0


def wrap(content, src=None):
    """RTAK content -> AX.25 UI frame with its FCS appended."""
    content = bytes(content)
    if len(content) > AX25_MAX_INFO:
        raise ValueError("AX.25 info field is at most %d B, got %d"
                         % (AX25_MAX_INFO, len(content)))
    call, ssid = _split_ssid(src)
    if not call or not call.isalnum() or len(call) > 6:
        call, ssid = DEFAULT_SRC, 0
    body = (_addr(DEST_CALL, 0, False) + _addr(call, ssid, True)
            + bytes((CONTROL_UI, PID_NO_L3)) + content)
    crc = fcs(body)
    return body + bytes((crc & 0xFF, crc >> 8))


def parse(body):
    """AX.25 body (FCS already checked and removed) -> (dest, src, info), or
    None when it is not a well-formed UI frame."""
    addrs, i = [], 0
    while True:
        if i + 7 > len(body) or len(addrs) > 10:
            return None
        a = body[i:i + 7]
        addrs.append(("".join(chr(b >> 1) for b in a[:6]).rstrip(),
                      (a[6] >> 1) & 0x0F))
        i += 7
        if a[6] & 1:
            break
    if len(addrs) < 2 or i + 2 > len(body):
        return None
    if body[i] != CONTROL_UI or body[i + 1] != PID_NO_L3:
        return None

    def name(c):
        return c[0] + ("-%d" % c[1] if c[1] else "")
    return name(addrs[0]), name(addrs[1]), bytes(body[i + 2:])


def unwrap(body):
    """AX.25 body -> RTAK content, or None for anything not addressed to
    RTAK (an ordinary APRS station sharing the frequency)."""
    p = parse(body)
    if p is None or p[0] != DEST_CALL:
        return None
    return p[2]


# ---------------------------------------------------------------------------
# Transmit.
# ---------------------------------------------------------------------------

def _stuff(bits):
    out, ones = [], 0
    for bit in bits:
        out.append(bit)
        if bit:
            ones += 1
            if ones == 5:
                out.append(0)
                ones = 0
        else:
            ones = 0
    return out


def hdlc_bits(frame, preamble_s=PREAMBLE_S):
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    n_pre = max(PREAMBLE_FLAGS + 2, int(round(preamble_s * BAUD / 8.0)))
    bits = flag * n_pre
    data = [(byte >> i) & 1 for byte in bytes(frame) for i in range(8)]
    bits += _stuff(data)
    bits += flag * TAIL_FLAGS
    return bits


def modulate(frame, fs, preamble_s=PREAMBLE_S, amplitude=AMPLITUDE):
    """Continuous-phase AFSK, NRZI (a 0 bit is a tone change), as float32.

    The bit clock is fractional at 8 kHz (6.67 samples per bit), so each
    sample's bit is floor(n * baud / fs) rather than a rounded per-bit count:
    rounding per bit drifts by tens of milliseconds over a long frame."""
    bits = np.array(hdlc_bits(frame, preamble_s), dtype=np.int8)
    tone = np.cumsum(bits == 0) % 2                  # 0 mark, 1 space
    freq = np.where(tone == 1, SPACE_HZ, MARK_HZ)
    n = int(np.ceil(len(bits) * fs / float(BAUD)))
    idx = np.minimum((np.arange(n) * BAUD) // fs, len(bits) - 1)
    phase = np.cumsum(2.0 * np.pi * freq[idx] / fs)
    return (amplitude * np.sin(phase)).astype(np.float32)


def burst_duration_s(content_bytes, preamble_s=PREAMBLE_S):
    """On-air seconds for `content_bytes` of RTAK content, worst-case
    stuffing (one extra bit in five) included."""
    n_pre = max(PREAMBLE_FLAGS + 2, int(round(preamble_s * BAUD / 8.0)))
    frame_bits = (16 + int(content_bytes) + 2) * 8
    return (8 * (n_pre + TAIL_FLAGS) + frame_bits * 6 // 5) / float(BAUD)


def build_burst(content, fs, src=None, preamble_s=PREAMBLE_S):
    """RTAK content -> PCM16LE bytes for one APRS transmission at `fs`."""
    x = modulate(wrap(content, src), fs, preamble_s)
    return np.clip(np.round(x * 32768.0), -32768, 32767).astype("<i2").tobytes()


# ---------------------------------------------------------------------------
# Receive.
# ---------------------------------------------------------------------------

def lowpass(cutoff_hz, fs, ntaps):
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    h = np.sinc(2.0 * cutoff_hz / fs * n) * np.hamming(ntaps)
    return (h / h.sum()).astype(np.float32)


class Decimator(object):
    """Low-pass then keep every `factor`-th sample, continuous across chunks.

    Stateful rather than filtering each chunk on its own: a per-chunk filter
    zero-pads both edges, which puts a click into the audio five times a
    second -- harmless to look at, and exactly the kind of thing a bit-clock
    loses lock on."""

    def __init__(self, fs_in, factor, cutoff_hz, ntaps):
        self.factor = int(factor)
        self.h = lowpass(cutoff_hz, fs_in, ntaps)
        self._hist = np.zeros(ntaps - 1, np.float32)
        self._phase = 0

    def __call__(self, x):
        if self.factor == 1:
            return np.asarray(x, np.float32)
        buf = np.concatenate((self._hist, np.asarray(x, np.float32)))
        y = np.convolve(buf, self.h, mode="valid")
        out = y[self._phase::self.factor]
        self._phase = (self._phase - len(y)) % self.factor
        self._hist = buf[len(buf) - len(self._hist):]
        return out.astype(np.float32)


class _Lane(object):
    """One space-tone gain's bit-clock, NRZI decoder and HDLC framer."""

    def __init__(self, gain):
        self.gain = gain
        self.phase = 0.0
        self.prev_hard = False
        self.prev_tone = False
        self.bits = []          # list of "0"/"1"
        self.bit_time = []      # demod-rate sample index of each bit

    def clock(self, hard, n0):
        """Hard tone decisions -> NRZI bits appended to self.bits."""
        step = BAUD / float(DEMOD_FS)
        phase, prev, tone_prev = self.phase, self.prev_hard, self.prev_tone
        bits, times = self.bits, self.bit_time
        for i, h in enumerate(hard):
            if h != prev:
                phase += (0.5 - phase) * PLL_GAIN
                prev = h
            phase += step
            if phase >= 1.0:
                phase -= 1.0
                bits.append("1" if h == tone_prev else "0")
                times.append(n0 + i)
                tone_prev = h
        self.phase, self.prev_hard, self.prev_tone = phase, prev, tone_prev


def _unstuff(s):
    out, ones = [], 0
    for c in s:
        if c == "1":
            ones += 1
            if ones > 6:
                return None
            out.append(c)
        else:
            if ones == 5:
                ones = 0
                continue
            if ones == 6:
                return None
            ones = 0
            out.append(c)
    return "".join(out)


def _octets(bits):
    out = bytearray()
    for k in range(0, len(bits) - 7, 8):
        v = 0
        for j in range(8):
            if bits[k + j] == "1":
                v |= 1 << j
        out.append(v)
    return bytes(out)


class AprsRx(object):
    """Streaming Bell 202 receiver. Feed PCM at `fs_in`; get RTAK content.

    Besides frames it keeps a per-burst ledger: every APRS preamble it hears
    opens a burst, and the burst closes as "ok" (an RTAK frame decoded),
    "foreign" (some other station's valid AX.25), or "fail" (flags, no
    frame). pop_verdicts() hands those to fm_modem_select."""

    def __init__(self, fs_in=48000):
        if fs_in % DEMOD_FS:
            raise ValueError("APRS receive needs a multiple of %d Hz, got %d"
                             % (DEMOD_FS, fs_in))
        factor = fs_in // DEMOD_FS
        self.decimate = Decimator(fs_in, factor, 3400.0, 32 * factor + 1)
        self.n = 0
        nb = SAMPLES_PER_BIT
        self._box = np.ones(nb, np.float32) / nb
        self._tail = {MARK_HZ: np.zeros(nb - 1, np.complex64),
                      SPACE_HZ: np.zeros(nb - 1, np.complex64)}
        self.lanes = [_Lane(g) for g in GAINS]
        self._recent = []       # (t, body) for de-duplication
        self._burst = None      # {"start", "last", "result"}
        self._verdicts = []
        self.last_flag_t = None
        self.frames_ok = 0
        self.frames_foreign = 0

    # -- the path -----------------------------------------------------------

    def feed_pcm16(self, pcm):
        x = np.frombuffer(bytes(pcm), dtype="<i2").astype(np.float32) / 32768.0
        return self.feed(x)

    def feed(self, x):
        """Float samples at fs_in -> RTAK content decoded in this chunk."""
        y = self.decimate(x)
        if not len(y):
            return []
        n0 = self.n
        t = (n0 + np.arange(len(y))) / float(DEMOD_FS)
        env = {}
        for f in (MARK_HZ, SPACE_HZ):
            z = (y * np.exp(-2j * np.pi * f * t)).astype(np.complex64)
            buf = np.concatenate((self._tail[f], z))
            env[f] = 2.0 * np.abs(np.convolve(buf, self._box, mode="valid"))
            self._tail[f] = buf[len(buf) - (SAMPLES_PER_BIT - 1):]
        self.n += len(y)

        out = []
        for lane in self.lanes:
            hard = (env[MARK_HZ] - lane.gain * env[SPACE_HZ] > 0).tolist()
            lane.clock(hard, n0)
            out.extend(self._frames(lane))
        self._close_stale()
        return out

    def _frames(self, lane):
        bits = "".join(lane.bits)
        flags, i = [], bits.find(FLAG)
        while i >= 0:
            flags.append(i)
            i = bits.find(FLAG, i + 1)
        out = []
        run = 1
        for k, p in enumerate(flags):
            run = run + 1 if k and p - flags[k - 1] == 8 else 1
            if run >= PREAMBLE_FLAGS:
                self._note_flags(lane.bit_time[p] / float(DEMOD_FS))
        for a, b in zip(flags, flags[1:]):
            body = bits[a + 8:b]
            if len(body) < 18 * 8:
                continue
            u = _unstuff(body)
            if u is None or len(u) % 8 or len(u) < 18 * 8:
                continue
            octets = _octets(u)
            frame, got = octets[:-2], octets[-2] | (octets[-1] << 8)
            if fcs(frame) != got:
                continue
            content = self._accept(frame, lane.bit_time[b] / float(DEMOD_FS))
            if content is not None:
                out.append(content)
        # Keep from the last flag on (it may open the next frame), or a short
        # tail when none was seen so a flag straddling chunks is not lost.
        # Bounded either way: after a burst a quiet or constant input can go
        # a long time without a flag, and nothing older than one maximum
        # frame can still complete.
        cut = flags[-1] if flags else 0
        if len(bits) - cut > MAX_BITS:
            cut = len(bits) - 7
        if cut:
            del lane.bits[:cut]
            del lane.bit_time[:cut]
        return out

    def _accept(self, frame, t):
        self._recent = [(rt, rb) for rt, rb in self._recent
                        if t - rt < DEDUP_S]
        if any(rb == frame for _, rb in self._recent):
            return None
        self._recent.append((t, frame))
        content = unwrap(frame)
        burst = self._open(t)
        if content is None:
            if parse(frame) is not None:
                self.frames_foreign += 1
                if burst["result"] != "ok":
                    burst["result"] = "foreign"
            return None
        self.frames_ok += 1
        burst["result"] = "ok"
        return content

    # -- the burst ledger ---------------------------------------------------

    def _open(self, t):
        if self._burst is None:
            self._burst = {"start": t, "last": t, "result": "fail"}
        self._burst["last"] = max(self._burst["last"], t)
        return self._burst

    def _note_flags(self, t):
        self.last_flag_t = t if self.last_flag_t is None else max(
            self.last_flag_t, t)
        self._open(t)

    def _close_stale(self):
        b = self._burst
        if b is not None and self.now() - b["last"] > VERDICT_AFTER_S:
            self._verdicts.append((b["result"], b["start"]))
            self._burst = None

    def now(self):
        """Seconds of audio fed so far (demod clock)."""
        return self.n / float(DEMOD_FS)

    def busy(self):
        """An APRS burst is on the air, or was within BUSY_HOLD_S."""
        return (self.last_flag_t is not None
                and self.now() - self.last_flag_t < BUSY_HOLD_S)

    def pop_verdicts(self):
        """[(result, start_s)] for bursts closed since the last call."""
        out, self._verdicts = self._verdicts, []
        return out
