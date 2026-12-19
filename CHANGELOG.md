# Changelog

## 1.3.0 — 2026-12-19

- **Activity log.** Three new sensors on the panel device keep the events the
  panel reports over SIA Level 3, each parsed into code, description, category,
  zone and zone name, group, user, panel text and time:
  - *Activity*: the latest event in one line, and the last 50 in its `events`
    attribute for dashboards. History records every event.
  - *Last set/unset*: the latest set or unset and who did it.
  - *Last alarm*: the latest alarm and its zone.

  They restore their last state, and *Activity* its list, after a restart. See
  *Activity log* in the README. *Last event* is unchanged; like these sensors,
  it comes from SIA3 only.

## 1.2.2 — 2026-12-14

- **Ready for Home Assistant 2027.2.** The *reset required* sensor and the
  *Reset group* button no longer overwrite the `group` attribute that Home
  Assistant 2026.12 gave every entity. Home Assistant warned about this at
  startup, and it stops working in 2027.2. Entity IDs and behaviour are
  unchanged. A test now fails if an entity overwrites a Home Assistant entity
  attribute.

## 1.2.1 — 2026-12-13

Fixes to the SIA3 receiver, checked against the Galaxy Flex installer manual's
event code table and the SIA-Server project:

- **Omitted zones.** A zone is marked omitted on the Galaxy's omit codes (`ZB`,
  `BB`, `FB` and the other `xB` codes) and un-omitted on `xU`. An alarm restore
  (`ZR`) no longer clears the omitted state.
- **Automatic set and system reset.** `CA` is an automatic full set and now sets
  the group; `OR` is a system reset after an alarm and no longer marks the group
  unset. Their descriptions are corrected, as are `ER` (module removed) and `ET`
  (RF NVM fail), and `ER` no longer counts as a trouble restore.
- **Trouble on every zone type.** Low and high resistance on fire, panic,
  hold-up and the other zone types (`xT`, restored by `xJ`) turn on the zone's
  *Trouble* sensor, not only on intruder zones.
- **Reports ended by closing the connection**, as a Galaxy Dimension does, are
  applied instead of dropped. A report cut off in the middle of a block is still
  discarded. The receiver waits 20 seconds for the next block.
- **IP-check heartbeats** are no longer closed from Home Assistant's side: the
  panel closes the connection itself, as it reports *IPCHECK ERR* otherwise when
  its IP-check acknowledgement is set to data.
- **Unloading** no longer waits for an open panel connection to time out.

## 1.2.0 — 2026-12-13

- **Fault zones report trouble.** A zone programmed as *Fault* (function 44,
  SIA `IA`) or *PSU Fault* (function 43, SIA `YP`) now turns on the zone's
  *Trouble* sensor, and its restore (`IR`, `YQ`) turns it off again.
- **Live zone fault over SIA4.** A new option, on by default, polls each zone's
  fault state (`ZS701`) and shows it on the zone's *Trouble* sensor. Like the
  tamper read, it is skipped from then on if the panel does not support it.

## 1.1.0 — 2026-12-13

- **Live tamper and true open/closed per zone.** SIA4 now also polls each
  zone's tamper state and its true open/closed state, so a tampered or faulty
  zone no longer shows as open. Both are on by default; a poll the panel does
  not support is skipped from then on and listed in the diagnostics.
- **Alarm and reset required are separate.** A group shows *Triggered* only
  during an active alarm. When the panel then needs a reset, a *reset required*
  sensor, a Repairs issue and a **Reset group** button appear; they clear
  themselves once the panel reports normal again. New `reset` action.
- **Commands are checked first.** Set, unset and reset are checked against the
  panel's group command table before they are sent, with a clear message when
  they cannot work (already set, not ready, time locked, no reset needed). A
  refused reset says what to check: an active tamper, or Engineer Access 48.2.
- **Optional extra commands**, off by default: forced set (also as *Arm custom
  bypass*, and the `force_arm` action), omitting zones with the *Omit* switch,
  and the `set_output_function` action.
- **More robust protocol handling**: the panel's alternative acknowledge and
  reject replies are accepted, and a timed-out read is told apart from a
  refused one.
- **README**: new *Alarms, tamper and reset* section on remote code levels,
  Engineer Access 48.2, reset levels and the group command table, and an
  *Open questions* section listing what is confirmed on a Flex, what other
  documentation answers, what is still open, and links to that documentation.

## 1.0.1 — 2026-12-13

- **Ready for Home Assistant 2027.12.** Device info is now passed to Home
  Assistant the way 2026.12 expects, instead of being read and changed as a
  dictionary, which stops working in 2027.12. Devices keep their identifiers,
  names and link to the panel.
- **Tested on every supported release.** CI runs the Home Assistant tests on
  2026.10.0, 2026.11 and 2026.12 and the newest release, every week, and fails
  on any deprecated Home Assistant API use.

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
