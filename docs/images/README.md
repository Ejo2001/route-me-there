# 📸 Screenshots

The [README](../../README.md) shows the three images below. Until they are captured, GitHub renders their alt text
instead. Add them under these exact names:

| File | Alt text in the README | What to show | Suggested capture |
|---|---|---|---|
| `topology.png` | Topology Setup | The **Topology** page (or `/kioskTopology`) with live traffic: several servers, at least one request queued (yellow) and one streaming (emerald), cable labels on, hardware meters on the gateway card | dark theme; 2560×1440, or 5120×1440 to show off the 32:9 kiosk layout |
| `backend.png` | Backend Example | **Backends** with the add / edit dialog open: provider preset, **Test Connection** result, Wake-on-LAN toggle and Max Concurrent Requests | 1600×1000 |
| `route.png` | Route Example | **Model Routes** canvas with a complete rule (trigger ➔ server ➔ fallback, or a race / load balancer) and a Test Request block showing its result | 1600×1000 |

Before committing a screenshot:

- use demo names for servers, users and keys, and make sure no real IP or MAC addresses, API keys, usernames or
  prompts are visible (the kiosk's privacy switches help);
- save as PNG and compress it losslessly (for example with `oxipng -o 4`) to keep the repository small.

The images are documentation only: the application never loads anything from this folder.
