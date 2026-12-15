# NVR Playback

Fast, phone-friendly playback of recordings from a Hikvision NVR in Home Assistant.

**Status: 0.2.** It adds the `custom:nvr-playback-card` viewer, which supports a date and time picker, a zoomable timeline, ½×–8× speed and automatic HD/SD. It also keeps the `nvr_playback.speed_test` action.

## Plan

- **Fetching footage:** footage is fetched in chunks of about 2 minutes, served as MP4 files with HTTP range support. This lets you scrub, pause, resume and change speed, including on iOS.
- **Card:** a dashboard card with a date and time picker, a zoomable timeline, and speed buttons from ½× to 8×.
- **Live view:** live view uses the existing Home Assistant camera streams.

## Setup

Install it through the Marketplace as a custom repository. Restart Home Assistant, then go to *Settings → Devices & services → Add integration → NVR Playback* and enter the NVR's address and login.
