# Heron connection and restore settings

Heron's network settings live in [`settings/vehicle.toml`](settings/vehicle.toml).
[shared network helper](../bluerobotics/backend/mavlink/network.py) applies the selected
Heron or BlueBoat profile using the same implementation.

| Setting | Value |
| --- | --- |
| Ground-control computer | `192.168.2.1` |
| Subnet mask | `255.255.255.0` (`/24`) |
| Vehicle companion computer | `192.168.2.2` |
| Ground MikroTik antenna | `192.168.2.11` |
| MAVLink endpoint | `udpin:0.0.0.0:14550` |
| Camera endpoint | `tcp://192.168.2.2:5601` |

## Saved Mac Ethernet configuration

Before switching to Surveyor on November 5, 2026, the Mac's Ethernet service
was manually configured as follows:

- Service: `USB 10/100/1000 LAN`
- Interface: `en5` (adapter MAC `00:e0:4c:68:0a:36`)
- IPv4: `192.168.2.1`, subnet mask `255.255.255.0`, no router
- IPv6: Automatic

Launching `mission-control --boat heron` automatically checks and restores this
configuration before opening the app or running an experiment. This also applies
when Heron is selected by default, and includes simulation, `--attach`, and custom
MAVLink endpoints. Offline `--demo`, help and experiment listing skip network setup. On macOS, the helper
recognizes the saved adapter by its MAC address even if its device or service
name changes. If the address or subnet needs changing, macOS opens its standard
administrator password dialog. The application never reads or stores the password.
Cancelling authorization stops startup. Experiment runs perform setup once,
before starting the backend or opening the attached UI.

To restore it independently (without starting an experiment):

```sh
uv run python -m boats.bluerobotics.backend.mavlink.network
```

Or restore the Ethernet service manually:

```sh
sudo networksetup -setmanual 'USB 10/100/1000 LAN' 192.168.2.1 255.255.255.0
networksetup -getinfo 'USB 10/100/1000 LAN'
```

Adapter interface names may change; verify the service with
`networksetup -listallhardwareports` if using another adapter.

For other adapters, with the Heron antenna connected, the network helper
discovers the interface by ARP replies from `192.168.2.11` before configuring it:

```sh
uv run python -m boats.bluerobotics.backend.mavlink.network
```

ARP discovery requires `arping` and administrator authorization; the saved Mac
adapter does not need `arping`. These settings
describe Heron; they do not verify a live Heron connection while Surveyor is attached.
