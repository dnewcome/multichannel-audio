#!/usr/bin/env python3
"""
spatializer.py -- v1 first slice for the multichannel-audio project.

Rotate a single mono source around a ring of N speakers using constant-power
pairwise (VBAP-style) amplitude panning, live over the JACK API (PipeWire).

The perception question this exists to answer: does amplitude panning across a
sparse ring of speakers actually sell a *moving* source, or does it need more
speakers / delay cues? Run it, stand in the middle, and listen.

Examples
--------
    # Verify the panning math with no audio hardware:
    python3 spatializer.py --selftest

    # List the physical playback ports (find the MOTU's port names):
    python3 spatializer.py --list-ports

    # Rotate pink-noise bursts around 4 speakers, 6 s per revolution,
    # auto-connecting outputs to ports matching 'motu':
    python3 spatializer.py --speakers 4 --signal pulse --period 6 --target motu

    # Smoke test: run 3 s, don't connect to anything (just exercises the graph):
    python3 spatializer.py --duration 3 --no-connect
"""
import argparse
import os
import re
import shutil
import sys
import time

import numpy as np
from scipy import signal


# ----------------------------------------------------------------------------
# Source signal generators (stateful, block-based)
# ----------------------------------------------------------------------------
class Source:
    """Generates a mono block of samples on demand. Transient-rich material
    (pulse) localizes best; sine localizes worst -- useful for A/B listening."""

    # 3rd-order pink-noise shaping filter (common approximation).
    _PINK_B = np.array([0.049922035, -0.095993537, 0.050612699, -0.004408786])
    _PINK_A = np.array([1.0, -2.494956002, 2.017265875, -0.522189400])

    def __init__(self, kind, samplerate, freq=440.0, pulse_hz=2.0, seed=0):
        self.kind = kind
        self.sr = float(samplerate)
        self.freq = freq
        self.pulse_hz = pulse_hz
        self.rng = np.random.default_rng(seed)
        self.phase = 0.0                       # sine phase accumulator (rad)
        self.pulse_pos = 0                     # samples into current pulse cycle
        self._zi = np.zeros(max(len(self._PINK_B), len(self._PINK_A)) - 1)

    def _white(self, n):
        return self.rng.standard_normal(n)

    def _pink(self, n):
        w = self._white(n)
        y, self._zi = signal.lfilter(self._PINK_B, self._PINK_A, w, zi=self._zi)
        return y * 3.0                          # rough level compensation

    def _pulse_env(self, n):
        cyc = max(1, int(self.sr / self.pulse_hz))
        idx = (self.pulse_pos + np.arange(n)) % cyc
        self.pulse_pos = (self.pulse_pos + n) % cyc
        tau = 0.06 * self.sr                     # decay time constant (samples)
        env = np.exp(-idx / tau)
        atk = int(0.003 * self.sr)               # 3 ms attack, avoids onset click
        if atk > 0:
            rising = idx < atk
            env[rising] *= idx[rising] / atk
        return env

    def block(self, n):
        if self.kind == "sine":
            t = np.arange(n) / self.sr
            out = np.sin(self.phase + 2 * np.pi * self.freq * t)
            self.phase = (self.phase + 2 * np.pi * self.freq * n / self.sr) % (2 * np.pi)
            return out * 0.7
        if self.kind == "white":
            return self._white(n) * 0.3
        if self.kind == "pink":
            return self._pink(n) * 0.3
        if self.kind == "pulse":
            return self._pink(n) * self._pulse_env(n) * 0.9
        return np.zeros(n)


# ----------------------------------------------------------------------------
# Constant-power ring panner
# ----------------------------------------------------------------------------
class RingPanner:
    """Pairwise constant-power panning: only the two speakers bracketing the
    source azimuth are active, with gains cos(f*pi/2) / sin(f*pi/2) so that the
    summed power (gA^2 + gB^2) stays at 1 as the source moves."""

    def __init__(self, spk_angles_rad):
        self.ang = np.asarray(spk_angles_rad, float) % (2 * np.pi)
        self.N = len(self.ang)
        self.order = np.argsort(self.ang)
        self.sorted = self.ang[self.order]

    def gains(self, theta):
        g = np.zeros(self.N)
        if self.N == 1:
            g[0] = 1.0
            return g
        th = theta % (2 * np.pi)
        s = self.sorted
        for k in range(self.N):
            a0 = s[k]
            a1 = s[(k + 1) % self.N]
            if k < self.N - 1:
                span = a1 - a0
                inside = a0 <= th < a1
                frac = (th - a0) / span if span > 0 else 0.0
            else:                                # wrap segment: last -> first
                span = (a1 + 2 * np.pi) - a0
                inside = th >= a0 or th < a1
                frac = ((th - a0) % (2 * np.pi)) / span if span > 0 else 0.0
            if inside:
                g[self.order[k]] = np.cos(frac * np.pi / 2)
                g[self.order[(k + 1) % self.N]] = np.sin(frac * np.pi / 2)
                return g
        g[self.order[0]] = 1.0                   # unreachable fallback
        return g


# ----------------------------------------------------------------------------
# Speaker layout
# ----------------------------------------------------------------------------
def speaker_angles(n, layout=None, start_deg=0.0):
    """Return speaker azimuths (radians). Default: even spacing around the ring."""
    if layout:
        degs = [float(x) for x in layout.split(",")]
        if len(degs) != n:
            sys.exit(f"--layout has {len(degs)} angles but --speakers is {n}")
    else:
        degs = [start_deg + i * 360.0 / n for i in range(n)]
    return np.deg2rad(degs), degs


# ----------------------------------------------------------------------------
# Modes
# ----------------------------------------------------------------------------
def run_selftest(panner, degs):
    print(f"Speakers at (deg): {[round(d % 360, 1) for d in degs]}")
    print(f"{'azimuth':>8} | {'gains (per speaker)':<40} | sum(g^2)")
    print("-" * 70)
    ok = True
    for step in range(24):
        th = 2 * np.pi * step / 24
        g = panner.gains(th)
        power = float(np.sum(g ** 2))
        ok &= abs(power - 1.0) < 1e-9
        gtxt = " ".join(f"{x:4.2f}" for x in g)
        print(f"{np.rad2deg(th):7.1f} | {gtxt:<40} | {power:.4f}")
    print("-" * 70)
    print("constant-power check:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def make_client(name):
    """Open a JACK client. On this system the plain libjack is jackd2's and has
    no server; PipeWire's JACK lives behind `pw-jack`. If the direct open fails,
    transparently re-exec the whole script under pw-jack (once)."""
    import jack
    try:
        return jack.Client(name, no_start_server=True)
    except jack.JackOpenError:
        if not os.environ.get("SPATIALIZER_RELAUNCHED") and shutil.which("pw-jack"):
            os.environ["SPATIALIZER_RELAUNCHED"] = "1"
            print("JACK server not reachable directly; relaunching under pw-jack "
                  "(PipeWire's JACK)...", file=sys.stderr)
            os.execvp("pw-jack", ["pw-jack", sys.executable, *sys.argv])
        raise


def list_ports():
    client = make_client("spatializer-probe")
    ports = client.get_ports(is_physical=True, is_audio=True, is_input=True)
    print("Physical audio playback ports (connect outputs to these):")
    for p in ports:
        print("  ", p.name)
    client.close()
    return 0


def run_live(args, panner):
    import jack  # noqa: F401  (ensures the module/env is present before use)
    client = make_client(args.client_name)
    sr = client.samplerate
    n = args.speakers
    outports = [client.outports.register(f"out_{i + 1}") for i in range(n)]

    source = Source(args.signal, sr, freq=args.freq, pulse_hz=args.pulse_hz)
    master = args.gain
    direction = -1.0 if args.reverse else 1.0
    dtheta = direction * 2 * np.pi / (args.period * sr)   # radians per sample
    theta = np.deg2rad(args.start_source_deg)

    @client.set_process_callback
    def process(frames):
        nonlocal theta
        mono = source.block(frames)
        th1 = theta + dtheta * frames
        g0 = panner.gains(theta)
        g1 = panner.gains(th1)
        ramp = np.linspace(0.0, 1.0, frames, endpoint=False)
        for i, port in enumerate(outports):
            gi = g0[i] * (1 - ramp) + g1[i] * ramp
            port.get_array()[:] = (mono * gi * master).astype(np.float32)
        theta = th1 % (2 * np.pi)

    @client.set_shutdown_callback
    def shutdown(status, reason):
        print(f"JACK shutdown: {reason} ({status})")

    with client:
        print(f"samplerate={sr} Hz  blocksize={client.blocksize}  "
              f"speakers={n}  signal={args.signal}  period={args.period}s")
        if args.connect:
            targets = client.get_ports(is_physical=True, is_audio=True, is_input=True)
            if args.target:
                rx = re.compile(args.target, re.IGNORECASE)
                targets = [p for p in targets if rx.search(p.name)]
            if len(targets) < n:
                print(f"WARNING: only {len(targets)} playback port(s) available "
                      f"for {n} output(s)"
                      + (f" matching '{args.target}'" if args.target else ""))
            for port, tgt in zip(outports, targets):
                client.connect(port, tgt)
                print(f"  connected {port.shortname} -> {tgt.name}")
            if not args.target and targets:
                print("  (no --target given: connected to first physical ports; "
                      "use --list-ports to find the MOTU and pass --target motu)")
        else:
            print("  --no-connect: wire outputs up in qjackctl / pw-link "
                  "(ports named %s:out_N)" % args.client_name)
        print("running -- Ctrl-C to stop"
              + (f" (auto-stop in {args.duration}s)" if args.duration else ""))
        end = time.time() + args.duration if args.duration else None
        try:
            while True:
                time.sleep(0.2)
                if end and time.time() >= end:
                    break
        except KeyboardInterrupt:
            print("\nstopping")
    return 0


# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--speakers", type=int, default=4, help="number of speakers/outputs")
    p.add_argument("--layout", help="comma-separated speaker azimuths in degrees "
                                     "(overrides even spacing; must match --speakers)")
    p.add_argument("--start-deg", type=float, default=0.0,
                   help="azimuth of speaker 0 for even spacing (default 0)")
    p.add_argument("--signal", choices=["pulse", "pink", "white", "sine"],
                   default="pulse", help="source material (default pulse: pink bursts)")
    p.add_argument("--freq", type=float, default=440.0, help="frequency for --signal sine")
    p.add_argument("--pulse-hz", type=float, default=2.0, help="bursts/sec for --signal pulse")
    p.add_argument("--period", type=float, default=6.0, help="seconds per full revolution")
    p.add_argument("--reverse", action="store_true", help="rotate the other way")
    p.add_argument("--start-source-deg", type=float, default=0.0,
                   help="initial azimuth of the moving source")
    p.add_argument("--gain", type=float, default=0.2, help="master output gain (0..1)")
    p.add_argument("--client-name", default="spatializer", help="JACK client name")
    p.add_argument("--target", help="regex: only connect to playback ports matching it "
                                     "(e.g. 'motu')")
    p.add_argument("--connect", dest="connect", action="store_true", default=True,
                   help="auto-connect outputs to physical playback ports (default)")
    p.add_argument("--no-connect", dest="connect", action="store_false",
                   help="do not auto-connect; wire up manually")
    p.add_argument("--duration", type=float, default=0.0,
                   help="auto-stop after N seconds (0 = run until Ctrl-C)")
    p.add_argument("--selftest", action="store_true",
                   help="verify panning math, print gain table, exit (no audio)")
    p.add_argument("--list-ports", action="store_true",
                   help="list physical playback ports and exit")
    args = p.parse_args()

    if args.list_ports:
        return list_ports()

    angles_rad, degs = speaker_angles(args.speakers, args.layout, args.start_deg)
    panner = RingPanner(angles_rad)

    if args.selftest:
        return run_selftest(panner, degs)
    return run_live(args, panner)


if __name__ == "__main__":
    sys.exit(main())
