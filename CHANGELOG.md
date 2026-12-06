# Changelog

## 1.0.0 — 2026-12-06

First release.

- **Setup asks for SIA.** Choose the panel model and address, then SIA Level 4
  control (with its PIN), SIA event reception, or both. At least one must stay
  on, in setup and in **Configure**; an entry with neither switched on gets a
  Repairs issue asking to switch one on.
- **Online means either connection.** The panel's *Connectivity* sensor,
  device tracker and the zones' *Omit* switches count the panel as online
  while SIA4 or SIA3 heartbeats reach it.
- **Read-only groups without SIA4.** With only SIA3 reports, a group's alarm
  panel shows its state but offers no set or unset buttons.
- **Actions.** `arm_away`, `arm_home` and `disarm`; SIA reports also fire the
  `honeywell_galaxy_sia_event` bus event.
- **An empty Outputs device can be deleted** while no output is configured.
