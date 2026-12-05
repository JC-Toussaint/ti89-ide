"""
Envoi d'un programme vers une vraie TI-89 Titanium par le câble USB direct.

L'envoi passe par tilink.py (protocole USB de TI, DUSB, en Python avec pyusb), comme la
fenêtre de transfert (calcwin.py).

Sous WSL, la prise USB de Windows est partagée avec Linux par usbipd-win :
  - une seule fois, en PowerShell administrateur :  usbipd bind --hardware-id 0451:e004
  - une seule fois, dans WSL : la règle udev qui donne le droit d'écrire sur le
    périphérique (udev_install_command)
  - à chaque branchement, l'IDE fait :               usbipd attach --wsl --hardware-id 0451:e004
Sous Windows : le pilote WinUSB installé avec Zadig sur la calculatrice.
"""
import glob
import os
import re
import subprocess
import time

from . import tilink

USBIPD = "/mnt/c/Program Files/usbipd-win/usbipd.exe"
TI_VID, TI89T_PID = "0451", "e004"
HWID = f"{TI_VID}:{TI89T_PID}"

class SendError(Exception):
    pass


# ------------------------------------------------------------------ usbipd (Windows)
def usbipd_state():
    """Retourne (busid, état) de la TI-89 Titanium vue par Windows, ou (None, message)."""
    if not os.path.exists(USBIPD):
        return None, "usbipd-win is not installed on Windows"
    try:
        out = subprocess.run([USBIPD, "list"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"usbipd does not respond ({e})"
    for line in out.splitlines():
        m = re.match(r"^(\S+)\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s+(.*?)\s{2,}(\S.*)$", line)
        if m and m.group(2).lower() == HWID:
            return m.group(1), m.group(4).strip()
    return None, "calculator not detected by Windows (is it plugged in and turned on?)"


def usbipd_attach():
    """Rattache la calculatrice à WSL. Retourne un message d'erreur, ou None si c'est fait."""
    try:
        p = subprocess.run([USBIPD, "attach", "--wsl", "--hardware-id", HWID],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"usbipd attach failed ({e})"
    if p.returncode != 0:
        msg = (p.stderr or p.stdout).strip()
        if "not shared" in msg.lower() or "bind" in msg.lower():
            return ("the calculator is not shared with WSL yet. Once, in an "
                    f"administrator PowerShell:  usbipd bind --hardware-id {HWID}")
        return msg or f"usbipd attach failed (exit code {p.returncode})"
    return None


# ------------------------------------------------------------------ côté Linux
def wsl_device():
    """Chemin /dev/bus/usb/... de la calculatrice si elle est visible dans WSL, sinon None."""
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            with open(os.path.join(d, "idVendor")) as f:
                vid = f.read().strip()
            with open(os.path.join(d, "idProduct")) as f:
                pid = f.read().strip()
            if vid == TI_VID and pid == TI89T_PID:
                with open(os.path.join(d, "busnum")) as f:
                    bus = int(f.read())
                with open(os.path.join(d, "devnum")) as f:
                    dev = int(f.read())
                return f"/dev/bus/usb/{bus:03d}/{dev:03d}"
        except OSError:
            continue
    return None


UDEV_RULE = ('SUBSYSTEM=="usb", ATTR{idVendor}=="0451", ATTR{idProduct}=="e004", '
             'MODE="0666"')
UDEV_FILE = "/etc/udev/rules.d/70-ti89titanium.rules"


def udev_rule_installed():
    return os.path.exists(UDEV_FILE)


def udev_install_command():
    return (f"echo '{UDEV_RULE}' | sudo tee {UDEV_FILE} && "
            "sudo udevadm control --reload-rules && sudo udevadm trigger")


# ------------------------------------------------------------------ préparation
def is_wsl():
    try:
        with open("/proc/version") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def prepare_usb(progress=lambda msg: None):
    """Sous WSL : la calculatrice partagée avec Linux par usbipd, et accessible.
    Ailleurs (Windows, Linux natif) : rien à faire. Lève SendError."""
    if os.name == "nt" or not is_wsl():
        return
    dev = wsl_device()
    if dev is None:
        busid, state = usbipd_state()
        if busid is None:
            raise SendError(state)
        progress(f"Sharing USB port {busid} with WSL…")
        err = usbipd_attach()
        if err:
            raise SendError(err)
        for _ in range(50):
            dev = wsl_device()
            if dev:
                break
            time.sleep(0.1)
        if dev is None:
            raise SendError("the calculator does not show up in WSL after sharing")
    if not os.access(dev, os.R_OK | os.W_OK):
        raise SendError("no permission on the USB device. Once, in the terminal:\n  "
                        + udev_install_command() + "\nthen try again (see the README).")


# ------------------------------------------------------------------ envoi
def read_file(path):
    """Variables (.89z, .89p...) ou application Flash (.89k) d'un fichier."""
    try:
        if not tilink.is_flash_file(path):
            return tilink.parse_89_file(path)
        out = []
        for b in tilink.parse_flash_file(path):
            if b.dtype == tilink.TYPE_APPL:
                out.append(b)
            elif b.dtype == tilink.FLASH_AMS:
                raise SendError(f"{os.path.basename(path)}: an OS update, not handled here "
                                "(use TiLP or TI Connect)")
        return out
    except tilink.TiError as e:
        raise SendError(str(e))


def send_file(path, progress=lambda msg: None):
    """Envoie un fichier .89z/.89p.../.89k à la TI-89 Titanium. Lève SendError."""
    entries = read_file(path)
    try:
        link = tilink.Link(timeout=10.0)
    except tilink.TiError as e:
        raise SendError(str(e))
    try:
        for e in entries:
            name = e.fullname
            link.on_progress = (lambda done, total, name=name:
                                progress(f"Sending {name}… {100 * done // max(total, 1)} %"))
            progress(f"Sending {name} to the TI-89 Titanium…")
            if isinstance(e, tilink.FlashEntry):
                link.send_flash(e)
            else:
                link.send_var(e)
    except tilink.TiError as e:
        raise SendError(str(e))
    finally:
        link.close()


def send_to_calculator(path, progress=lambda msg: None):
    """Fait tout : sous WSL, partage la calculatrice avec Linux (usbipd) si besoin,
    vérifie le droit d'accès, puis envoie."""
    prepare_usb(progress)
    send_file(path, progress)
