# Test data

Shared, versioned inputs for device tests. Keep each kind of data in its own
directory; generated reports and temporary source caches belong in `test-results/`.

```text
test-data/
  audio/
    signals/
    speech/
    music/
```

## Audio

50 offline WAV files, about 24 MiB. All are mono PCM, 48 kHz, 16-bit.

| Directory | Contents |
| --- | --- |
| `audio/signals/` | 31 tones (20 Hz–20 kHz), two log sweeps, white/pink noise and silence; 0.8 s each. Tones/sweeps: -18 dBFS peak; noise: -24 dBFS RMS before fades. |
| `audio/speech/` | Four natural English voices, male/female with lower/higher pitch; 6–8 s each. Each has an HQ and a degraded `_lq_gsm` version of the same sentence. |
| `audio/music/` | Six 30 s excerpts: piano, electronic, orchestral, techno, rock and metal. |

Speech degradation: 300–3,400 Hz filtering, 8 kHz GSM 06.10 encode/decode
at 13.2 kbit/s, then conversion to the common WAV format with matching HQ/LQ
sample counts. Low/high pitch is relative within each selected pair.
Speech/music use constant gain toward -23 LUFS with -3 dBTP headroom;
fades are 50 ms for signals, 10 ms for speech and 100 ms for music.

Playback, signal generation and offline verification, from the repository root.
The script requires only Python 3.11+ and its standard library:

```sh
aplay test-data/audio/signals/tone_01000Hz_0p8s.wav
python3 tools/build_audio_reference.py --signals-only
python3 tools/build_audio_reference.py --verify
```

Speech and music are stored as prepared WAV files. The verifier checks the
file inventory, PCM format, exact durations, sample levels, boundary samples
and reference audio fingerprint. Start playback at low volume; listening on
the device is required to assess the speaker.

## Attribution and licenses

Keep these credits and modification details with copies of the data.
Full license texts are collected in [LICENSE](LICENSE). Each recording retains
its own license; no endorsement by its authors is implied.

| Files | Author / source | License | Source and modifications |
| --- | --- | --- | --- |
| `audio/signals/*.wav` | Generated for Flipper One | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) | Synthesized by the build script; no third-party recordings. |
| `audio/speech/*.wav` | [CSTR VCTK 0.92](https://doi.org/10.7488/ds/2645) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | `p254` (male low), `p272` (male high), `p225` (female low), `p236` (female high), utterance `003`, `mic2`; original 48 kHz/16-bit FLAC. Gain/fades/PCM conversion; additional processing for GSM versions as described above. |
| `audio/music/lull_30s.wav` | [Piano Solo - Lull — Alcaknight (J. Breeze)](https://soundcloud.com/alcaknight/piano-solo-lull) | [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) | Piano; 00:20–00:50; public SoundCloud MP3, 128 kbit/s. |
| `audio/music/coalescence_30s.wav` | [Coalescence — Punch Deck](https://soundcloud.com/punch-deck/coalescence); [WAV download](https://www.free-stock-music.com/punch-deck-coalescence.html) | [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) | Electronic; 01:00–01:30; original 44.1 kHz/16-bit stereo WAV. |
| `audio/music/juggernaut_30s.wav` | [Juggernaut — Scott Buckley](https://www.scottbuckley.com.au/library/juggernaut/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Orchestral; 01:30–02:00; official MP3 download, 320 kbit/s. |
| `audio/music/techno_sun_30s.wav` | [Sun — Alexander Nakarada](https://creatorchords.com/music/sun/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Techno; 01:00–01:30; official MP3, 320 kbit/s, 44.1 kHz stereo. |
| `audio/music/rock_pure_rock_n_roll_30s.wav` | [Pure Rock n Roll — Alexander Nakarada](https://creatorchords.com/music/pure-rock-n-roll/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Rock; 00:30–01:00; official MP3, 320 kbit/s, 44.1 kHz stereo. |
| `audio/music/heavy_metal_30s.wav` | [Metal — Alexander Nakarada](https://creatorchords.com/music/metal/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Metal / thrash; 00:45–01:15; official MP3, 320 kbit/s, 44.1 kHz stereo. |

VCTK credit: Christophe Veaux, Junichi Yamagishi, Kirsten MacDonald,
*CSTR VCTK Corpus: English Multi-speaker Corpus for CSTR Voice Cloning Toolkit*,
version 0.92, CSTR, University of Edinburgh (2019), doi:10.7488/ds/2645.
Copyright (c) 2019 Junichi Yamagishi. M/F labels come from the corpus metadata.

Coalescence download credit: Royalty Free Music by <https://www.free-stock-music.com>.

'Juggernaut' by Scott Buckley - released under CC-BY 4.0. www.scottbuckley.com.au

Music: Sun by Alexander Nakarada (https://creatorchords.com) Licensed under Creative Commons Attribution 4.0 International (CC BY 4.0) https://creativecommons.org/licenses/by/4.0/

Music: Pure Rock n Roll by Alexander Nakarada (https://creatorchords.com) Licensed under Creative Commons Attribution 4.0 International (CC BY 4.0) https://creativecommons.org/licenses/by/4.0/

Music: Metal by Alexander Nakarada (https://creatorchords.com) Licensed under Creative Commons Attribution 4.0 International (CC BY 4.0) https://creativecommons.org/licenses/by/4.0/

All music excerpts were downmixed to mono, resampled, gain-adjusted and faded
before PCM conversion. MP3 sources retain their compression limitations.
The build tool and pack-authored documentation are licensed under MIT.
