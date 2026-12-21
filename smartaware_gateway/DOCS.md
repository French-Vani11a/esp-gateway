# SmartAware Gateway

Sends the readings of your sensors in Home Assistant (for example a SmartAware SA-400 tank sensor) to
SmartAware, so you can watch them on the SmartAware website.

## Setting it up

1. In SmartAware, open your site, then the **Gateways** tab. Add a gateway (or use the one there) and click
   **Pair gateway**. You get a code like `K7M4-QX2A`. It works once, for 15 minutes.
2. Here in Home Assistant, open this add-on's **Configuration** tab, type the code in **Pairing code**
   and click **Save**.
3. Open the **Info** tab and click **Start**. Turn on **Start on boot**.
4. SmartAware shows **Connected** within a minute. Then add your devices in SmartAware (the **Devices** tab).

## Good to know

- The add-on only reads sensor values and names from Home Assistant. It does not switch anything or change
  any device.
- It only makes outgoing connections to SmartAware. You do not need to open any ports on your router.
- If the internet drops, readings are kept on the Pi and sent when the connection is back.
- To move to a new Pi or after reinstalling, click **Pair again** in SmartAware and enter the new code here.
  The old connection stops working.

## Something wrong?

Open the **Log** tab:

- *"No pairing code yet"*: do steps 1 and 2, then start the add-on again.
- *"Pairing failed"*: the code was wrong, already used or more than 15 minutes old. Get a new code in
  SmartAware, enter it, save, and restart the add-on.
- *"server unreachable"*: the Pi has no internet. The add-on keeps trying by itself.
