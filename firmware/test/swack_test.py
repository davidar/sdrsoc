# SPDX-License-Identifier: MIT
"""Host test of the firmware's acknowledgement builder (otrcp/src/swack.c) against a reference written here from
IEEE 802.15.4-2015 (7.2 frame formats, 7.4.2.3 CSL IE, 9.3 CCM*), with the MIC from `cryptography`'s AESCCM.
Random frames over every addressing form, both frame versions, secured or not, truncated ones included.
Run: python3 -I test/swack_test.py <swack_test binary> [count]"""
import random, subprocess, sys
from cryptography.hazmat.primitives.ciphers.aead import AESCCM


def alen(mode):
    return {2: 2, 3: 8}.get(mode, 0)


def reference(psdu, pending, key, ext, fcnt, csl, ies):
    """'bad', 'none' or the acknowledgement's bytes"""
    f = bytes(psdu)
    if len(f) < 3: return "bad"
    fc = f[0] | f[1] << 8
    sec, comp, seqsup = fc >> 3 & 1, fc >> 6 & 1, fc >> 8 & 1
    dmode, ver, smode = fc >> 10 & 3, fc >> 12 & 3, fc >> 14 & 3
    v2, dp, sp = ver == 2, dmode >= 2, smode >= 2
    both_ext = dmode == 3 and smode == 3
    seqp = not (v2 and seqsup)
    if v2:
        if dp and sp: dpan = (not comp) if both_ext else True
        elif dp: dpan = not comp
        elif sp: dpan = False
        else: dpan = bool(comp)
        span = sp and not comp and not (dp and both_ext)
    else:
        dpan, span = dp, sp and not comp
    o = 2 + seqp
    o_span = o + 2 * dpan + alen(dmode)
    o_src = o_span + 2 * span
    o_aux = o_src + alen(smode)
    if o_aux > len(f): return "bad"
    level = kim = kidx = 0
    if sec:
        if o_aux + 1 > len(f): return "bad"
        sc = f[o_aux]
        level, kim = sc & 7, sc >> 3 & 3
        o_key = o_aux + 1 + (0 if (v2 and sc >> 5 & 1) else 4)
        if kim == 1:
            if o_key + 1 > len(f): return "bad"
            kidx = f[o_key]
    if not v2 or not seqp or smode < 2: return "none"
    if sec and (level != 5 or kim != 1 or key is None): return "none"
    pan = f[o_span:o_span + 2] if span else f[o:o + 2] if dpan else b""
    hie = b""
    if csl is not None:
        hie += bytes([0x04, 0x0D]) + csl[0].to_bytes(2, "little") + csl[1].to_bytes(2, "little")
    hie += ies
    afc = 2 | sec << 3 | pending << 4 | (0 if pan else 1) << 6 | (1 if hie else 0) << 9 | smode << 10 | 2 << 12
    mhr = afc.to_bytes(2, "little") + bytes([f[2]]) + pan + f[o_src:o_src + alen(smode)]
    if sec:
        mhr += bytes([0x0D]) + fcnt.to_bytes(4, "little") + bytes([kidx])
    mhr += hie
    if sec:
        mhr += AESCCM(key, tag_length=4).encrypt(ext + fcnt.to_bytes(4, "big") + b"\x05", b"", mhr)
    return mhr


def random_case(rng):
    ver = rng.choice([0, 1, 2, 2, 2])
    sec = rng.random() < 0.5
    fc = rng.choice([1, 3]) | sec << 3 | 1 << 5 | rng.getrandbits(1) << 6 | (rng.random() < 0.1) << 8 | rng.getrandbits(1) << 9
    fc |= rng.choice([0, 2, 3]) << 10 | ver << 12 | rng.choice([0, 2, 2, 3, 3]) << 14
    body = bytes(rng.getrandbits(8) for _ in range(40))
    if sec and rng.random() < 0.8:                          # mostly the form Thread uses
        body = bytearray(body)
        for o_aux in range(3, 24):
            body[o_aux - 2] = 0x0D if rng.random() < 0.9 else rng.getrandbits(8)
        body = bytes(body)
    psdu = fc.to_bytes(2, "little") + body
    if rng.random() < 0.15:
        psdu = psdu[:rng.randrange(2, 30)]
    key = bytes(rng.getrandbits(8) for _ in range(16)) if rng.random() < 0.9 else None
    ext = bytes(rng.getrandbits(8) for _ in range(8))
    csl = (rng.getrandbits(16), rng.getrandbits(16)) if rng.random() < 0.5 else None
    ies = bytes(rng.getrandbits(8) for _ in range(rng.choice([0, 0, 8, 16])))
    return psdu, rng.getrandbits(1), key, ext, rng.getrandbits(32), csl, ies


def main():
    exe, count = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5000
    rng = random.Random(1)
    cases = [random_case(rng) for _ in range(count)]
    lines = []
    for psdu, pending, key, ext, fcnt, csl, ies in cases:
        lines.append(" ".join([psdu.hex(), str(pending), key.hex() if key else "-", ext.hex(), str(fcnt), str(int(csl is not None)),
                               str(csl[0] if csl else 0), str(csl[1] if csl else 0), ies.hex() if ies else "-"]))
    out = subprocess.run([exe], input="\n".join(lines) + "\n", capture_output=True, text=True, check=True).stdout.split()
    assert len(out) == count, f"{len(out)} answers for {count} cases"
    kinds, bad = {}, 0
    for case, got in zip(cases, out):
        want = reference(*case)
        want_s = want if isinstance(want, str) else want.hex()
        kinds[want if isinstance(want, str) else ("secured" if want[0] & 8 else "plain")] = \
            kinds.get(want if isinstance(want, str) else ("secured" if want[0] & 8 else "plain"), 0) + 1
        if got != want_s:
            bad += 1
            if bad <= 5: print("MISMATCH", case[0].hex(), "want", want_s, "got", got)
    print(f"swack: {count} frames, {kinds}, {bad} mismatches")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
