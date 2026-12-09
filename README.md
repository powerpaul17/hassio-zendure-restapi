# Zendure RestAPI – Home Assistant Integration

**Local control of a Zendure SolarFlow battery in Home Assistant, in three steps.** No cloud account, no MQTT broker, no YAML package. Install from HACS, add the battery, select an operation mode.

**Objective.** The integration optimises two competing goals. The first is the lowest electricity bill: hold the grid exchange at zero, so no energy is exported that the battery could have stored, and none is imported that the battery could have delivered. The second is the lowest cost per kilowatt-hour delivered: a battery is a capital investment that degrades with each relay switch, each direction change and each watt lost in conversion, so the same hardware should deliver as many kilowatt-hours as possible over its service life.

**Zero-export control, once per second.** A fast loop reads the grid meter once per second and corrects symmetrically around zero: surplus PV is stored, household demand is served from the battery, without oscillating between the two.

**Fixed-price contract with solar panels.** `smart_matching` alone charges from surplus PV and discharges to offset household load in the evening; no price sensor is required. [Details](./README2.md#on-a-fixed-price-contract).

**Dynamic tariff.** Price Control schedules charging and discharging per quarter of an hour over today's and tomorrow's prices, accounting for conversion losses and wear, with or without net metering. No automation required.

**Supported meters.** A HomeWizard P1 meter is sufficient on its own; no Zendure meter is required. YouLess, EcoTracker, Shelly Pro 3EM, the Zendure meters and others are supported.

![<image of the dashboard>](images/dashboard.png)

_`smart_matching` stores surplus PV in the battery: it charges at 902 W while the controller keeps the grid within 10 W of zero, steering on the external meter. The integration generates this dashboard, with two additional views: Price Control and History._

**Quick start below** · full detail in the [Technical reference](#technical-reference).

---

## Get started

**1. Enable the local API and disable Zendure's own control** — under EN 18031 the API is off by default. In the Zendure app:

- add **HEMS** — this enables the local API;
- on the device page, switch **Add to HEMS** off — so Zendure's own control does not interfere. Other methods and the app's power settings: [Before you start](./README2.md#before-you-start).

Then exit the app. Verify from a browser: `http://<battery-ip>/properties/report` should return JSON: text in braces `{ … }` containing `"properties"`.

<img src="images/app_add_to_hems.png" width="300" alt="&lt;image of the Add to HEMS switch&gt;"> <img src="images/app_safe_power_setting.png" width="300" alt="&lt;image of the Safe power setting&gt;">

_Left: **Add to HEMS** off on the device page. Right: the **Safe power setting** (hexagon icon at the top right of the HEMS page → Home settings), the charge and discharge ceiling that Home Assistant does not raise._

**2. Install**

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=windsurf&repository=hassio-zendure-restapi&category=integration)

Or manually: on Home Assistant 2026.11 or later, **Settings → Marketplace**, search for **Zendure RestAPI** and install. On earlier versions, **HACS**, search for **Zendure RestAPI**, download and restart Home Assistant.

[![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=zendure_restapi)

**3. Add the devices.** Home Assistant usually discovers the battery and the P1 meter under **Settings → Devices & Services**. Otherwise add **Zendure RestAPI**, select **Zendure battery** and enter the IP address. The dashboard **Zendure RestAPI** appears in the sidebar automatically; an existing dashboard is left unchanged. Set **Operation mode** to `smart_matching` and observe the grid reach zero.

**One controller only.** Disable any other system that steers the battery: Zendure's own control in the app (ZENKI — _Add to HEMS_ off, or _Custom Mode_ without rules), another integration, or a Home Assistant automation that sets the battery's mode or limits. Two controllers on one battery cancel each other; the integration reports this via the _Second controller_ sensor. See [Before you start](./README2.md#before-you-start).

---

## Technical reference

Everything else is in **[README2.md – Technical reference](./README2.md)**:

- [Supported products](./README2.md#supported-products) and [Tested setups](./README2.md#tested-setups) — confidence per model and its basis
- [External meters](./README2.md#an-external-p1-meter) — HomeWizard, YouLess, EcoTracker, Shelly Pro 3EM, Zendure 3CT
- [Operation modes](./README2.md#how-the-controller-works) — the seven modes and when to use each
- [Price control](./README2.md#price-control) — price bands, the day plan, and the fixed tariff
- [How the controller works](./README2.md#how-the-controller-works) — the two loops, the bookkeeping, the safeguards
- [Supported entities](./README2.md#supported-entities) and [The Energy dashboard](./README2.md#the-energy-dashboard)
- [Measured diagnostics](./README2.md#measured-diagnostics) — efficiency, capacity, idle draw, meter delay
- [Debug logging and the sample trace](./README2.md#debug-logging)
- [Guides](./docs/guides.md) — choosing a mode for a contract, steering from an external planner, large loads
- [Changelog](./README2.md#changelog)

---

## More

- [Issues](https://github.com/windsurf/hassio-zendure-restapi/issues) — bugs, questions and [model reports](https://github.com/windsurf/hassio-zendure-restapi/issues/new?template=new_model.yml).
- [Forum topic](https://community.home-assistant.io/t/zendure-restapi-local-zero-export-control-for-solarflow-batteries/1029076) — questions, setups and experiences.

---

> **Disclaimer:** Not affiliated with or endorsed by Zendure. Provided as-is, without warranty. Use at your own risk.

Licence: Apache 2.0 since v1.7.0; v1.6.x and earlier under MIT — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
