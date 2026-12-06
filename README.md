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
  SIA3 reports the group shows its state but cannot be controlled. An offline
  panel is never shown as disarmed.
- **Live status** (SIA4): zone open/closed sensors, group set, part-set, unset
  and alarm state, output states and connectivity.
- **Zones and outputs**: every point your panel model supports, that you add, or
  that the panel reports appears with a default label (*Zone 1011*). Add a
  label, function, module and polarity to any of them.
  Each zone is its own device, so it can be placed in the room it covers.
- **Notifications**: SIA3 events sent to all or selected phones, with priorities
  and category or code filters.
- **Diagnostics**: panel clock and drift, panel version, heartbeats, event
  count, connection state.
- **Multiple panels**: one config entry each.

**Not supported:** night setting, forced setting, zone omission and installer
configuration have no confirmed SIA command; use the panel keypad.

## Installation

**Manual:** copy `custom_components/honeywell_galaxy` into Home Assistant's
`config/custom_components/` folder and restart Home Assistant.

**HACS** (only once this repository is public; HACS cannot read private
repositories): add `https://github.com/claesmathias/galaxy-sia-hacs` under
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
   connects as soon as the entry loads and reconnects by itself.

Optional, under the integration's **Configure** menu:

- **Panel**: panel model and address.
- **Zone names** and **Output names**: name every zone or output in one form.
- **SIA Level 4 control**: PIN, port, poll interval, zone alarm/omit polling and
  clock sync.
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
| **Honeywell Galaxy** (the panel) | An alarm panel per group, AC power, battery, connectivity (overall, SIA and SIA4), last event, panel clock, time drift, panel version, last heartbeat, event count and a *Panel* device tracker |
| **One device per zone**, named after the zone | Open/closed state (SIA4), alarm, tamper, trouble and omitted. An *Omit* switch shows the omitted state but cannot omit; use the keypad |
| **Outputs** | Each configured output's on/off state, where the SIA4 poll covers its address (1001–1028) |

- **Areas.** Give each zone device the area it covers, on the zone's device page.
  Its entities follow, so area cards, area targets and voice control pick them
  up. Floors come with the area; labels are yours to add.
- **Names.** A zone's state sensor carries the zone name (*Front door*); the other
  entities are named within it (*Front door Alarm*). A zone device takes its name
  from the zone label and follows it when the label changes, unless you renamed
  the device in Home Assistant.
- **Defaults.** Tamper, trouble and omitted are diagnostics. *Trouble* starts
  disabled; enable it on the zone's device page if you need it.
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

With more than one panel, pass `entry_id`. Every received SIA3 event is also
fired on the event bus as `honeywell_galaxy_sia_event`, for your own automations.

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
`56.4.9`. These have not been tested on a Dimension.

### Ports

| Port | Direction | Use |
|---|---|---|
| 10005 | Home Assistant → panel | SIA Level 4 control |
| 10000 | Panel → Home Assistant | SIA3 event reports |
| 10001 | Panel → Home Assistant | IP-check heartbeats |

If a receiver port on the Home Assistant host is already taken, SIA4 keeps
working and **Repairs** names the busy port.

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
| *Panel did not confirm the SIA4 command* | The panel refused to set, usually because of an open zone or an active fault. Check the keypad display. |
| *Night setting has no confirmed SIA4 command* | Night and forced setting need the panel keypad. |
| Repairs: *no panel connection is switched on* | Neither connection is on, so the entities stay unavailable. Switch on SIA Level 4 control or the SIA receiver under **Configure**. |
| Repairs: *SIA receiver port … is already in use* | Stop the other program on that port, or choose another port under **Configure → SIA notifications**. |
| Repairs: *SIA Level 4 connection to the panel lost*, or *SIA heartbeats from the panel stopped* | The panel or its network link is down. Check that the panel and its Ethernet module are on the network and that the IP address is right. The integration keeps retrying and the message clears itself once the panel answers. |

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
