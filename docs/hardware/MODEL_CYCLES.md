# Model:Cycles OS 1.13 · emulator profile

Evidence comes from [devices/model-cycles.toml](https://github.com/elekloader/digiemu/blob/v0.4.1/devices/model-cycles.toml),
[MODELS.md](https://github.com/elekloader/digiemu/blob/v0.4.1/MODELS.md)
and the named v0.4.1 modules. These are emulator assumptions and upstream
observations. No physical device was inspected.

| Property | Evidence and interpretation |
| --- | --- |
| Input | User-supplied model-cycles_OS1.13.syx. Device ID 0x11 and OS stream 0x0C. |
| SHA-256 | `44fe586269631a0ca7da25a3383fc6733c314809505fc3cc52f1e0ed9800640c` |
| Processor | Profile describes MCF54418. Unicorn uses the big-endian ColdFire V4e model. No separate Digitone voice CPU or SHARC requirement is inferred. |
| Boot | Main OS load address 0x40000400. Virtual bootstrap reads the container at flash offset 0x20000. Power GPIO is asserted for that stage only. |
| RAM | 128 MiB DDR in a 1 GiB window starting at 0x40000000. fwcheck passes the configured size. Machine.ensure maps 1 MiB pages onto shared aliased backing with mem_map_ptr when enabled. Its generic unsized mode maps independent pages. |
| Display | Upstream describes paired 128 × 64 buffers. Resolve pointers by version and signatures. No LCD asset is bundled. |
| Controls | Four key columns, four quadrature columns, 16 encoders including volume, 16 trigs, 15 function keys, PITCH switch, six pad ADC channels and seven active-low LED rows. |
| Timing | PIT3 scan, vector 208, followed by INTC1 source 2 for processing. Input changes are queued to frame boundaries in emu/modelboard.py. |
| Codec | I²C0 address 0x1A, register readback in emu/i2c.py. No analog circuit model. |
| Audio | SSI0 TX via eDMA channel 50, vector 170. Ring of 512 bytes, 8 per stereo frame. Profile requests 48 kHz with 24 significant bits in each 32-bit word. No RX channel. |
| Storage | emu/ekfsformat.py prepares ekFS before cold boot. Volume starts at sector 0x1C0000. Profile expects the mount flag at 0x40f07cf4. No physical storage capacity inferred. |

The board is installed by signature detection. The CPU scans the register at
0x8C000002. The upstream tests drive the emulated bus, including velocity,
quadrature and LED behavior. Our integration check selects the PLAY scan bit
from the device table and verifies it is visible on the next scan. That
P01 test covers only the bus. The separate [P02 run](../development/P02.md)
observes the firmware sequencer via LED scan output and SSI audio.

The SSI model offers Ssi0Dma.sink for transmitted bytes. The existing
frames_from_ssi conversion takes the high 16 significant bits into stereo
little-endian PCM. A future high-resolution capture should branch before
that conversion. Host playback, firmware rendering and USB audio are
separate questions.

emu/esdhc.py supports a sparse file with an in-memory sector overlay and
explicit flush. The portable launcher pairs plusdrive.img with snapshots and
metadata under a firmware home. A snapshot alone need not contain card writes.
Preserve the whole stopped device directory for future rollback.
