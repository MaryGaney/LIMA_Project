#!/usr/bin/env bash

# Paths and display
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
BASE_DIR="$( dirname "$SCRIPT_DIR" )"
export DISPLAY=:0
export XAUTHORITY="/home/orangepi/.Xauthority"
LOG_DIR="$BASE_DIR/Logs"
mkdir -p "$LOG_DIR"

# Start onboard LEDs in heartbeat mode
for LED_DIR in /sys/class/leds/*; do
  [ -d "$LED_DIR" ] || continue
  echo heartbeat > "$LED_DIR/trigger" 2>/dev/null || true
  chmod 666 "$LED_DIR/trigger" "$LED_DIR/brightness" 2>/dev/null || true
done

# Virtual environment
if [ -f "$BASE_DIR/venv/bin/activate" ]; then
  echo "[*] Activating venv..."
  source "$BASE_DIR/venv/bin/activate"
elif [ -f "$BASE_DIR/.venv/bin/activate" ]; then
  echo "[*] Activating .venv..."
  source "$BASE_DIR/.venv/bin/activate"
fi

PYTHON_EXEC="python3"
if [ -f "$BASE_DIR/venv/bin/python" ]; then
  PYTHON_EXEC="$BASE_DIR/venv/bin/python"
elif [ -f "$BASE_DIR/.venv/bin/python" ]; then
  PYTHON_EXEC="$BASE_DIR/.venv/bin/python"
fi

echo "Starting Gigi Bluetooth Hub"
echo "Base: $BASE_DIR"
echo "Logs: $LOG_DIR"

if [ "$EUID" -ne 0 ]; then
  echo "[!] Run as root or via sudo."
  echo "    sdptool and rfcomm may require root."
fi

# Expand cloned root partition and filesystem
ROOT_PART="$(findmnt -n -o SOURCE / 2>/dev/null || true)"
if [ "$ROOT_PART" = "/dev/mmcblk0p2" ]; then
  sgdisk -e /dev/mmcblk0 >/dev/null 2>&1 || true
  FREE_SECTORS="$(sgdisk -p /dev/mmcblk0 2>/dev/null | awk '/Total free space is/ {print $5}')"
  if [ -n "$FREE_SECTORS" ] && [ "$FREE_SECTORS" -gt 2097152 ] 2>/dev/null; then
    echo "[*] Expanding /dev/mmcblk0p2..."
    echo ", +" | sfdisk -N 2 --no-reread /dev/mmcblk0 >/dev/null 2>&1 || parted -s /dev/mmcblk0 resizepart 2 100% >/dev/null 2>&1 || true
    partprobe /dev/mmcblk0 >/dev/null 2>&1 || partx -u /dev/mmcblk0 >/dev/null 2>&1 || true
    resize2fs /dev/mmcblk0p2 >/dev/null 2>&1 || true
  fi
fi

# Disable crash popups
echo "[*] Disabling crash popups..."
rm -f /var/crash/* || true
if [ -f /etc/default/apport ]; then
  if grep -qE '^[[:space:]]*enabled[[:space:]]*=' /etc/default/apport; then
    sed -i 's/^[[:space:]]*enabled[[:space:]]*=.*/enabled=0/' /etc/default/apport || true
  else
    printf '\nenabled=0\n' >> /etc/default/apport || true
  fi
else
  printf 'enabled=0\n' > /etc/default/apport || true
fi
rm -f /etc/xdg/autostart/update-notifier.desktop || true
pkill -f '[a]pport' || true
pkill -f '[u]pdate-notifier' || true

# Resolve identity before powering Bluetooth
BT_NAME="$(PYTHONPATH="$BASE_DIR/src" "$PYTHON_EXEC" -m gigi.hardware.identity --bt-name || true)"
BT_NAME="${BT_NAME:-gigi}"
BT_MAC="$(PYTHONPATH="$BASE_DIR/src" "$PYTHON_EXEC" -m gigi.hardware.identity --bt-mac || true)"
export GIGI_BT_NAME="$BT_NAME"
export GIGI_BT_MAC="$BT_MAC"
echo "BT Name: $BT_NAME"
echo "BT MAC:  $BT_MAC"

printf '%s\n' "$BT_NAME" > /etc/hostname || true
printf 'PRETTY_NAME=%s\n' "$BT_NAME" > /etc/machine-info || true
hostname "$BT_NAME" || true
hostnamectl set-hostname "$BT_NAME" || true

# Remove hardcoded monitor overrides so any connected HDMI/DP screen works via EDID,
# and ensure both PCA9685 I2C buses (i2c1-m4 on pins 3/5 and i2c5-m3 on pins 27/28) are enabled.
if [ -f /boot/orangepiEnv.txt ]; then
  if grep -q 'video=HDMI-A-1:' /boot/orangepiEnv.txt 2>/dev/null; then
    echo "[*] Clearing hardcoded HDMI video mode from /boot/orangepiEnv.txt..."
    sed -i -E 's/^extraargs=.*video=HDMI-A-1:[^[:space:]]*/extraargs=cma=128M/' /boot/orangepiEnv.txt || true
  fi
  if grep -q '^overlays=' /boot/orangepiEnv.txt 2>/dev/null; then
    sed -i -E 's/^overlays=.*/overlays=i2c1-m4 i2c5-m3/' /boot/orangepiEnv.txt || true
  else
    printf '\noverlays=i2c1-m4 i2c5-m3\n' >> /boot/orangepiEnv.txt || true
  fi
fi
rm -f /home/orangepi/.config/autostart/display-setup.desktop \
      /home/orangepi/set_monitor_config.sh \
      /home/orangepi/.config/xfce4/xfconf/xfce-perchannel-xml/displays.xml \
      /home/orangepi/.config/monitors.xml || true

# Configure ALSA audio so both connected display (HDMI-A-1 hw:0,0 or DP-1 hw:1,0) and 3.5mm jack (ES8388 hw:2,0) work
echo "[*] Configuring ALSA audio outputs and unmuting ES8388..."
amixer -c 2 set Headphone on >/dev/null 2>&1 || true
amixer -c 2 set Speaker on >/dev/null 2>&1 || true
amixer -c 2 set PCM 100% >/dev/null 2>&1 || true
amixer -c 2 set 'Output 1' 100% >/dev/null 2>&1 || true
amixer -c 2 set 'Output 2' 100% >/dev/null 2>&1 || true

DISPLAY_AUDIO_HW="hw:0,0"
DISPLAY_AUDIO_CARD="0"
if [ -f /sys/class/drm/card0-DP-1/status ] && [ "$(cat /sys/class/drm/card0-DP-1/status 2>/dev/null)" = "connected" ]; then
  DISPLAY_AUDIO_HW="hw:1,0"
  DISPLAY_AUDIO_CARD="1"
fi

cat << EOF > /etc/asound.conf || true
defaults.pcm.card $DISPLAY_AUDIO_CARD
defaults.ctl.card $DISPLAY_AUDIO_CARD

pcm.multi_out {
    type multi
    slaves.a.pcm "$DISPLAY_AUDIO_HW"
    slaves.a.channels 2
    slaves.b.pcm "hw:2,0"
    slaves.b.channels 2
    bindings.0.slave a
    bindings.0.channel 0
    bindings.1.slave a
    bindings.1.channel 1
    bindings.2.slave b
    bindings.2.channel 0
    bindings.3.slave b
    bindings.3.channel 1
}

pcm.gigi_out {
    type plug
    slave.pcm {
        type route
        slave.pcm "multi_out"
        ttable.0.0 1
        ttable.1.1 1
        ttable.0.2 1
        ttable.1.3 1
    }
}

pcm.!default {
    type plug
    slave.pcm "gigi_out"
}

ctl.!default {
    type hw
    card $DISPLAY_AUDIO_CARD
}
EOF
export AUDIODEV="gigi_out"

# Synchronize Xauthority with the active LightDM cookie and new hostname before accessing the display
XCOOKIE="$(xauth -f /var/run/lightdm/root/:0 list 2>/dev/null |
  awk '$1 ~ /(:0|\/unix:0)$/ && $2 == "MIT-MAGIC-COOKIE-1" {print $3; exit}')"
if [ -z "$XCOOKIE" ]; then
  XCOOKIE="$(xauth -f /home/orangepi/.Xauthority list 2>/dev/null |
    awk '$1 ~ /(:0|\/unix:0)$/ && $2 == "MIT-MAGIC-COOKIE-1" {print $3; exit}')"
fi
if [ -n "$XCOOKIE" ]; then
  rm -f /home/orangepi/.Xauthority || true
  xauth -f /home/orangepi/.Xauthority add "$BT_NAME/unix:0" MIT-MAGIC-COOKIE-1 "$XCOOKIE" || true
  xauth -f /home/orangepi/.Xauthority add ":0" MIT-MAGIC-COOKIE-1 "$XCOOKIE" || true
  chown orangepi:orangepi /home/orangepi/.Xauthority || true
  DISPLAY=:0 XAUTHORITY=/home/orangepi/.Xauthority xhost +local: || true
  DISPLAY=:0 XAUTHORITY=/home/orangepi/.Xauthority xrandr --auto >/dev/null 2>&1 || true
fi

# Disable display blanking
echo "[*] Disabling display blanking..."
rm -f /etc/xdg/autostart/xscreensaver.desktop || true
pkill -f '[x]screensaver' || true
xset dpms force on || true
xset -dpms || true
xset s off || true
xset s noblank || true

# Escape sed replacement
BT_NAME_SED="$(printf '%s' "$BT_NAME" | sed 's/[\\&|]/\\&/g')"
if grep -qE '^[[:space:]]*127\.0\.1\.1([[:space:]]|$)' /etc/hosts; then
  sed -i -E "s|^[[:space:]]*127\.0\.1\.1([[:space:]].*)?$|127.0.1.1 $BT_NAME_SED|" /etc/hosts || true
else
  printf '\n127.0.1.1 %s\n' "$BT_NAME" >> /etc/hosts || true
fi

mkdir -p /etc/bluetooth || true
DESIRED_MAIN_CONF="$(printf '[General]\nName = %s\nJustWorksRepairing = always\n[Policy]\nAutoEnable=true\n' "$BT_NAME")"
MAIN_CONF_CHANGED=0
if [ ! -f /etc/bluetooth/main.conf ] || [ "$(cat /etc/bluetooth/main.conf 2>/dev/null)" != "$DESIRED_MAIN_CONF" ]; then
  printf '%s\n' "$DESIRED_MAIN_CONF" > /etc/bluetooth/main.conf || true
  MAIN_CONF_CHANGED=1
fi

for BT_SETTINGS in /var/lib/bluetooth/*/settings; do
  [ -f "$BT_SETTINGS" ] || continue
  sed -i -E "s|^[[:space:]]*Alias[[:space:]]*=.*$|Alias=$BT_NAME_SED|" "$BT_SETTINGS" || true
done

# Soft-block resets erase firmware RAM
BT_WAS_SOFT_BLOCKED=0
if rfkill --noheadings --output TYPE,SOFT 2>/dev/null |
    grep -Eq '^[[:space:]]*bluetooth[[:space:]]+blocked([[:space:]]|$)'; then
  BT_WAS_SOFT_BLOCKED=1
fi

echo "[*] Disabling desktop Bluetooth management..."
rm -f /etc/xdg/autostart/blueman.desktop || true
pkill -f '[b]lueman' || true
for RFKILL_STATE in /var/lib/systemd/rfkill/*bluetooth*; do
  [ -f "$RFKILL_STATE" ] || continue
  printf '0\n' > "$RFKILL_STATE" || true
done
rfkill unblock bluetooth || true

# Restore missing/reset controller or wrong MAC
for i in {1..12}; do
  if hciconfig hci0 >/dev/null 2>&1; then
    hciconfig hci0 up >/dev/null 2>&1 || true
    break
  fi
  sleep 1
done
CURRENT_BT_MAC="$(hciconfig hci0 2>/dev/null | awk '/BD Address:/ {print toupper($3)}')"
if [ "$BT_WAS_SOFT_BLOCKED" -eq 1 ] ||
    ! bluetoothctl list 2>/dev/null | grep -qE 'Controller[[:space:]].*\[default\]' ||
    { [ -n "$BT_MAC" ] && [ "$CURRENT_BT_MAC" != "${BT_MAC^^}" ]; }; then
  echo "[*] Restoring Bluetooth..."
  killall -9 brcm_patchram_plus || true
  rfkill block bluetooth || true
  sleep 1
  rfkill unblock all || true
  sleep 1
  BT_FIRMWARE="/lib/firmware/BCM4345C5.hcd"
  if [ ! -f "$BT_FIRMWARE" ]; then
    BT_FIRMWARE="/lib/firmware/BCM4345C0.hcd"
  fi
  BT_ADDR_ARGS=()
  if [ -n "$BT_MAC" ]; then
    BT_ADDR_ARGS=(--bd_addr "$BT_MAC")
  fi
  nohup brcm_patchram_plus "${BT_ADDR_ARGS[@]}" --enable_hci --no2bytes --use_baudrate_for_download \
    --tosleep 200000 --baudrate 1500000 --patchram "$BT_FIRMWARE" /dev/ttyS9 > /dev/null 2>&1 < /dev/null &
  sleep 6
  systemctl restart bluetooth || true
  rm -f /run/gigi_bt_jw_unreloaded || true
  sleep 2
elif [ "$MAIN_CONF_CHANGED" -eq 1 ]; then
  echo "[*] Reloading bluetoothd for updated /etc/bluetooth/main.conf..."
  systemctl restart bluetooth || true
  rm -f /run/gigi_bt_jw_unreloaded || true
  sleep 2
fi

echo "[*] Waiting for Bluetooth adapter..."
for i in {1..15}; do
  if hciconfig | grep -q "hci"; then
    echo "    -> Adapter detected!"
    break
  fi
  sleep 1
done

echo "[*] Powering on Bluetooth..."
rfkill unblock bluetooth || true
hciconfig hci0 up || true
hciconfig hci0 name "$BT_NAME" || true
bluetoothctl power on || true
bluetoothctl system-alias "$BT_NAME" || true
hciconfig hci0 name "$BT_NAME" || true
hciconfig hci0 class 0x000100 || true
hciconfig hci0 piscan || true
sleep 1

# Regenerate missing SSH host keys
if [ ! -f /etc/ssh/ssh_host_rsa_key ] || [ ! -f /etc/ssh/ssh_host_ed25519_key ]; then
  echo "[*] Generating SSH host keys..."
  ssh-keygen -A || true
  systemctl restart ssh || true
fi

echo "[*] Cleaning up old processes..."
pkill -f "rfcomm watch" || true
pkill -f "Setup/bt_listener.py" || true
pkill -f "Setup/bt_agent.py" || true
pkill -f "flask_server.py" || true
sleep 1

echo "[*] Registering SPP..."
hciconfig hci0 piscan || true
[ -S /var/run/sdp ] && chmod 777 /var/run/sdp || true
for i in {1..10}; do
  if sdptool add SP > /dev/null 2>&1; then
    echo "    -> SPP registered!"
    [ -S /var/run/sdp ] && chmod 777 /var/run/sdp || true
    break
  fi
  sleep 1
done

PIN_DISPLAY="${GIGI_BT_PIN:-198420}"
echo "[*] Starting pairing agent (PIN: $PIN_DISPLAY)..."
"$PYTHON_EXEC" -u "$SCRIPT_DIR/bt_agent.py" > "$LOG_DIR/bt_agent.log" 2>&1 &
AGENT_PID=$!
echo "    -> Agent PID: $AGENT_PID. Log: $LOG_DIR/bt_agent.log"

echo "[*] Starting RFCOMM watcher (channel 1)..."
rfcomm watch 0 1 > "$LOG_DIR/rfcomm_watch.log" 2>&1 &
WATCHER_PID=$!
echo "    -> Watcher PID: $WATCHER_PID. Log: $LOG_DIR/rfcomm_watch.log"

echo "[*] Starting Bluetooth listener..."
"$PYTHON_EXEC" -u "$SCRIPT_DIR/bt_listener.py" > "$LOG_DIR/bt_listener.log" 2>&1 &
LISTENER_PID=$!
echo "    -> Listener PID: $LISTENER_PID. Log: $LOG_DIR/bt_listener.log"

# Set frequencies and start optional LLM server
FREQ_SCRIPT="$BASE_DIR/Resources/rknn-llm/examples/rkllm_server_demo/rkllm_server/fix_freq_rk3588.sh"
if [ -f "$FREQ_SCRIPT" ]; then
  echo "[*] Setting NPU/CPU frequencies..."
  bash "$FREQ_SCRIPT" || true
fi

LLM_SCRIPT="$BASE_DIR/llm_server.sh"
if [ -f "$LLM_SCRIPT" ]; then
  echo "[*] Starting NPU LLM server..."
  nohup bash "$LLM_SCRIPT" > "$LOG_DIR/llm_server.log" 2>&1 &
  echo "    -> LLM server started. Log: $LOG_DIR/llm_server.log"
fi

if hciconfig hci0 2>/dev/null | grep -q UP; then
  for LED_DIR in /sys/class/leds/*; do
    [ -d "$LED_DIR" ] || continue
    echo timer > "$LED_DIR/trigger" 2>/dev/null || true
    echo 50 > "$LED_DIR/delay_on" 2>/dev/null || true
    echo 50 > "$LED_DIR/delay_off" 2>/dev/null || true
    chmod 666 "$LED_DIR/trigger" "$LED_DIR/delay_on" "$LED_DIR/delay_off" "$LED_DIR/brightness" 2>/dev/null || true
  done
fi

echo "All services started in background!"
