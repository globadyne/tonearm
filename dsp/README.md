# tonearm-dsp: Tonearm's upsampler

Turns PCM into native DSD (DSD64–DSD512) for DACs that play DSD through their
ASIO driver. It replaces the job HQPlayer does in a Roon setup, built into
Tonearm.

```
input PCM ──► long sinc filter, to 705.6 kHz ──► short sinc, to the DSD rate ──► 1-bit modulator ──► DSD
(64-bit float)   (the filter you choose)          (fixed, inaudible)              (the modulator you choose)
```

- **Filters:** Kaiser-windowed sinc with 170 dB of stopband rejection, in linear
  and minimum phase, plus a long version (flat to 21.5 kHz) and a short, gentle
  one. They're designed when playback starts, for the source's own rate, so
  44.1k, 48k and hi-res sources each get an exact filter (rational resampling,
  no asynchronous rate conversion).
- **Modulators:** 5th- and 7th-order delta-sigma loops. Their noise shaping is
  designed per DSD rate (`design/ntf.py`): zeros at the optimum
  (Legendre-root) frequencies across the band, and poles set so the
  out-of-band gain stays at a value the 1-bit loop tolerates at full scale.
  They run in 64-bit float as cascaded second-order sections.
- **Gapless:** one engine runs across consecutive tracks of the same source
  rate, so its filters see the album as one continuous signal. The output is
  trimmed for the filter delay, so each track starts on its exact sample.
- **Overloads:** peaks above 0 dBFS between samples (loud masters) are clipped
  0.5 dB above SACD 0 dB rather than letting the loop go unstable. The
  Headroom setting (−1 to −6 dB) avoids them altogether.

## Measurements

From `bench/measure.py`: a 997 Hz tone at −6 dB from 44.1 kHz, modulated, then
analysed as the DAC would receive it. Values are relative to the tone.

| Output | Modulator | Noise 20 Hz–20 kHz | Noise 20–50 kHz | Noise 50–100 kHz | THD |
|---|---|---|---|---|---|
| DSD64 | 5th order | −111 dB | −56 dB | −21 dB | −124 dB |
| DSD64 | 7th order | −122 dB | −42 dB | −14 dB | −133 dB |
| DSD256 | 5th order | −152 dB | −130 dB | −88 dB | −166 dB |
| DSD256 | 7th order | −172 dB | −144 dB | −87 dB | −185 dB |
| DSD256 | 7th order, wide | −134 dB | −133 dB | −99 dB | −147 dB |
| DSD512 | 5th order | −171 dB | −172 dB | −122 dB | −191 dB |
| DSD512 | 7th order | −174 dB | below −170 dB | −134 dB | −216 dB |
| DSD512 | 7th order, wide | −166 dB | −166 dB | −159 dB | −179 dB |

No modulator overloads at 0 dBFS in any combination. Speed (stereo, two
2.3 GHz Xeon cores): DSD256 2.8× real time, DSD512 1.5×. A modern desktop
CPU is two to four times faster per core.

These are honest numbers for this engine. They aren't a comparison with
HQPlayer, whose modulators are closed. Below about −140 dB, differences are
far under any DAC's own noise floor.

## Building

```
cargo build --release          # target/release/tonearm-dsp
target/release/tonearm-dsp --list
python3 design/ntf.py src/ntf.json   # redesign the modulators (needs numpy, scipy)
python3 bench/measure.py              # measure
```

GitHub Actions builds it for Windows, macOS and Linux (`.github/workflows/dsp.yml`).
Tonearm looks for it in `dsp/target/release`, `dsp/bin` (prebuilt copies named
`tonearm-dsp-<os>-<arch>`), or on the PATH. The Docker image builds it in.
