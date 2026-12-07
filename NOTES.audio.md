# PX13 audio rebase: CachyOS 7.3.8-1

`px13.patch` is a single diff against `cachyos-7.3.8-1`. The audio changes
retain the ALSA control names used by `asus-proart-px13-quirks`: the card's
`Speaker Switch` and the per-amp `Channel Playback`, `Speaker Playback Volume`,
`Speaker Playback Switch`, and `Amp Playback Switch`. The TAS2783 uses
SoundWire port 1 for playback and port 2 for voltage/current feedback capture.
The advertised DAI channel range and the upstream stereo playback channel mask
are unchanged; the old AUR stack capped each DAI direction at one channel.

The firmware filename lookup and retry are unchanged. The driver prefers a
discovered SDCA Smart Amp function; if none is present, it checks `AF01` for
an initialization table. It calls the 7.3.8 two-argument `sdca_parse_function()`
and only publishes the parsed data on success. A missing `AF01` table or failed
parse leaves the driver's built-in initialization sequence available.

### Deliberate omissions
- **0012:** Keep upstream TAS2783 power-up in `hw_params()` and before port
  prepare, including on re-prepare after power loss, and power-down in
  `hw_free()`. The DAPM switches still control mute; there is no DAPM
  `Speaker Power` supply.
- **0018:** Keep synchronous SoundWire re-attach handling for RT721 and
  TAS2783. Resume may wait for codec initialization. There is no deferred
  codec resume worker or forced PCM XRUN/restart.
- **0021:** Keep stale-cache invalidation on TAS2783 re-attach and normal
  cache sync for the retained-power path. No blanket write-back of the
  pre-suspend register cache after an amp reset; pre-reset mixer values and
  channel selection are not guaranteed to be restored.

Both `git apply --check --whitespace=error-all` and GNU `patch --dry-run`
with fuzz disabled passed on clean files extracted from the release tarball.
These checks do not verify speaker output, jack detection, or audio recovery
on the laptop after s2idle.
