# NVR Playback

Fast, phone-friendly playback of recordings from a Hikvision NVR in Home Assistant.

**Status: 0.3 (playback plus live view)

## Plan

- **Fetching footage:** footage is fetched in chunks of about 2 minutes, served as MP4 files with HTTP range support. This lets you scrub, pause, resume and change speed, including on iOS.
- **Card:** a dashboard card with a date and time picker, a zoomable timeline, and speed buttons from ½× to 8×.
- **Live view:** live view uses the existing Home Assistant camera streams.

## Setup

Install it through the Marketplace as a custom repository. Restart Home Assistant, then go to *Settings → Devices & services → Add integration → NVR Playback* and enter the NVR's address and login.

## Live view

The card starts in live view, using Home Assistant's own camera stream
(WebRTC or HLS), and switches to recordings when you drag the timeline,
step back, pause or pick a time. Press **Live** to return. Map NVR channels
to camera entities if the names don't match:

```yaml
type: custom:nvr-playback-card
start: live            # or playback
live_entities:
  1: camera.front_garden_front
  2: camera.front_garden_driveway
```
