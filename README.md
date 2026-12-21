# SmartAware for Home Assistant

Sends the readings of your sensors in Home Assistant (for example a SmartAware SA-400 tank sensor) to
SmartAware. It only reads sensor values and names: it never switches or changes anything in Home Assistant,
and it only makes outgoing connections, so no ports need to be opened.

## SmartAware integration (recommended, every Home Assistant)

Works on every kind of installation: Home Assistant OS, Container and Core.

**Install with the Marketplace / HACS:** add `https://github.com/French-Vani11a/esp-gateway` as a custom
repository (type: Integration), install **SmartAware**, and restart Home Assistant.

**Or by hand:** copy the folder `custom_components/smartaware` into the `custom_components` folder of your Home
Assistant configuration (create it if it does not exist), and restart Home Assistant.

**Connect:**

1. In SmartAware, open your site, then **Gateways**, and click **Pair gateway** (add a gateway first if there is
   none). You get a code like `K7M4-QX2A`. It works once, for 15 minutes.
2. In Home Assistant: **Settings → Devices & services → Add integration → SmartAware**.
3. Type the code and click **Submit**. SmartAware shows **Connected** within a minute.
4. Add your devices in SmartAware (the **Devices** tab).

If SmartAware asks you to pair again (new Pi, reinstall), Home Assistant shows a notice: get a new code in
SmartAware (**Pair again**) and type it there. If the internet drops, readings wait on this Home Assistant and are
sent later with their original times.

## SmartAware Gateway add-on (Home Assistant OS only)

**Settings → Apps → store (bottom right) → ⋮ → Repositories**, paste `https://github.com/French-Vani11a/esp-gateway`,
then install **SmartAware Gateway**. Setup steps are in the add-on's Documentation tab. Use either the integration
or the add-on, not both.

---

Maintainers: this repository is generated from the SmartAware project (`ha-addon/` and `ha-integration/`, after
`python ha-addon/sync.py` and `python ha-integration/sync.py`). Do not edit the copied gateway code
(`smartaware_gateway/src/`, `custom_components/smartaware/sa_gateway/`) by hand.
