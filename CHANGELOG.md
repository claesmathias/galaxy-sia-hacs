# Changelog

## 1.4.0 — 2026-12-22

- **Log panel traffic (TX/RX).** A new **Troubleshooting** step under
  **Configure** logs every block sent to and received from the panel: SIA4
  requests and replies, and SIA3 reports, acknowledgements and IP-check
  heartbeats. The SIA4 PIN is never logged. It is off by default, takes effect
  without reconnecting, and sets only its own logger, so Home Assistant's
  *Enable debug logging* keeps working as before.
- **Quieter debug log.** The per-request `SIA4 → fn=… len=…` lines are gone from
  the normal debug log; the traffic log shows each request in full instead.

## 1.3.1 — 2026-12-21

- **README**: the SIA4 reset and the true open, tamper and fault reads are
  confirmed on a Galaxy Flex 20 (V3.52); a reset from Home Assistant sends no
  SIA3 event.

## 1.3.0 — 2026-12-21

Includes 1.2.4, which was not released on its own.

- **No lost reports.** A report whose panel goes quiet for 20 seconds, or that
  is cut off by a Home Assistant restart, now applies the events whose blocks
  were already acknowledged. The panel takes those as delivered and does not
  send them again, so they were lost before.
- **SIA4 reconnects more sensibly.** The wait between attempts starts again at
  5 seconds only after a session has actually polled the panel. A panel that
  accepts the login but answers nothing, as one still holding an old session
  does, is retried less and less often (up to every 30 seconds) instead of every
  few seconds. A version read that fails after the login now ends the session
  instead of logging *connected* first.
- **A connection that keeps dropping shows in Repairs.** The *SIA Level 4
  connection lost* issue clears only once the connection has stayed up for
  30 seconds, not after one good poll.
- **The panel clock is written only after it was read.** A failed clock read no
  longer leads to a write that cannot work, or to an hourly unchecked write.
- **Tamper and fault do not get stuck.** If the tamper or fault read is turned
  off, the zones' values from it are cleared instead of kept until restart.
- **Commands while disconnected** say that SIA4 is not connected and nothing
  was sent, instead of *the panel did not confirm the command*.
- **SIA3 only:**
  - Without IP-check heartbeats a group's alarm panel is available once the
    panel has sent a report; before, it stayed unavailable.
  - The state is unknown until the first set or unset report, instead of
    *Disarmed* after every restart.
  - An unset or system reset ends a zone's alarm, so *Triggered* does not stay
    on when the panel sends no restore.
- **Activity log.** The *Last event* sensor now carries the parsed event block
  of the latest SIA3 event as recorded attributes: code, description, zone and
  zone name, group, user, panel text, panel time and date, peripheral, value
  and the raw block. History therefore keeps every event. See *Activity log*
  in the README. The state and the other attributes are unchanged.

## 1.2.4 — 2026-12-20

- **Zone reads survive a dropped connection.** A connection reset, the panel
  closing the connection (for example when it restarts) or a corrupted reply
  during the tamper, true open/closed or fault read no longer turns that read
  off until reload. Only a refusal from the panel, or three timeouts in a row,
  turns a read off.
- **No mixed-up replies after a failed request.** A SIA4 request that times
  out or fails half-way now closes the connection, and SIA4 reconnects. Before,
  a late reply could be taken as the answer to the next request, for example
  after a failed panel clock read or a command that timed out.
- **The SIA receiver retries a busy port.** When its port is taken, or the
  listen address is not up yet when Home Assistant starts, the receiver keeps
  trying to bind in the background (after 30 seconds, then up to every
  5 minutes) instead of staying off until reload. The Repairs message clears
  itself once it listens, and the *SIA online* sensor now exists from the start.
- **The heartbeat watchdog keeps running.** An error in one check no longer
  stops it, and a heartbeat restarts it if it ever ended.

## 1.2.3 — 2026-12-20

- **Zone reads survive a network outage.** A timeout no longer turns off the
  tamper, true open/closed or fault read: during an outage it hits whichever
  read is in flight, and the read stayed off until the integration was
  reloaded. A read is now turned off only when the panel refuses it, or leaves
  it unanswered three times in a row. The message that a read is no longer
  polled is now a warning.
- **Faster reconnect.** After a lost connection SIA4 retries after 5, 10 and
  20 seconds and then every 30 seconds, instead of every 60.
- **The log says why a session dropped**, for example a connect timeout, a read
  timeout or a connection closed by the panel.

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
