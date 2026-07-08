# multichannel-audio

Experiments in **spatial audio over real speakers in a space** — sound that moves
through a room and (eventually) follows a person, with an eye toward embedding
speakers into LED installations.

## The bet

Does spatial audio over speakers-in-a-space create real perceptual impact
*beyond stereo* — enough to justify building it into installations? Everything
in v1 exists to answer that as cheaply as possible.

## Status: v1 — the perception slice

- **Done looks like:** 4 speakers on one interface, a script that moves a sound
  around the ring, and standing in the middle going *"yeah, that reads as spatial."*
- **First slice (built):** `spatializer.py` — one mono source panned around a ring
  of N speakers with constant-power pairwise (VBAP-style) amplitude panning, live
  over JACK.
- **Open question (the whole point):** will amplitude panning across only 4 sparse
  speakers sell a *moving* source, or will it need more speakers / VBAP across more
  than 2 at a time / inter-speaker delay cues?

### Explicitly *not now*
Networked / distributed sync, camera tracking & per-person audio, active sound
cancellation (research spike only), binaural beats (a headphone effect — doesn't
survive open speakers), a GUI, live input processing.

## Hardware

- **MOTU 828mk2** (FireWire) — 8 analog outputs on a single clock, so 4- and
  eventually 8-channel playback is **sample-accurate by construction**. No
  networking or sync engine needed for v1.
- Driven on Linux by the kernel ALSA `snd-firewire-motu` driver (no FFADO needed),
  surfaced through **PipeWire**, which provides the JACK API this code targets.
- Word-clock BNC + ADAT on the MOTU mean the cluster can grow past 8 channels
  sample-locked later, still without a network.

## Setup

```bash
pip install -r requirements.txt          # JACK-Client, numpy, scipy, soundfile
```

PipeWire (already the system audio server here) supplies `libjack`, so no separate
JACK daemon is required. **Note:** the plain system `libjack` is jackd2's (no
daemon running); PipeWire's JACK lives behind the `pw-jack` wrapper. The script
detects this and **auto-relaunches itself under `pw-jack`**, so `python3
spatializer.py ...` just works — or prefix `pw-jack` yourself if you prefer.

Connect + power the MOTU, then confirm it enumerates:

```bash
cat /proc/asound/cards          # MOTU should appear once connected/powered
python3 spatializer.py --list-ports   # shows the playback ports to target
```

## Usage

```bash
# Verify the panning math with no audio hardware (prints a gain table):
python3 spatializer.py --selftest

# Rotate pink-noise bursts around 4 speakers, 6 s/revolution,
# connecting outputs to ports matching 'motu':
python3 spatializer.py --speakers 4 --signal pulse --period 6 --target motu

# A/B the material: transients (pulse) localize best, sine worst.
python3 spatializer.py --signal sine     # deliberately hard to localize
python3 spatializer.py --signal pink     # continuous broadband

# Smoke test with no hardware connections (just exercises the graph):
python3 spatializer.py --duration 3 --no-connect
```

Key flags: `--speakers N`, `--layout d0,d1,...` (custom azimuths in degrees),
`--period` (s/rev), `--reverse`, `--gain`, `--pulse-hz`. See `--help`.

## Design notes / decisions

- **Sync tiers differ wildly by effect.** Spatial panning tolerates milliseconds
  of inter-speaker drift; active cancellation needs microsecond phase-lock *and*
  known geometry and only nulls at a point. Panning lives in the forgiving tier —
  that's why v1 is cheap.
- **GPS microsecond sync is the easy 10%.** GPS/PPS agrees on *time* to
  nanoseconds, but independent DAC crystals still drift (~50 ppm ≈ ~3 ms/min), so
  distributed audio needs the *sample clock* disciplined/resampled, not just the
  wall clock. Indoors, PTP-over-Ethernet (AES67/Dante) beats GPS — it disciplines
  the media clock and needs no sky view. Parked until the distributed phase.
- **Bluetooth is out** for spatialization: independent sinks can't be tightly
  synced.

## Roadmap (rough)

1. ✅ Constant-power ring panning, single moving source (`spatializer.py`).
2. Judge the perception bet on 4 speakers; try 8, and delay-based cues if panning
   alone underwhelms.
3. Offline multichannel renderer (WAV) for careful, repeatable A/B listening.
4. Multiple simultaneous sources / trajectories; scriptable "scenes."
5. *(Later phase)* distributed sync (PTP), camera tracking → source follows a person.
