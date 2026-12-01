# Connecting to Gigi via SSH over Bluetooth

This guide explains how to connect your terminal or coding agent IDE (VS Code, Antigravity, Cursor) to a Gigi robot over **Bluetooth SSH**—without changing Wi-Fi or disconnecting the Gigi Web App.

> **How it works:** The Gigi Web App uses Bluetooth RFCOMM **Channel 1**, while Bluetooth SSH runs on **Channel 2**, so both can run at the same time.

---

## Prerequisites

- **OS**: Windows or Linux with Python 3.9+ (uses standard-library Python only—no `pip install` needed).
  - *macOS users:* macOS does not expose raw `AF_BLUETOOTH` sockets to Python. Enable **Gigi Wi-Fi Hotspot** in the Gigi Web App and SSH directly to `ssh orangepi@10.42.0.1` instead.
- **Bluetooth**: Your computer is paired with `gigi-XXX` (replace `gigi-XXX` below with your robot's name, e.g., `gigi-374`).
- **Repository**: You have `tools/bt_ssh.py` from the `gigi` repo.

---

## Step 1: Enable Bluetooth SSH on Gigi

Choose **either** method:

- **From the Gigi Web App (Browser)**: Connect to `gigi-XXX` and click **Enable Bluetooth SSH**.
- **From the Terminal**: Add `--auto-enable` to the bridge command in Step 2 (only works if no browser tab is currently holding Channel 1).

---

## Step 2: Connect from a Terminal

1. Open a terminal in the `gigi` repo folder and start the local Bluetooth-to-SSH bridge:
   ```bash
   python tools/bt_ssh.py --name gigi-XXX
   ```
   *(If you didn't enable Bluetooth SSH in the browser yet, run `python tools/bt_ssh.py --name gigi-XXX --auto-enable`.)*

   Leave this terminal open. You should see:
   ```text
   Listening on 127.0.0.1:2222 -> Bluetooth XX:XX:XX:XX:XX:XX, channel 2
   Run: ssh -p 2222 orangepi@127.0.0.1
   ```

2. In a **second** terminal, connect over SSH:
   ```bash
   ssh -p 2222 orangepi@127.0.0.1
   ```
   - **Username:** `orangepi`
   - **Default password:** `orangepi`
   - **Robot codebase path:** `/home/orangepi/Code/gigi`

---

## Step 3: Connect a Coding Agent / IDE (Remote-SSH)

To let VS Code, Antigravity, or Cursor edit and run code directly on Gigi:

### Option A: Use the running bridge (`127.0.0.1:2222`)
Add this entry to `~/.ssh/config` (`C:\Users\<you>\.ssh\config` on Windows):

```sshconfig
Host gigi-bt
  HostName 127.0.0.1
  Port 2222
  User orangepi
```

Start the bridge from Step 2, then open **Remote-SSH → `gigi-bt`** in your IDE and open `/home/orangepi/Code/gigi`.

### Option B: Automatic bridge via `ProxyCommand` (no separate terminal needed)
Add this to `~/.ssh/config` (update the path to `bt_ssh.py` and your robot name):

```sshconfig
Host gigi-bt
  User orangepi
  ProxyCommand python /full/path/to/gigi/tools/bt_ssh.py --name gigi-XXX --stdio
```

Then connect directly to **Remote-SSH → `gigi-bt`** in your IDE.

---

## Quick Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| `Could not find 'gigi-XXX'` | Make sure Gigi is powered on and paired in your OS Bluetooth settings. |
| `WinError 10051` / `Host is down` | Verify Gigi is paired (not just visible) and finished booting (~45–60s after power-on). |
| `Connection refused` on port `2222` | Make sure `python tools/bt_ssh.py --name gigi-XXX` is running in a terminal. |
| SSH connects, then immediately drops | Make sure **Bluetooth SSH** is enabled on Gigi (via the Web App or `--auto-enable`). |
| Can't re-pair a previously paired PC | Connect once with another computer via the updated Gigi Web App (which auto-patches `JustWorksRepairing = always`) and reboot Gigi. |
