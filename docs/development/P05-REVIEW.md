# Cycles Studio · P04.1 and P05 independent review

15 December 2026 · Ubuntu 26.04.1 x86-64 · Python 3.12.14 · Qt 6.12.1
offscreen · FFmpeg and ffprobe 8.0.1-3ubuntu2

## Scope

P04.1 passed the [desktop checks](P04.md). The panel uses Qt drawing
and the existing digiemu profile. No photo or firmware assets ship with
the project. P05 adds host analysis and file encoding. Continuous audible
playback remains open. See [Audio Lab](P05.md) for usage.

## Stock audio path

An independent probe started the isolated adapter with the local OS 1.13
ZIP, drained prior PCM, opened a private FIFO with a nonblocking reader
and captured a WAV in a temporary directory. It fed the audio engine
after 100 advances of 20 ms each, reading up to 4,096 frames each time.
T1 at velocity 117 was held from step 0 to 6, PLAY from 20 to 24 and
STOP from 92 to 96. Elapsed time excluded boot and file finalization.

| Observation | Result |
| --- | --- |
| Guest frames in WAV | 96,448 at 48 kHz, both channels |
| WAV payload compared with original PCM | Identical SHA-256 |
| Worker / host capture drops | 0 / 0 frames |
| Elapsed host time | 8.765 s, about 0.229× real time by frame count |
| FIFO reader | 409,920 frames including silence, 114 nonzero reads |
| Monitor starvation | 327 intervals of 20 ms, zero monitor frames dropped |
| Cleanup | Graceful stop, original unchanged, workspace removed |

The monitor fills shortages with silence. WAV capture consumes guest
samples before that step. This short probe includes adapter overhead
and says nothing about physical CPU use or hardware safety. No physical
output was used. An isolated PipeWire daemon started with
`PIPEWIRE_CONFIG_DIR="$sandboxdir" pipewire -c test.conf` could not
load `libpipewire-module-protocol-native` (`Operation not permitted`).
The verified output is a private local FIFO with an explicit reader.
An audible sink and sustained real-time emulation need separate validation.

## Independent synthetic checks

* A 1,500 Hz left-only sine gave a 0.5 / 0 peak and the expected
  strongest FFT bin. The private reader received 46,080 matching frames
  in the first second including startup delay. The WAV held all 48,000.
  Disconnect returned the monitor to waiting and close removed its FIFO.
* A one-second stereo fixture survived WAV and FLAC decoding byte for
  byte. MP3 at 128 and 320 kb/s decoded to 48,000 frames each. ffprobe
  confirmed stereo, rate, bitrate and a UTF-8 Turkish title.
* An accelerated producer submitted 30,000 blocks of 960 frames with
  at most 12 blocks of producer lead. All 28,800,000 frames reached
  disk. Peak process RSS at blocks 1,501, 15,000 and 30,000 was
  19,760 KiB. This exercises ten minutes of audio in 5.53 s of host time.
  A ten-minute wall-clock emulation run remains untested.

All recordings and test data were temporary. No firmware, LCD captures,
PCM or rendered audio are part of this report or the source archive.

## Repeating the suite

Use the [Linux setup](SETUP.md) and the [Qt environment](P04.md).
From the project root run these serially. The workspace cleanup assertions
assume no competing worker starts during the lifecycle suite.

```sh
ruff check scripts src tests
ruff format --check scripts src tests
python3 scripts/guard.py --worktree
env -u CYCLES_STOCK python3 -B -m unittest discover -s tests
QT_QPA_PLATFORM=offscreen env -u CYCLES_STOCK \
  .cycles/frontend/bin/python -B -m unittest discover -s tests
export CYCLES_STOCK="$HOME/Downloads/model-cycles_OS1.13.zip"
QT_QPA_PLATFORM=offscreen .cycles/frontend/bin/python -B -m unittest -v tests.integration.test_session
QT_QPA_PLATFORM=offscreen .cycles/frontend/bin/python -B -m unittest -v tests.integration.test_desktop
```

Ruff passed on 30 files and the worktree guard accepted 65 files.
Without firmware, host discovery passed 63 with 24 skips. Qt discovery
passed 71 with 16 skips. These overlap. Ten outer skips run through
the pinned Python launcher and six require stock. The separate session
suite passed 13 tests in 57.760 s. The opt-in DesktopAudioStock test
passed in 46.114 s with T1, PLAY and STOP. ffprobe confirmed 48 kHz
stereo, the expected codec, duration of at least 0.5 s and title in all
three files. The earlier P02 double-boot test was outside this review.
The final combined desktop run passed all ten tests in 91.984 s,
including both stock cases and eight firmware-free Qt checks.

Review caught a hidden audio session after Escape dismissed the dialog.
The fix handles hide events. A repeat check confirmed the timer and
audio ingestion were both off. Queue overflow and WAV capacity handling
now preserve a valid prefix with an incomplete warning. Export checks
the completed capture's file identity, size and timestamps before use.
