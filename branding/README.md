# Route Me There: logo kit

The fan-out mark: one request (the amber dot) fanning out to your servers, with the chosen route in emerald.

## Files

| File | Use it for |
|---|---|
| `svg/rmt-lockup-rmt-on-dark.svg` / `-on-light.svg` | Main logo: mark + **RMT** + "Route Me There" |
| `svg/rmt-lockup-wordmark-on-dark.svg` / `-on-light.svg` | Wide spaces: mark + "Route Me There" on one line (README header, login page) |
| `svg/rmt-mark-on-dark.svg` / `-on-light.svg` | The mark on its own, from about 48 px up |
| `svg/rmt-mark-small-on-dark.svg` / `-on-light.svg` | Heavier strokes and smaller arrowheads for 16–48 px |
| `svg/rmt-mark-mono.svg` | One colour (`currentColor`), for single-colour use |
| `svg/rmt-app-icon.svg`, `png/rmt-icon-192.png`, `png/rmt-icon-512.png` | App / PWA icon (dark rounded tile) |
| `favicon/favicon.svg` | Browser tab icon; switches colours with the browser's light/dark theme |
| `favicon/favicon.ico` | 16, 32 and 48 px fallback for older browsers |
| `favicon/apple-touch-icon.png` | 180 px, square; iOS rounds the corners itself |
| `favicon/rmt-icon-small.svg` | Source of the `.ico` (small mark on the dark tile) |
| `terminal/banner.py` | Startup banner, no dependencies (see the docstring) |

"on-dark" files have light lines and go on dark backgrounds; "on-light" files are the reverse.
The lettering is Space Grotesk (SIL Open Font License), already converted to outlines, so no
font files or font CDN are needed.

## Colours

| Role | On dark | On light |
|---|---|---|
| Lines and lettering | `#E6EEEC` | `#0C1417` |
| Chosen route (emerald) | `#34D399` | `#059669` |
| Request dot (amber) | `#FBBF24` | `#D97706` |
| Tagline | `#8FA3A8` | `#4A5C62` |
| Icon tile | `#0F181C` | – |

## Snippets

Web UI `<head>` (files served from the site root):

```html
<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
```

GitHub README header that follows the reader's light/dark theme:

```html
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/rmt-lockup-wordmark-on-dark.svg">
  <img alt="Route Me There" src="docs/images/rmt-lockup-wordmark-on-light.svg" height="64">
</picture>
```

Terminal:

```python
from app.banner import print_banner

print_banner(extra=["inference  http://0.0.0.0:8000/v1", "admin      https://0.0.0.0:8443"])
```
