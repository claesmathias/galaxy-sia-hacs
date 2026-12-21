# Galaxy SIA for Home Assistant

Monitor and control a **Honeywell Galaxy** alarm panel from Home Assistant over
SIA. The integration talks to the panel directly over the network: no MQTT broker,
cloud service or extra hardware.

It combines two connections; use either or both:

- **SIA Level 4 control**: live zone, group and output status every 1–2 seconds,
  instant arming and panel clock sync.
- **SIA Level 3 reports**: events pushed by the panel, delivered as Home Assistant
  notifications.

Tested on a Galaxy Flex 20 (firmware 3.52). Requires **Home Assistant 2026.10 or
newer**.

## Features

- **Alarm panel per group**: full set, part set and unset over SIA4. With only
  SIA3 reports the group shows its state but cannot be controlled; its state is
  unknown until the first set or unset report, and an unset or system reset
  ends a zone's alarm. An offline panel, or one not yet reported, is never
  shown as disarmed.
- **Live status** (SIA4): zone open/closed and tamper sensors, group set,
  part-set, unset and alarm state, output states and connectivity.
- **Alarms and reset** (SIA4): a group shows *Triggered* only during an active
  alarm. When the panel then needs a reset, a *reset required* sensor, a Repairs
  issue and a *Reset* button appear for that group; see
  [Alarms, tamper and reset](#alarms-tamper-and-reset).
- **Checked commands**: each set, unset or reset is checked against the panel's
  group state before it is sent, with a clear message when it cannot work
  (for example *The group is already set*).
- **Zones and outputs**: every point your panel model supports, that you add, or
  that the panel reports appears with a default label (*Zone 1011*). Add a
  label, function, module and polarity to any of them.
  Each zone is its own device, so it can be placed in the room it covers.
- **Notifications**: SIA3 events sent to all or selected phones, with priorities
  and category or code filters.
- **Activity log** (SIA3): the *Last event* sensor carries each received event
  block, parsed, and history keeps every one; see [Activity log](#activity-log).
- **Diagnostics**: panel clock and drift, panel version, heartbeats, event
  count, connection state.
- **Multiple panels**: one config entry each.

**Optional extra commands:** forced set, zone omit and output functions are
documented SIA4 commands that have not yet been confirmed on every panel. They
are off until you turn on **Allow forced set, zone omit and output functions**
under **Configure → SIA Level 4 control**.

**Not supported:** night setting and installer configuration have no SIA4
command; use the panel keypad.

## Installation

**Manual:** copy `custom_components/honeywell_galaxy` into Home Assistant's
`config/custom_components/` folder and restart Home Assistant.

**HACS:** add `https://github.com/claesmathias/galaxy-sia-hacs` under
HACS → Integrations → Custom repositories as an **Integration**, install
**Galaxy SIA**, then restart Home Assistant.

## Configuration

1. Go to **Settings → Devices & services → Add integration → Galaxy SIA**.
2. Choose the panel model and enter the panel address. The model creates every
   zone and output it supports; choose *Not listed* to get only the points you
   add or the panel reports.
3. Choose the connections:
   - **SIA Level 4 control**: enter the panel's remote-access PIN.
   - **Receive SIA events**: Home Assistant listens on the event port
     (default **10000**) and the heartbeat port (default **10001**). Optionally
     list the account numbers to accept.

   At least one is required. Setup itself does not contact the panel; SIA4
   connects as soon as the entry loads and reconnects by itself: after 5, 10
   and 20 seconds, then every 30 seconds, and from 5 seconds again once a
   session has polled the panel. A command sent while SIA4 is down is not sent
   and says so. With SIA3 only and no IP-check heartbeats, a group is available
   once the panel has sent a report.

Optional, under the integration's **Configure** menu:

- **Panel**: panel model and address.
- **Zone names** and **Output names**: name every zone or output in one form.
- **SIA Level 4 control**: PIN, port, poll interval, clock sync and what to poll:
  - zone alarm and omit;
  - **true zone open/closed** (on by default). Without it, a tampered, masked or
    faulty zone shows as open;
  - **zone tamper** (on by default), for a live tamper state per zone;
  - **zone fault** (on by default), for a live fault state per zone, shown on
    the zone's *Trouble* sensor;
  - **Allow forced set, zone omit and output functions** (off by default).

  A poll the panel does not support is skipped from then on and listed in the
  diagnostics.
- **SIA notifications**: the receiver, heartbeat monitoring and where
  notifications go.
- **Event priorities**: set how urgently each event type arrives on a phone.

To give a single zone or output its label, function, module and polarity, use
**Add zone** and **Add output** on the integration page.

## Devices and entities

Each panel appears as a **Honeywell Galaxy** device with its zones and outputs
connected to it:

| Device | Entities |
|---|---|
| **Honeywell Galaxy** (the panel) | An alarm panel per group, a *Reset group* button and a *reset required* sensor per group (SIA4), AC power, battery, connectivity (overall, SIA and SIA4), last event, panel clock, time drift, panel version, last heartbeat, event count and a *Panel* device tracker |
| **One device per zone**, named after the zone | Open/closed state (SIA4), alarm, tamper, trouble and omitted. An *Omit* switch shows the omitted state; it omits and restores the zone only with the extra commands option on |
| **Outputs** | Each configured output's on/off state, where the SIA4 poll covers its address (1001–1028) |

- **Areas.** Give each zone device the area it covers, on the zone's device page.
  Its entities follow, so area cards, area targets and voice control pick them
  up. Floors come with the area; labels are yours to add.
- **Names.** A zone's state sensor carries the zone name (*Front door*); the other
  entities are named within it (*Front door Alarm*). A zone device takes its name
  from the zone label and follows it when the label changes, unless you renamed
  the device in Home Assistant.
- **Defaults.** Tamper, trouble and omitted are diagnostics. *Trouble* starts
  disabled; enable it on the zone's device page if you need it. It turns on
  for a high or low resistance, a *Fault* or *PSU Fault* zone (SIA3 `IA`/`YP`),
  or a live SIA4 zone fault.
- **Online.** The panel counts as online, and its tracker as *home*, while
  either SIA4 or SIA3 heartbeats reach it.
- **Removed zones.** A zone that disappears while Home Assistant runs takes its
  device with it. A zone device left over from before a restart, for a zone the
  model, configuration and panel no longer have, can be deleted from its device
  page, and so can the *Outputs* device while no output is configured.

## Actions

| Action | Use |
|---|---|
| `honeywell_galaxy.arm_away` | Full set a group over SIA4 (`group`, default `A`) |
| `honeywell_galaxy.arm_home` | Part set a group over SIA4 |
| `honeywell_galaxy.disarm` | Unset a group over SIA4 |
| `honeywell_galaxy.reset` | Reset a group after an alarm or tamper (see below) |
| `honeywell_galaxy.force_arm` | Forced set: set the group and omit its open zones. Needs the extra commands option |
| `honeywell_galaxy.set_output_function` | Switch all outputs with an output function number (`function` 1–100, `on`, `group` or `all`). Needs the extra commands option |

`group` is a letter `A`–`Z` (A is panel group 1, A1) or `G27`–`G32`. The alarm
panel entity offers forced set as *Arm custom bypass* when the extra commands
are on. Its attributes `alarm_state`, `ready_state` and `reset_required` show
what the panel reports.

With more than one panel, pass `entry_id`. Every received SIA3 event is also
fired on the event bus as `honeywell_galaxy_sia_event`, for your own automations.

## Activity log

The **Last event** sensor shows the latest event the panel reported over **SIA
Level 3**. SIA4 polls the panel's state and reports no events, so with SIA4
alone it stays empty.

Its state is the code and description (`CL — Closing (Arm)`). Its attributes
are the event block, parsed:

| Attribute | Example | From the event block |
|---|---|---|
| `event_time` | `2026-12-19 10:28:04` | When Home Assistant received it |
| `code`, `description` | `CL`, `Closing (Arm)` | The two-letter SIA code |
| `zone`, `zone_name` | `1011`, `Front door` | The number after the code, and that zone's name |
| `group_id` | `1` | `ri`, as the panel sends it (group 1 is A) |
| `user` | `007` | `id` |
| `text` | `Mathias` | The ASCII block after the event: the zone or user label |
| `panel_time`, `panel_date` | `10:28` | `ti` and `da`, the panel's own clock |
| `peripheral`, `value` | | `pi` and `va`, when sent |
| `raw` | `ti10:28/id007/ri1/CL` | The block as received |

These attributes are recorded, so **History** and the **Logbook** keep every
event for as long as the recorder keeps history. The live snapshots
(`recent_events`, `groups`, `zones`) are not saved in the database.
`recent_events` holds the last 20 events since Home Assistant started.

## Alarms, tamper and reset

The panel reports each group's alarm state as *normal*, *alarm* or *reset
required*, and its readiness as *not ready*, *set*, *part set*, *ready* or *time
locked*.

- **Alarm**: the alarm panel entity shows *Triggered*.
- **Reset required**: after the alarm is silenced (unset), a group can still need
  a reset before it can be used normally. The entity then shows its armed state
  again, its *reset required* sensor turns on, a **Repairs** issue appears, and
  the **Reset group** button becomes available. All three clear themselves once
  the panel no longer reports a reset.

**Who may reset.** The SIA4 connection logs in with the **remote code** (user
100, default `543210`). On a Galaxy Flex that code has **level 8** and access to
all groups. Whether a remote reset is allowed is set separately:

| Menu | Setting |
|---|---|
| `48.2 Engineer Access` | **Full SIA access** lets SIA4 reset the panel after an alarm; **Limited SIA access** allows every other command but not the reset. Pick by the text on the keypad: Flex manual editions disagree on whether Full is `48.2.0` or `48.2.1`. Menu 48 is the manager's menu |
| `51.06 System Reset`, `51.07 Tamper Reset`, `51.22 PA Reset` | The user level needed to reset each alarm type, per group: 3–5 a user, 6 the manager, 7 the engineer. Default 3 |
| `51.65 Reset Levels` | Sets the three levels above at once |
| `51.55.3 Reduced Resets` | Lets a user reset some alarms that would otherwise need the engineer |

For reference, the codes and their levels on a Flex:

| Code | User | Level | Default |
|---|---|---|---|
| Manager | 98 | 6 | `1234` |
| Engineer | 99 | 7 | `112233` |
| Remote | 100 | 8 | `543210` |

When the level is too low the keypad shows *CALL MANAGER* or *ENGINEER RESET
REQUIRED*. A **tamper** (on a zone or a module) cannot be reset while it is still
active: restore it first. Whether the remote code's level 8 counts as an engineer
reset for a level-7 setting is not documented; if a reset from Home Assistant is
refused, use the keypad with the required code.

A reset from Home Assistant is **not reported** over SIA3: the panel sends no
*System Reset* (`OR`) event for it, while a reset at the keypad does (for
example *FAULT RST MGR.*). The event log and notifications therefore do not show
it; the *reset required* sensor turning off does.

**Reset on the alarm panel card.** Home Assistant's alarm panel card has fixed
set and unset buttons, and an integration cannot add one. Stack it with the
group's **Reset group** button, shown only while the panel needs a reset.
Replace the entity IDs with your own:

```yaml
type: vertical-stack
cards:
  - type: alarm-panel
    entity: alarm_control_panel.galaxy_group_a
    states:
      - arm_home
      - arm_away
  - type: conditional
    conditions:
      - condition: state
        entity: binary_sensor.galaxy_group_a_reset_required
        state: "on"
    card:
      type: button
      entity: button.galaxy_reset_group_a
      name: Reset group A
      icon: mdi:restart-alert
      tap_action:
        action: perform-action
        perform_action: button.press
        target:
          entity_id: button.galaxy_reset_group_a
        confirmation:
          text: Reset group A on the panel?
```

The same works with a **Tile** card for the group; its *Alarm modes* feature
gives the set and unset buttons.

**Which commands the panel accepts.** Before sending, the integration checks the
group against this table, from the Galaxy SIA4 documentation (0 unset, 1 full
set, 2 part set, 3 reset, 5 forced set):

| Alarm state | Not ready | Set | Part set | Ready | Time locked |
|---|---|---|---|---|---|
| Normal | forced | unset | unset | full, part | — |
| Alarm | forced | unset | unset | full, part | unset |
| Reset required | reset, forced | reset, unset | reset, unset | reset, full, part | reset |

## Open questions

Some parts of the SIA4 protocol are documented, mainly by the
[openGalaxy](https://github.com/mkontsek/openGalaxy) project, but not yet
confirmed on a Galaxy Flex. openGalaxy was written for the Galaxy Dimension and
Classic over RS232, with limited Flex support. The integration handles these
parts carefully. Reports from other panels (with a debug log and the panel model
and firmware) are welcome on the
[issue tracker](https://github.com/claesmathias/galaxy-sia-hacs/issues).

Confirmed on a Galaxy Flex 20 (firmware 3.52): full set, part set and unset of
group A1; the **reset** of group A1 after a module tamper (see below); the group
state and alarm reads; the zone open/alarm/omit reads; the true open, tamper and
fault reads (`ZS201`, `ZS301`, `ZS701`); the output read; zones 1001–1008 and
1011–1018.

The reset was confirmed with *Full SIA access* set in 48.2 and while the
engineer was logged in at the keypad: the panel reported *reset required* after
the engineer's tamper reset, and the **Reset group** button cleared it within
one poll. A reset with nobody logged in is not yet confirmed.

### Answered by other documentation

These are documented elsewhere but still not tested on a Flex by this project:

| Question | What the documentation says |
|---|---|
| Do **forced set**, **abort set** and **zone omit** exist on a Flex? | Yes: the Crestron Flex driver offers *Force Set* and *Abort Set* per group and *Omit*/*UnOmit* per zone. Maxxess documents force set and omit/un-omit for the Dimension and lists the Flex 3 as compatible. A zone can only be omitted when its **Omit** option (menu 52, option 04) is on. |
| Do the **tamper**, fault, mask and resistance reads exist? | Yes on the Dimension: the HSYCO integration reads all of them per zone. |
| How are **zones 1021 and up** numbered on a Flex? | The Flex installer manual uses one line with RIOs 00–12, where RIOs 100 and 101 are on board; RIO 102 is 1021–1028, and so on. This matches the integration's one byte per RIO, in order. The gap openGalaxy shows is on the multi-line Dimension and Classic. |
| Can **single outputs** be switched? | Yes on the Dimension: HSYCO (up to 256 outputs) and Axxon switch outputs one by one. The Crestron Flex driver has no output control. |
| How many **groups**? | Up to 32 (A1–D8), as the integration assumes; HSYCO also uses 1–32. |

### Still open

| Question | What the integration does now |
|---|---|
| Does a SIA4 reset work with **nobody logged in** at the keypad, and does the remote code's **level 8** pass a reset level (51.06, 51.07, 51.22) set to 7? | Confirmed only with the engineer logged in. The Flex installer manual says a SIA level 4 user "can reset the panel after an alarm signal" with *Full SIA access*. The integration sends the reset only while the panel reports *reset required*; if the panel refuses, it says to check 48.2 and restore any tamper. Otherwise reset at the keypad. |
| What is the factory default of **Engineer Access 48.2**? | Not stated in any manual found; check it on the panel. |
| Do **output functions** (`OR<function>`) work on a Flex? | Off until you turn on the extra commands option, like forced set and zone omit. |
| What is the byte layout for **switching a single output** on a Flex? | Not implemented; outputs are switched by function number only. |
| **Abort set** (`SA<g>*4`) | Never sent. |
| Is the **IP-check heartbeat timestamp** plain UTC? [SIA-Server](https://github.com/ZebMcKayhan/SIA-Server) adds a fixed 15 hours to it to get local time. | Read as UTC for the *panel time* and *time drift* sensors. Untested here; with SIA4 clock sync on, the SIA4 clock read is the reliable drift. |

### Documentation used

- [openGalaxy](https://github.com/mkontsek/openGalaxy): the SIA4 command strings
  (`0.14/source/src/server/Galaxy.cpp`, `Galaxy.hpp`, `API.TXT`).
- [Galaxy Flex Installer Manual](https://www.bosse-elektrotechniek.nl/wp-content/uploads/2020/12/Galaxy-Flex-Installation-Manual-EN.pdf)
  and the [Galaxy Flex V3 Installer Manual](https://modernalarm.hu/dok/galaxy/Flex_install%20manual_en.pdf):
  user levels, Engineer Access 48.2, reset levels, zone addressing.
- Crestron *Honeywell Flex SIA* driver:
  [Controller](https://applicationmarket.crestron.com/content/Help/Honeywell/Honeywell%20Flex%20SIA%20v1.0%20Help%20-%20Controller.pdf),
  [Group](https://applicationmarket.crestron.com/content/Help/Honeywell/Honeywell%20Flex%20SIA%20v1.0%20Help%20-%20Group.pdf),
  [Zone](https://applicationmarket.crestron.com/content/Help/Honeywell/Honeywell%20Flex%20SIA%20v1.0%20Help%20-%20Zone.pdf).
- [Maxxess AN-156, Galaxy Intrusion Integrator](https://maxxess-systems.com/wp-content/portal/application-notes/AN-156-Configuring-the-Galaxy-Intrusion-Integrator.pdf).
- [HSYCO Galaxy integration](https://wiki.hsyco.com/3.8/index.php/Galaxy).
- [Axxon Galaxy Dimension settings guide](https://docs.axxonsoft.com/confluence/download/attachments/119832656/GalaxySettingsGuide.pdf?api=v2).
- [SelfMon virtualisation module manual](https://www.selfmon.uk/manuals/LCE-K3/LCE-K3-MANUAL.pdf):
  SIA4 zone and group polling on the Flex.
- [SIA-Server](https://github.com/ZebMcKayhan/SIA-Server): a Galaxy SIA3 event
  and IP-check receiver; how a Galaxy Dimension ends a report and how the panel
  expects an IP-check reply.
- The Galaxy Flex installer manual, appendix B: the SIA event codes and what
  each means on a Galaxy.

## Panel setup

Use the panel's engineer access. The menu numbers are for a **Galaxy Flex V3** and
can differ with firmware and keypad language. Keep any existing alarm receiving
centre route and add Home Assistant as an extra receiver.

**SIA Level 4 control.** Under **Communications [56] → Remote Control [56.5]**:

| Menu | Setting |
|---|---|
| `56.5.1.2.1 Ethernet` | **Enable** (SIA4 control on TCP 10005) |
| `56.5.1.1.2.1`–`.5 IP Address 1–5` | Home Assistant's LAN IP, so only that host can control the panel |
| `56.3.3.5 Encrypt` | **SIA Control [2] = 0 (Disabled)** |

The SIA4 PIN is the panel's remote-access PIN. It crosses the network unencrypted
on every login, so change it from the factory default (543210).

**SIA Level 3 notifications.**

| Menu | Setting |
|---|---|
| `56.3.3.5 Encrypt` | **Alarm Report [1] = 0 (Disabled)**, and **IP Check [3]** if used |
| `56.1.1.1.4.1 Destination` | Home Assistant's LAN IP and port **10000** |
| `56.1.1.1.4.2 Format` | **SIA**, **Level 3** |
| `56.1.2.1.1 Account No` | The reporting account. Add it to the allowed accounts in Home Assistant, or leave that list empty |
| `56.1.2.1.2 Triggers` | The events to report |
| `56.3.3.7 IP Check Cfg` | Optional heartbeat interval (`00:00` disables it), received on port **10001** |

The destination must be the LAN IP of the machine running Home Assistant, not
`127.0.0.1` or a Docker container address. Send a test with **Eng. Test
(`56.7.1`)** and look for `honeywell_galaxy_sia_event` in **Developer tools → Events**.

On a **Galaxy Dimension** the equivalent settings are under **Ethernet/GPRS
[56.4]**: alarm reporting in `56.4.2` (SIA Level 3 over TCP) and encryption in
`56.4.9`. These have not been tested on a Dimension. A Dimension ends each
report by closing the connection instead of sending an end-of-data block; the
receiver applies the events either way.

### Ports

| Port | Direction | Use |
|---|---|---|
| 10005 | Home Assistant → panel | SIA Level 4 control |
| 10000 | Panel → Home Assistant | SIA3 event reports |
| 10001 | Panel → Home Assistant | IP-check heartbeats |

If a receiver port on the Home Assistant host is already taken, or the listen
address is not up yet, SIA4 keeps working, **Repairs** names the port, and the
receiver keeps trying to bind in the background (after 30 seconds, then up to
every 5 minutes). The message clears itself once the receiver is listening.

## Troubleshooting

**Download diagnostics.** Go to **Settings → Devices & services → Galaxy SIA**,
open the **⋮** menu of the panel entry and choose **Download diagnostics**. A
device page (the panel, a zone or *Outputs*) has the same option for just that
device. The file holds connection and panel state, zone and output flags, active
Repairs issues and the settings that are safe to share. It never contains the
PIN, IP addresses, account numbers, notification targets, or zone, output or
user names.

**Debug logging.** On the same **⋮** menu choose **Enable debug logging**,
reproduce the problem, then choose **Disable debug logging**: Home Assistant
downloads the log. The PIN is never logged.

| You see | What to do |
|---|---|
| *Retrying setup: Could not initialize the Galaxy SIA connections* | Setup failed in Home Assistant before any panel contact; it retries by itself. If it keeps failing, enable debug logging, reload the integration and report the log. |
| *Enable SIA Level 4 control in the integration options to arm or unset* | The entry only receives SIA3 reports. Turn on SIA Level 4 control under **Configure**. |
| *Panel did not confirm the SIA4 command* | The panel did not answer, or its answer was not understood. Check the panel and the network connection. |
| *The panel refused the command* | The panel would not set, usually because of an open zone or an active fault. Check the keypad display. |
| *Night setting has no SIA4 command* | Night setting needs the panel keypad. |
| *The panel refused the reset* | Restore any tamper first, and set **Engineer Access 48.2** to *Full SIA access*. See [Alarms, tamper and reset](#alarms-tamper-and-reset). |
| *The group is not ready to set* | Close or omit the open zones, or use forced set (needs the extra commands option). |
| *Forced set, zone omit and output functions are off* | Turn on **Allow forced set, zone omit and output functions** under **Configure → SIA Level 4 control**. |
| *The group is time locked* | The panel accepts no command for that group until the time lock ends. |
| Repairs: *no panel connection is switched on* | Neither connection is on, so the entities stay unavailable. Switch on SIA Level 4 control or the SIA receiver under **Configure**. |
| Repairs: *SIA receiver port … is already in use* | Stop the other program on that port, or choose another port under **Configure → SIA notifications**. The receiver binds by itself once the port is free. |
| Repairs: *SIA Level 4 connection to the panel lost*, or *SIA heartbeats from the panel stopped* | The panel or its network link is down. Check that the panel and its Ethernet module are on the network and that the IP address is right. The integration keeps retrying and the message clears itself once the connection has stayed up for 30 seconds, so a link that keeps dropping stays listed. |

**Reporting a problem.** Open an issue on the
[issue tracker](https://github.com/claesmathias/galaxy-sia-hacs/issues)
with the diagnostics file, a debug log covering the problem, your Home Assistant
version, and the panel model and firmware.

## Development

```sh
pip install -r requirements-test.txt && python -m pytest tests     # protocol and logic
pip install homeassistant==2026.10.3 pytest pytest-asyncio
python -m pytest tests_ha                                          # Home Assistant lifecycle
ruff check . && ruff format --check .                              # lint and format
```

`docker compose up -d --wait` starts a local Home Assistant at
<http://127.0.0.1:8124> with the integration mounted from this checkout. To receive
SIA reports from a real panel, add the overlay:
`HA_SIA_BIND_ADDRESS=<host LAN IP> docker compose -f compose.yaml -f compose.sia.yaml up -d`.
`tools/sia_test_client.py` sends test reports to the receiver.

The protocols are documented in the module docstrings: `sia4.py` (SIA Level 4)
and `sia_server.py` (SIA Level 3).

## License

[MIT](LICENSE)
