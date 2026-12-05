#!/usr/bin/env python3
"""
tilink.py - Communication avec une TI-89 Titanium par câble USB direct.
(Intégré à l'IDE depuis TiLP/ti89.py.)

Protocole : DUSB (protocole USB de TI, paquets bruts + paquets virtuels),
sur les endpoints bulk USB de la calculatrice (USB ID 0451:E004).

Commandes (depuis le dossier ide89 : python -m ide.tilink ...) :
    list                    liste les périphériques USB (diagnostic)
    ping                    teste la liaison
    screenshot [ecran.png]  capture d'écran (PNG, ou PBM si le nom finit par .pbm)
    send prog.89z [...]     envoie une ou plusieurs variables
    dir                     liste les variables de la calculatrice
    infos                   OS, mémoire libre, piles, horloge
    get bounce [main\\x ...] récupère des variables (.89x)
    get --all [--apps]      sauvegarde toutes les variables
                            (et les applications avec --apps)
    get cellsheet           récupère une application (.89k)
    info prog.89z           affiche le contenu d'un fichier (hors ligne)

Dossier Transfer (à la racine du projet) : les variables reçues y sont rangées par
dossier de la calculatrice (Transfer/main/score.89y), les sauvegardes complètes dans
Transfer/sauvegarde_AAAAMMJJ_HHMMSS/, les captures d'écran dans Transfer/.

Option --debug : affiche les paquets échangés en hexadécimal.

Prérequis :
    pip install pyusb (et libusb-package sous Windows, qui fournit libusb)
    Windows : pilote USB WinUSB ou libusb-win32 installé avec Zadig sur
    "TI-89 Titanium" (il remplace le pilote de TI : TI Connect ne la voit plus).
    WSL : la calculatrice partagée avec usbipd-win, et le droit d'accès au
    périphérique USB (règle udev).

Fichiers gérés : variables TI-89 (.89z .89p .89s .89e .89f .89t .89l .89m
.89c .89x .89y .89a .89i .89g groupe) et applications Flash (.89k). Les mises à jour de l'OS (.89u) ne sont pas gérées.
"""

import argparse
import os
import struct
import sys
import time

TI_VID = 0x0451
TI89T_PID = 0xE004

# Protocole DUSB (USB direct TI-84+ / TI-89 Titanium)
DFL_BUF_SIZE = 1024

RPKT_BUF_SIZE_REQ = 1
RPKT_BUF_SIZE_ALLOC = 2
RPKT_VIRT_DATA = 3
RPKT_VIRT_DATA_LAST = 4
RPKT_VIRT_DATA_ACK = 5
RPKT_NAMES = {1: "BUF_REQ", 2: "BUF_ALLOC", 3: "DATA", 4: "DATA_LAST",
              5: "DATA_ACK"}

VPKT_PING = 0x0001          # réglage du mode
VPKT_PARM_REQ = 0x0007
VPKT_PARM_DATA = 0x0008
VPKT_DIR_REQ = 0x0009
VPKT_VAR_HDR = 0x000A
VPKT_RTS = 0x000B
VPKT_VAR_REQ = 0x000C
VPKT_VAR_CNTS = 0x000D
VPKT_MODE_ACK = 0x0012
VPKT_DATA_ACK = 0xAA00
VPKT_DELAY_ACK = 0xBB00
VPKT_EOT = 0xDD00
VPKT_ERROR = 0xEE00
VPKT_NAMES = {
    VPKT_PING: "MODE_SET", VPKT_PARM_REQ: "PARAM_REQ",
    VPKT_PARM_DATA: "PARAM_DATA", VPKT_DIR_REQ: "DIR_REQ",
    VPKT_VAR_HDR: "VAR_HDR", VPKT_RTS: "RTS", VPKT_VAR_REQ: "VAR_REQ",
    VPKT_VAR_CNTS: "VAR_CONTENT", VPKT_MODE_ACK: "MODE_ACK",
    VPKT_DATA_ACK: "DATA_ACK", VPKT_DELAY_ACK: "DELAY_ACK",
    VPKT_EOT: "EOT", VPKT_ERROR: "ERROR",
}

MODE_NORMAL = struct.pack(">HHHHH", 3, 1, 0, 0, 0x07D0)
RTS_MODE = 0x01

PID_SCREENSHOT = 0x0022
# Paramètres demandés par get_version() de libticalcs (calc_89t.cc).
# La Titanium n'accepte pas plus de 16 paramètres par requête.
PIDS_VERSION_1 = [0x0002, 0x0003, 0x0004, 0x0006, 0x0007, 0x0008, 0x0009,
                  0x000B, 0x000C, 0x000D, 0x000E, 0x000F, 0x0010, 0x0011,
                  0x001E, 0x001F]
PIDS_VERSION_2 = [0x001D, 0x002D, 0x000A, 0x0023]
# get_clock() : support horloge, horloge active, secondes depuis 1997,
# format de date, format d'heure
PIDS_CLOCK = [0x0023, 0x0024, 0x0025, 0x0027, 0x0028]

AID_VAR_TYPE = 0x0002
AID_ARCHIVED = 0x0003
AID_VAR_VERSION = 0x0008
AID_LOCKED = 0x0041
AID_VAR_SIZE = 0x0001
AID_APPVAR = 0x0005
AID_DATATYPE = 0x0011
AID_ACCESS = 0x0042

# Extension de fichier selon le type de variable (table TI68k de libtifiles)
TYPE_EXT = {
    0x00: "89e", 0x04: "89l", 0x06: "89m", 0x0A: "89c", 0x0B: "89t",
    0x0C: "89s", 0x0D: "89d", 0x0E: "89a", 0x10: "89i", 0x12: "89p",
    0x13: "89f", 0x14: "89x", 0x1C: "89y", 0x1D: "89g", 0x21: "89z",
}
TYPE_APPL = 0x24
FLASH_AMS = 0x23
FLASH_LICENSE = 0x3E
DEVICE_TYPE_89 = 0x98
PRODUCT_ID_TI89T = 0x09
FLASH_TYPES = {0x23: "OS (AMS)", 0x24: "application", 0x25: "certificat",
               0x3E: "licence"}

TYPE_FOLDER = 0x1F

VAR_TYPES = {
    0x24: "APPL",
    0x00: "EXPR", 0x04: "LIST", 0x06: "MAT", 0x0A: "DATA", 0x0B: "TEXT",
    0x0C: "STR", 0x0D: "GDB", 0x0E: "FIG", 0x10: "PIC", 0x12: "PRGM",
    0x13: "FUNC", 0x14: "MAC", 0x1C: "OTH", 0x1D: "BKUP", 0x1F: "DIR",
    0x21: "ASM",
}

DEBUG = False


class TiError(Exception):
    pass


def hexdump(data, limit=48):
    s = " ".join(f"{b:02X}" for b in data[:limit])
    if len(data) > limit:
        s += f" ... ({len(data)} octets)"
    return s


# --------------------------------------------------------------------------
# Lecture des fichiers .89x
# --------------------------------------------------------------------------

class VarEntry:
    def __init__(self, folder, name, vtype, attr, data):
        self.folder = folder
        self.name = name
        self.vtype = vtype
        self.attr = attr
        self.data = data            # 2 octets de taille (big-endian) + contenu

    @property
    def fullname(self):
        return f"{self.folder}\\{self.name}" if self.folder else self.name

    def __repr__(self):
        t = VAR_TYPES.get(self.vtype, "?")
        return (f"{self.fullname:<20} type=0x{self.vtype:02X} ({t}) "
                f"taille={len(self.data)} octets")


def _cstr(b):
    return b.split(b"\x00", 1)[0].decode("latin-1")


def parse_89_file(path):
    """Renvoie la liste des VarEntry contenues dans un fichier .89x."""
    with open(path, "rb") as f:
        raw = f.read()

    if len(raw) < 0x52:
        raise TiError(f"{path}: fichier trop court")
    sig = raw[0:8]
    if sig != b"**TI89**":
        if sig in (b"**TI92P*", b"**V200**"):
            print(f"Attention : {path} est un fichier {sig.decode()}, "
                  "pas TI-89 ; envoi tenté quand même.", file=sys.stderr)
        else:
            raise TiError(f"{path}: signature inconnue {sig!r}")

    default_folder = _cstr(raw[0x0A:0x12])
    count = struct.unpack_from("<H", raw, 0x3A)[0]
    entries = []
    folder = default_folder
    pos = 0x3C
    for _ in range(count):
        offset, = struct.unpack_from("<I", raw, pos)
        name = _cstr(raw[pos + 4:pos + 12])
        vtype = raw[pos + 12]
        attr = raw[pos + 13]
        pos += 16

        if vtype == TYPE_FOLDER:            # entrée de dossier (fichiers groupe)
            folder = name
            continue

        if offset + 6 > len(raw):
            raise TiError(f"{path}: offset invalide pour {name}")
        # 4 octets nuls, puis taille sur 2 octets big-endian, puis contenu
        size_be, = struct.unpack_from(">H", raw, offset + 4)
        start = offset + 4
        end = start + 2 + size_be
        if end + 2 > len(raw):
            raise TiError(f"{path}: données tronquées pour {name}")
        data = raw[start:end]
        chk_file, = struct.unpack_from("<H", raw, end)
        chk_calc = sum(data) & 0xFFFF
        if chk_file != chk_calc:
            print(f"Attention : somme de contrôle incorrecte pour {name} "
                  f"(fichier {chk_file:04X}, calculée {chk_calc:04X})",
                  file=sys.stderr)
        entries.append(VarEntry(folder, name, vtype, attr, data))
    return entries


class FlashEntry:
    """Un bloc d'un fichier Flash (.89k) : application, licence, OS..."""
    def __init__(self, name, dtype, data):
        self.name = name
        self.dtype = dtype
        self.data = data

    @property
    def fullname(self):
        return self.name

    def __repr__(self):
        t = FLASH_TYPES.get(self.dtype, f"0x{self.dtype:02X}")
        return f"{self.name:<20} {t:<11} taille={len(self.data)} octets"


def parse_flash_file(path):
    """Lit un fichier Flash, comme ti9x_file_read_flash() de libtifiles :
    une suite de blocs "**TIFL**" (en-tête de 0x4E octets + données)."""
    with open(path, "rb") as f:
        raw = f.read()
    blocks = []
    pos = 0
    while pos + 0x4E <= len(raw) and raw[pos:pos + 8] == b"**TIFL**":
        name = _cstr(raw[pos + 0x11:pos + 0x19])
        dtype = raw[pos + 0x31]
        length, = struct.unpack_from("<I", raw, pos + 0x4A)
        start = pos + 0x4E
        if start + length > len(raw):
            raise TiError(f"{path}: bloc {name} tronqué")
        blocks.append(FlashEntry(name, dtype, raw[start:start + length]))
        pos = start + length
    if not blocks:
        raise TiError(f"{path}: pas un fichier Flash (**TIFL**)")
    return blocks


def is_flash_file(path):
    with open(path, "rb") as f:
        return f.read(8) == b"**TIFL**"


def write_flash_file(path, entry):
    """Écrit une application dans un fichier .89k, comme
    ti9x_file_write_flash() de libtifiles (avec les champs que remplit
    recv_flash() de libticalcs ; révision et date restent à zéro)."""
    bname = entry.name.encode("latin-1")[:8]
    out = bytearray()
    out += b"**TIFL**"
    out += bytes(6)                         # révision, flags, type, jour, mois
    out += struct.pack("<H", 0)             # année
    out += bytes([len(bname)]) + bname.ljust(8, b"\x00")
    out += bytes(23)
    out += bytes([DEVICE_TYPE_89, entry.dtype])
    out += bytes(23)
    out += bytes([PRODUCT_ID_TI89T])
    out += struct.pack("<I", len(entry.data))
    out += entry.data
    with open(path, "wb") as f:
        f.write(out)


def write_89_file(path, entry):
    """Écrit une variable dans un fichier .89x simple, comme
    ti9x_file_write_regular() de libtifiles."""
    def pad8(txt):
        return txt.encode("latin-1")[:8].ljust(8, b"\x00")
    comment = time.strftime("Recu le %d/%m/%Y %H:%M").encode("latin-1")
    attr = 3 if entry.attr == 3 else (1 if entry.attr == 1 else 0)
    size = len(entry.data)
    out = bytearray()
    out += b"**TI89**" + b"\x01\x00" + pad8(entry.folder)
    out += comment[:40].ljust(40, b"\x00")
    out += struct.pack("<H", 1)
    out += struct.pack("<I", 0x52) + pad8(entry.name)
    out += bytes([entry.vtype, attr]) + b"\x00\x00"
    out += struct.pack("<I", 0x52 + size + 6) + struct.pack("<H", 0x5AA5)
    out += b"\x00\x00\x00\x00" + entry.data
    out += struct.pack("<H", sum(entry.data) & 0xFFFF)
    with open(path, "wb") as f:
        f.write(out)


# --------------------------------------------------------------------------
# Liaison USB
# --------------------------------------------------------------------------

def _backends():
    try:
        import usb.core
        import usb.util
    except ImportError:
        raise TiError("pyusb manquant : pip install pyusb libusb-package")

    backends = []
    try:
        import libusb_package
        backends.append(("libusb-1.0 (libusb-package)",
                         libusb_package.get_libusb1_backend()))
    except Exception:
        pass
    try:
        import usb.backend.libusb1 as b1
        backends.append(("libusb-1.0", b1.get_backend()))
    except Exception:
        pass
    try:
        import usb.backend.libusb0 as b0
        backends.append(("libusb0 (libusb-win32)", b0.get_backend()))
    except Exception:
        pass
    return [(n, b) for n, b in backends if b is not None]


def list_devices():
    """Affiche tous les périphériques USB vus par chaque backend libusb."""
    backends = _backends()             # vérifie aussi que pyusb est là
    import usb.core
    import usb.util
    if not backends:
        raise TiError("Aucune bibliothèque libusb trouvée. "
                      "Installez : pip install libusb-package")
    for name, be in backends:
        print(f"== Backend {name}")
        devs = list(usb.core.find(find_all=True, backend=be))
        if not devs:
            print("   (aucun périphérique)")
        for d in devs:
            mark = ""
            if d.idVendor == TI_VID:
                mark = "  <== Texas Instruments"
            prod = ""
            if d.idVendor == TI_VID:
                try:
                    prod = " " + (usb.util.get_string(d, d.iProduct) or "")
                except Exception as ex:
                    prod = f" (ouverture impossible : {ex})"
            print(f"   {d.idVendor:04X}:{d.idProduct:04X}{prod}{mark}")


def _find_device():
    backends = _backends()
    import usb.core
    tried = []
    for name, be in backends:
        tried.append(name)
        dev = usb.core.find(idVendor=TI_VID, idProduct=TI89T_PID, backend=be)
        if dev is not None:
            if DEBUG:
                print(f"[usb] calculatrice trouvée via {name}")
            return dev
    if not tried:
        raise TiError("Aucune bibliothèque libusb trouvée. "
                      "Installez : pip install libusb-package")
    if os.name == "nt":
        hint = "et le pilote (Zadig : WinUSB ou libusb-win32)"
    else:
        hint = ("et, sous WSL, qu'elle est partagée avec Linux (usbipd attach --wsl "
                "--hardware-id 0451:e004)")
    raise TiError("TI-89 Titanium introuvable (USB 0451:E004). Vérifiez le "
                  f"câble, que la calculatrice est allumée, {hint}. Lancez "
                  "« python -m ide.tilink list » pour voir les périphériques "
                  "détectés. Backends essayés : " + ", ".join(tried))


class Link:
    def __init__(self, timeout=10.0, zlp=True):
        dev = _find_device()               # vérifie aussi que pyusb est là
        import usb.core
        import usb.util
        self.usb = usb
        self.timeout_ms = int(timeout * 1000)
        self.zlp = zlp
        self.buf = bytearray()
        # Avancement des gros transferts (pour l'IDE) : fonction (fait, total) en octets
        self.on_progress = None

        try:
            dev.set_configuration()
        except usb.core.USBError:
            pass                            # déjà configurée
        cfg = dev.get_active_configuration()
        intf = cfg[(0, 0)]
        try:
            usb.util.claim_interface(dev, intf.bInterfaceNumber)
        except usb.core.USBError:
            pass

        def is_bulk(ep, direction):
            return (usb.util.endpoint_type(ep.bmAttributes) ==
                    usb.util.ENDPOINT_TYPE_BULK and
                    usb.util.endpoint_direction(ep.bEndpointAddress) ==
                    direction)

        self.ep_out = usb.util.find_descriptor(
            intf, custom_match=lambda e: is_bulk(e, usb.util.ENDPOINT_OUT))
        self.ep_in = usb.util.find_descriptor(
            intf, custom_match=lambda e: is_bulk(e, usb.util.ENDPOINT_IN))
        if self.ep_out is None or self.ep_in is None:
            raise TiError("Endpoints bulk introuvables sur la calculatrice")
        self.dev = dev
        self.intf = intf
        self.maxpkt = self.ep_in.wMaxPacketSize or 64
        if DEBUG:
            print(f"[usb] OUT=0x{self.ep_out.bEndpointAddress:02X} "
                  f"IN=0x{self.ep_in.bEndpointAddress:02X} "
                  f"maxpkt={self.maxpkt}")
        # Réinitialise les canaux bulk (comme libticables)
        for ep in (self.ep_out, self.ep_in):
            try:
                ep.clear_halt()
            except usb.core.USBError as ex:
                if DEBUG:
                    print(f"[usb] clear_halt 0x{ep.bEndpointAddress:02X}: {ex}")
        # Vide d'éventuelles données en attente
        try:
            while True:
                junk = self.dev.read(self.ep_in, self.maxpkt, 100)
                if DEBUG:
                    print(f"[usb] données en attente ignorées : "
                          f"{hexdump(bytes(junk))}")
        except usb.core.USBError:
            pass

    def close(self):
        try:
            self.usb.util.release_interface(self.dev, self.intf.bInterfaceNumber)
            self.usb.util.dispose_resources(self.dev)
        except Exception:
            pass

    # --- octets bruts ---

    def write(self, data):
        n = self.ep_out.write(bytes(data), self.timeout_ms)
        if n != len(data):
            raise TiError(f"écriture USB incomplète ({n}/{len(data)})")
        if self.zlp and len(data) % self.ep_out.wMaxPacketSize == 0:
            self.ep_out.write(b"", self.timeout_ms)

    def read_exact(self, n, timeout_ms=None):
        timeout_ms = timeout_ms or self.timeout_ms
        deadline = time.monotonic() + timeout_ms / 1000
        while len(self.buf) < n:
            left = int((deadline - time.monotonic()) * 1000)
            if left <= 0:
                raise TiError("délai dépassé en attendant la calculatrice")
            try:
                chunk = self.dev.read(self.ep_in, self.maxpkt, left)
            except self.usb.core.USBTimeoutError:
                raise TiError("délai dépassé en attendant la calculatrice")
            self.buf += bytes(chunk)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    # --- paquets DUSB bruts ---
    # Paquet brut : taille des données (4 octets BE), type (1 octet), données

    def send_raw(self, rtype, data=b""):
        pkt = struct.pack(">IB", len(data), rtype) + bytes(data)
        if DEBUG:
            print(f"PC -> TI  {RPKT_NAMES.get(rtype, rtype):<10} {hexdump(pkt)}")
        self.write(pkt)

    def recv_raw(self, timeout_ms=None):
        size, rtype = struct.unpack(">IB", self.read_exact(5, timeout_ms))
        if size > 0x10000:
            raise TiError(f"paquet brut incohérent (taille {size})")
        data = self.read_exact(size, timeout_ms) if size else b""
        if DEBUG:
            print(f"TI -> PC  {RPKT_NAMES.get(rtype, rtype):<10} "
                  f"{hexdump(struct.pack('>IB', size, rtype) + data)}")
        return rtype, data

    def negotiate(self):
        """Négociation de la taille des paquets bruts."""
        self.send_raw(RPKT_BUF_SIZE_REQ, struct.pack(">I", DFL_BUF_SIZE))
        rtype, data = self.recv_raw(3000)
        if rtype != RPKT_BUF_SIZE_ALLOC or len(data) < 4:
            raise TiError(f"réponse inattendue à la négociation "
                          f"(type {rtype})")
        self.maxlen = struct.unpack(">I", data[:4])[0]
        if DEBUG:
            print(f"[dusb] taille max des paquets bruts : {self.maxlen}")

    # --- paquets DUSB virtuels ---
    # Paquet virtuel : taille (4 octets BE), type (2 octets BE), données,
    # découpé en paquets bruts VIRT_DATA (dernier : VIRT_DATA_LAST), chacun
    # acquitté par un VIRT_DATA_ACK.

    def send_vpkt(self, vtype, data=b""):
        if DEBUG:
            print(f"[dusb] envoi {VPKT_NAMES.get(vtype, hex(vtype))} "
                  f"({len(data)} octets)")
        payload = struct.pack(">IH", len(data), vtype) + bytes(data)
        pos = 0
        while True:
            chunk = payload[pos:pos + self.maxlen]
            pos += len(chunk)
            last = pos >= len(payload)
            self.send_raw(RPKT_VIRT_DATA_LAST if last else RPKT_VIRT_DATA,
                          chunk)
            if self.on_progress and len(payload) > self.maxlen:
                self.on_progress(pos, len(payload))
            rtype, _ = self.recv_raw()
            if rtype == RPKT_BUF_SIZE_REQ:   # rare, on répond et on réessaie
                self.send_raw(RPKT_BUF_SIZE_ALLOC,
                              struct.pack(">I", DFL_BUF_SIZE))
                rtype, _ = self.recv_raw()
            if rtype != RPKT_VIRT_DATA_ACK:
                raise TiError(f"acquittement attendu, reçu type {rtype}")
            if last:
                break

    def recv_vpkt(self, timeout_ms=None):
        while True:
            vtype = None
            size = 0
            data = bytearray()
            while True:
                rtype, raw = self.recv_raw(timeout_ms)
                if rtype == RPKT_BUF_SIZE_REQ:
                    req = struct.unpack(">I", raw[:4])[0] if len(raw) >= 4 \
                        else DFL_BUF_SIZE
                    self.send_raw(RPKT_BUF_SIZE_ALLOC,
                                  struct.pack(">I", min(req, DFL_BUF_SIZE)))
                    continue
                if rtype not in (RPKT_VIRT_DATA, RPKT_VIRT_DATA_LAST):
                    raise TiError(f"paquet brut inattendu (type {rtype})")
                if vtype is None:
                    size, vtype = struct.unpack(">IH", raw[:6])
                    data += raw[6:]
                else:
                    data += raw
                self.send_raw(RPKT_VIRT_DATA_ACK, b"\xE0\x00")
                if self.on_progress and size > 1000:
                    self.on_progress(min(len(data), size), size)
                if rtype == RPKT_VIRT_DATA_LAST:
                    break
            if DEBUG:
                print(f"[dusb] reçu {VPKT_NAMES.get(vtype, hex(vtype))} "
                      f"({len(data)} octets)")
            if vtype == VPKT_DELAY_ACK:
                delay = struct.unpack(">I", data[:4])[0] if len(data) >= 4 \
                    else 100000
                time.sleep(min(delay, 400000) / 1e6)
                continue
            if vtype == VPKT_ERROR:
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 \
                    else -1
                raise TiError(f"la calculatrice a renvoyé l'erreur "
                              f"0x{code:04X}")
            return vtype, bytes(data[:size])

    def expect(self, wanted, timeout_ms=None):
        vtype, data = self.recv_vpkt(timeout_ms)
        if vtype != wanted:
            raise TiError(f"attendu {VPKT_NAMES.get(wanted, hex(wanted))}, "
                          f"reçu {VPKT_NAMES.get(vtype, hex(vtype))}")
        return data

    # --- opérations ---

    def ping(self):
        """Négocie puis passe la calculatrice en mode normal."""
        self.negotiate()
        self.send_vpkt(VPKT_PING, MODE_NORMAL)
        self.expect(VPKT_MODE_ACK, 5000)
        self.ready = True

    def ensure_ready(self):
        if not getattr(self, "ready", False):
            self.ping()

    def get_params(self, pids):
        self.ensure_ready()
        req = struct.pack(">H", len(pids)) + b"".join(
            struct.pack(">H", p) for p in pids)
        self.send_vpkt(VPKT_PARM_REQ, req)
        data = self.expect(VPKT_PARM_DATA)
        count, = struct.unpack_from(">H", data, 0)
        pos = 2
        out = {}
        for _ in range(count):
            pid, flag = struct.unpack_from(">HB", data, pos)
            pos += 3
            if flag == 0:
                size, = struct.unpack_from(">H", data, pos)
                pos += 2
                out[pid] = data[pos:pos + size]
                pos += size
            else:
                out[pid] = None
        return out

    def get_infos(self):
        """Informations sur la calculatrice, décodées comme get_version()
        et get_clock() de libticalcs."""
        p = self.get_params(PIDS_VERSION_1)
        p.update(self.get_params(PIDS_VERSION_2))

        def ok(pid, size=None):
            v = p.get(pid)
            return v if v is not None and (size is None or len(v) == size) \
                else None

        def u(pid, size):
            v = ok(pid, size)
            return int.from_bytes(v, "big") if v is not None else None

        inf = {}
        v = ok(0x0002)
        if v is not None:
            inf["produit"] = v.split(b"\x00")[0].decode("latin-1")
        v = p.get(0x0003)
        if v is not None and len(v) >= 18:
            inf["id"] = (v[1:6] + v[7:12] + v[13:17]).decode("latin-1")
        hw = u(0x0004, 2)
        if hw is not None:
            inf["hw"] = hw + 1
        v = ok(0x0009, 4)
        if v is not None:
            inf["boot"] = f"{v[1]}.{v[2]:02d}b{v[3]}"
        v = ok(0x000B, 4)
        if v is not None:
            inf["os"] = f"{v[1]}.{v[2]:02d}"
        for key, pid in (("ram_phys", 0x000C), ("ram_user", 0x000D),
                         ("ram_free", 0x000E), ("flash_phys", 0x000F),
                         ("flash_user", 0x0010), ("flash_free", 0x0011)):
            inf[key] = u(pid, 8)
        inf["lcd"] = (u(0x001E, 2), u(0x001F, 2))
        inf["langue"] = u(0x0006, 1)
        inf["piles_ok"] = u(0x002D, 1)

        # Horloge
        try:
            c = self.get_params(PIDS_CLOCK)
            if c.get(0x0023) and c[0x0023][0] and c.get(0x0025) \
                    and len(c[0x0025]) == 4:
                import datetime
                secs = int.from_bytes(c[0x0025], "big")
                inf["horloge"] = (datetime.datetime(1997, 1, 1)
                                  + datetime.timedelta(seconds=secs))
                inf["horloge_on"] = bool(c.get(0x0024) and c[0x0024][0])
        except TiError:
            pass
        return inf

    def screenshot(self):
        params = self.get_params([PID_SCREENSHOT])
        data = params.get(PID_SCREENSHOT)
        if data is None:
            raise TiError("la calculatrice a refusé la capture d'écran")
        return data

    @staticmethod
    def _parse_var_header(data):
        """Paquet VAR_HDR : dossier, nom, attributs {id: données}."""
        j = 0
        folder = name = ""
        flen = data[j]; j += 1
        if flen:
            folder = data[j:j + flen].decode("latin-1"); j += flen + 1
        nlen = data[j]; j += 1
        if nlen:
            name = data[j:j + nlen].decode("latin-1"); j += nlen + 1
        nattr, = struct.unpack_from(">H", data, j); j += 2
        attrs = {}
        for _ in range(nattr):
            aid, flag = struct.unpack_from(">HB", data, j); j += 3
            if flag == 0:
                size, = struct.unpack_from(">H", data, j); j += 2
                attrs[aid] = data[j:j + size]; j += size
            else:
                attrs[aid] = None
        return folder, name, attrs

    def dirlist(self):
        """Liste des variables, comme get_dirlist() de libticalcs.
        Renvoie des tuples (dossier, nom, type, taille, attr)."""
        self.ensure_ready()
        aids = [AID_VAR_TYPE, AID_ARCHIVED, AID_APPVAR, AID_VAR_SIZE,
                AID_LOCKED, AID_ACCESS]
        req = (struct.pack(">I", len(aids))
               + b"".join(struct.pack(">H", a) for a in aids)
               + b"\x00\x01\x00\x01\x00\x01\x01")
        self.send_vpkt(VPKT_DIR_REQ, req)
        out = []
        while True:
            vtype, data = self.recv_vpkt(30000)
            if vtype == VPKT_EOT:
                break
            if vtype != VPKT_VAR_HDR:
                raise TiError(f"paquet inattendu dans la liste : "
                              f"{VPKT_NAMES.get(vtype, hex(vtype))}")
            folder, name, at = self._parse_var_header(data)
            t = at.get(AID_VAR_TYPE)
            vt = t[3] if t and len(t) >= 4 else None
            sz = at.get(AID_VAR_SIZE)
            size = struct.unpack(">I", sz[:4])[0] if sz and len(sz) >= 4 \
                else 0
            arch = at.get(AID_ARCHIVED)
            lock = at.get(AID_LOCKED)
            attr = 3 if arch and arch[0] else (1 if lock and lock[0] else 0)
            if vt == TYPE_FOLDER:           # pour un dossier, le nom est
                name, folder = folder, ""   # dans le champ "dossier"
            out.append((folder, name, vt, size, attr))
        return out

    def recv_var(self, folder, name, vtype, attr=0):
        """Récupère une variable, comme recv_var() de libticalcs."""
        self.ensure_ready()
        bfold = folder.encode("latin-1")
        bname = name.encode("latin-1")
        aids = [AID_ARCHIVED, AID_VAR_VERSION, AID_LOCKED]
        attrs = [(AID_DATATYPE, bytes([0xF0, 0x0C, 0x00, vtype]))]
        req = (bytes([len(bfold)]) + bfold + b"\x00") if bfold else b"\x00"
        req += (bytes([len(bname)]) + bname + b"\x00"
                + b"\x01\xFF\xFF\xFF\xFF"
                + struct.pack(">H", len(aids))
                + b"".join(struct.pack(">H", a) for a in aids)
                + struct.pack(">H", len(attrs))
                + b"".join(struct.pack(">HH", aid, len(v)) + v
                           for aid, v in attrs)
                + b"\x00\x00")
        self.send_vpkt(VPKT_VAR_REQ, req)
        self.expect(VPKT_VAR_HDR, 30000)
        data = self.expect(VPKT_VAR_CNTS, 30000)
        # libticalcs n'attend rien après le contenu ; on avale un éventuel
        # paquet de fin pour ne pas gêner la commande suivante.
        try:
            vt, _ = self.recv_vpkt(300)
            if DEBUG:
                print(f"[dusb] paquet de fin ignoré : "
                      f"{VPKT_NAMES.get(vt, hex(vt))}")
        except TiError:
            self.buf.clear()
        return VarEntry(folder, name, vtype, attr, data)

    def recv_flash(self, name, dtype=TYPE_APPL):
        """Récupère une application, comme recv_flash() de libticalcs :
        même requête qu'une variable, sans dossier."""
        e = self.recv_var("", name, dtype)
        return FlashEntry(name, dtype, e.data)

    def send_flash(self, entry):
        """Envoi d'une application, calqué sur send_flash() de libticalcs
        (calc_89t.cc). Pas de dossier, pas de renégociation."""
        self.ensure_ready()
        bname = entry.name.encode("latin-1")
        size = len(entry.data)
        attrs = [
            (AID_VAR_TYPE, bytes([0xF0, 0x0C, 0x00, entry.dtype])),
            (AID_ARCHIVED, b"\x00"),
            (AID_VAR_VERSION, bytes([0, 0, 0, 1])),
            (AID_LOCKED, b"\x00"),
        ]
        rts = (b"\x00" + bytes([len(bname)]) + bname + b"\x00"
               + struct.pack(">I", size) + bytes([RTS_MODE])
               + struct.pack(">H", len(attrs))
               + b"".join(struct.pack(">HH", aid, len(v)) + v
                          for aid, v in attrs))
        self.send_vpkt(VPKT_RTS, rts)
        self.expect(VPKT_DATA_ACK, 60000)
        self.send_vpkt(VPKT_VAR_CNTS, entry.data)
        # l'écriture en Flash peut être longue
        self.expect(VPKT_DATA_ACK, 120000)
        self.send_vpkt(VPKT_EOT)
        return entry.name

    def send_var(self, entry, folder=None):
        """Envoi d'une variable, calqué sur send_var() de libticalcs
        (calc_89t.cc, TI-89 Titanium USB)."""
        size = len(entry.data)
        # libticalcs : is_ready() avant l'envoi si la taille est paire ;
        # ici on le fait aussi au premier envoi pour négocier la liaison.
        if not (size & 1) or not getattr(self, "ready", False):
            self.ping()
        fold = entry.folder if folder is None else folder
        bfold = fold.encode("latin-1")
        bname = entry.name.encode("latin-1")
        attrs = [
            (AID_VAR_TYPE, bytes([0xF0, 0x0C, 0x00, entry.vtype])),
            (AID_ARCHIVED, bytes([1 if entry.attr == 3 else 0])),
            (AID_VAR_VERSION, bytes([0, 0, 0, 0])),
            (AID_LOCKED, bytes([1 if entry.attr == 1 else 0])),
        ]
        # Dossier : longueur + nom + 0, ou un seul 0 si pas de dossier
        rts = (bytes([len(bfold)]) + bfold + b"\x00") if bfold else b"\x00"
        rts += (bytes([len(bname)]) + bname + b"\x00"
                + struct.pack(">I", size)
                + bytes([RTS_MODE])
                + struct.pack(">H", len(attrs))
                + b"".join(struct.pack(">HH", aid, len(v)) + v
                           for aid, v in attrs))
        self.send_vpkt(VPKT_RTS, rts)
        self.expect(VPKT_DATA_ACK, 30000)
        if size & 1:
            # Taille impaire : renégocier avec une taille de paquet paire
            pkt_size = max(((size // 10) >> 1) << 1, 0x3A)
            self.send_raw(RPKT_BUF_SIZE_REQ, struct.pack(">I", pkt_size))
            rtype, data = self.recv_raw()
            if rtype != RPKT_BUF_SIZE_ALLOC or len(data) < 4:
                raise TiError(f"renégociation refusée (type {rtype})")
            self.maxlen = struct.unpack(">I", data[:4])[0]
            if DEBUG:
                print(f"[dusb] taille max des paquets bruts : {self.maxlen}")
        self.send_vpkt(VPKT_VAR_CNTS, entry.data)
        self.expect(VPKT_DATA_ACK, 30000)
        self.send_vpkt(VPKT_EOT)
        time.sleep(0.05)                    # pause présente dans libticalcs
        return f"{fold}\\{entry.name}" if fold else entry.name

# --------------------------------------------------------------------------
# Image écran
# --------------------------------------------------------------------------

def save_screen(data, path, crop=(160, 100)):
    """Capture d'écran : PNG (Pillow), ou PBM si le nom finit par .pbm ou sans Pillow.
    Renvoie le chemin écrit."""
    if not path.lower().endswith(".pbm"):
        try:
            from PIL import Image
        except ImportError:
            path = os.path.splitext(path)[0] + ".pbm"
        else:
            w, h = crop
            img = Image.new("1", (w, h), 1)
            px = img.load()
            for y in range(h):
                for x in range(w):
                    if data[y * 30 + x // 8] & (0x80 >> (x & 7)):
                        px[x, y] = 0
            img.save(path)
            return path
    save_pbm(data, path, crop=crop)
    return path


def save_pbm(data, path, width=240, height=128, crop=(160, 100)):
    """Le tampon LCD fait 240x128, la zone visible de la TI-89 160x100."""
    row_bytes = width // 8
    w, h = crop
    rows = []
    for y in range(h):
        line = data[y * row_bytes:y * row_bytes + (w + 7) // 8]
        rows.append(line)
    with open(path, "wb") as f:
        f.write(f"P4\n{w} {h}\n".encode())
        for r in rows:
            f.write(r)


# --------------------------------------------------------------------------
# Programme principal
# --------------------------------------------------------------------------

def script_dir():
    return os.path.dirname(os.path.abspath(__file__))


def transfer_dir():
    """Dossier Transfer du projet (racine du dépôt, à côté de projets/), créé au
    besoin. Variable d'environnement TI89_TRANSFER pour en choisir un autre."""
    d = os.environ.get("TI89_TRANSFER") or os.path.join(
        os.path.dirname(os.path.dirname(script_dir())), "Transfer")
    os.makedirs(d, exist_ok=True)
    return d


def var_path(outdir, folder, name, ext):
    """Chemin d'une variable reçue : rangée dans le sous-dossier de son dossier de
    la calculatrice (Transfer/main/score.89y)."""
    sub = os.path.join(outdir, folder or "main")
    os.makedirs(sub, exist_ok=True)
    return os.path.join(sub, f"{name}.{ext}")


def do_dir(link):
    entries = link.dirlist()
    count = 0
    for folder, name, vt, size, attr in entries:
        if vt == TYPE_FOLDER:
            print(f"{name}\\")
            continue
        if vt == TYPE_APPL:
            continue
        flag = {3: "archivée", 1: "verrouillée"}.get(attr, "")
        tname = VAR_TYPES.get(vt, f"0x{vt:02X}" if vt is not None else "?")
        print(f"   {name:<9} {tname:<5} {size:>7} octets  {flag}")
        count += 1
    apps = [(n, sz) for f, n, vt, sz, a in entries if vt == TYPE_APPL]
    if apps:
        print("Applications Flash :")
        for n, sz in apps:
            print(f"   {n:<9} APPL  {sz:>7} octets")
    print(f"{count} variable(s), {len(apps)} application(s)")


def _ko(n):
    return "?" if n is None else f"{n / 1024:,.0f} Ko".replace(",", " ")


def do_infos(link):
    i = link.get_infos()
    print(f"Modèle          : {i.get('produit', 'TI-89 Titanium')}")
    print(f"Version de l'OS : {i.get('os', '?')}")
    print(f"Version boot    : {i.get('boot', '?')}")
    if "hw" in i:
        print(f"Matériel        : HW{i['hw']}")
    if "id" in i:
        print(f"Identifiant     : {i['id']}")
    print(f"RAM libre       : {_ko(i['ram_free'])} sur {_ko(i['ram_user'])}"
          f" (physique {_ko(i['ram_phys'])})")
    print(f"Archive libre   : {_ko(i['flash_free'])} sur "
          f"{_ko(i['flash_user'])} (Flash {_ko(i['flash_phys'])})")
    if i["piles_ok"] is not None:
        etat = "OK" if i["piles_ok"] else "FAIBLES (évitez les envois " \
            "d'applications)"
        print(f"Piles           : {etat}")
    w, h = i["lcd"]
    if w and h:
        print(f"Écran           : {w} x {h}")
    if "horloge" in i:
        etat = "" if i["horloge_on"] else " (horloge arrêtée)"
        print(f"Horloge         : {i['horloge']:%d/%m/%Y %H:%M:%S}{etat}")


def do_get(link, args):
    listing = link.dirlist()
    entries = [e for e in listing if e[2] not in (TYPE_FOLDER, TYPE_APPL)]
    apps = [e for e in listing if e[2] == TYPE_APPL]
    if args.all:
        wanted = entries + (apps if args.apps else [])
    else:
        if not args.names:
            raise TiError("indiquez des noms de variables ou --all")
        wanted = []
        for n in args.names:
            n = n.replace("/", "\\").lower()
            fold, _, name = n.rpartition("\\")
            match = [e for e in entries
                     if e[0].lower() == (fold or "main")
                     and e[1].lower() == name]
            if not match and not fold:      # sinon, une application ?
                match = [e for e in apps if e[1].lower() == name]
            if not match:
                raise TiError(f"{n} introuvable (voir la commande dir)")
            wanted += match

    outdir = args.output or transfer_dir()
    if args.all and not args.output:
        outdir = os.path.join(outdir,
                              time.strftime("sauvegarde_%Y%m%d_%H%M%S"))
    os.makedirs(outdir, exist_ok=True)

    for folder, name, vt, size, attr in wanted:
        if vt == TYPE_APPL:
            print(f"Réception de l'application {name} ({size} octets, "
                  "patience)... ", end="", flush=True)
            e = link.recv_flash(name)
            path = os.path.join(outdir, f"{name}.89k")
            write_flash_file(path, e)
            print(f"OK ({len(e.data)} octets) -> {path}")
            continue
        ext = TYPE_EXT.get(vt)
        if ext is None:
            print(f"{folder}\\{name} : type 0x{vt:02X} non géré, ignoré")
            continue
        print(f"Réception de {folder}\\{name}... ", end="", flush=True)
        e = link.recv_var(folder, name, vt, attr)
        path = var_path(outdir, folder, name, ext)
        write_89_file(path, e)
        print(f"OK ({len(e.data)} octets) -> {path}")


def main():
    global DEBUG
    p = argparse.ArgumentParser(description="Communication avec une TI-89 "
                                "Titanium par câble USB.")
    p.add_argument("--debug", action="store_true",
                   help="affiche les paquets échangés")
    p.add_argument("--timeout", type=float, default=10.0,
                   help="délai d'attente en secondes (défaut 10)")
    p.add_argument("--no-zlp", action="store_true",
                   help="ne pas envoyer de paquet USB de longueur nulle")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="liste les périphériques USB (diagnostic)")
    sub.add_parser("ping", help="teste la liaison")
    s = sub.add_parser("screenshot", help="capture l'écran")
    s.add_argument("output", nargs="?", default=None,
                   help="fichier image .png ou .pbm (défaut : ecran_DATE.png). Un "
                   "chemin relatif est placé dans le dossier Transfer")
    s.add_argument("--full", action="store_true",
                   help="tampon complet 240x128 au lieu de 160x100")
    s = sub.add_parser("send", help="envoie des fichiers .89x et des "
                       "applications .89k")
    s.add_argument("files", nargs="+")
    s.add_argument("--folder", default=None,
                   help="dossier cible (ex. main). \"\" = dossier courant")
    sub.add_parser("dir", help="liste les variables de la calculatrice")
    sub.add_parser("infos", help="OS, mémoire, piles, horloge")
    s = sub.add_parser("get", help="récupère des variables")
    s.add_argument("names", nargs="*",
                   help="variables (ex. bounce ou main\\bounce ; sans "
                   "dossier : main)")
    s.add_argument("--all", action="store_true",
                   help="récupère toutes les variables")
    s.add_argument("--apps", action="store_true",
                   help="avec --all : récupère aussi les applications "
                   "Flash (long)")
    s.add_argument("-o", "--output", default=None,
                   help="dossier de destination (défaut : dossier Transfer)")
    s = sub.add_parser("info", help="affiche le contenu d'un fichier")
    s.add_argument("files", nargs="+")

    args = p.parse_args()
    DEBUG = args.debug

    try:
        if args.cmd == "list":
            list_devices()
            return 0

        if args.cmd == "info":
            for path in args.files:
                print(f"{path}:")
                parse = parse_flash_file if is_flash_file(path) \
                    else parse_89_file
                for e in parse(path):
                    print(f"  {e}")
            return 0

        # On lit les fichiers avant d'ouvrir la liaison
        todo = []
        if args.cmd == "send":
            for path in args.files:
                if not is_flash_file(path):
                    todo += parse_89_file(path)
                    continue
                for b in parse_flash_file(path):
                    if b.dtype == FLASH_LICENSE:
                        continue            # TiLP ne l'envoie pas non plus
                    if b.dtype == FLASH_AMS:
                        raise TiError(f"{path} : mise à jour de l'OS, non "
                                      "gérée par ce script (utilisez TiLP "
                                      "ou TI Connect)")
                    if b.dtype != TYPE_APPL:
                        raise TiError(f"{path} : bloc Flash de type "
                                      f"0x{b.dtype:02X} non géré")
                    todo.append(b)

        link = Link(timeout=args.timeout, zlp=not args.no_zlp)
        try:
            if args.cmd == "ping":
                link.ping()
                print("La TI-89 Titanium répond.")
            elif args.cmd == "screenshot":
                data = link.screenshot()
                crop = (240, 128) if args.full else (160, 100)
                out = args.output or time.strftime("ecran_%Y%m%d_%H%M%S.png")
                if not os.path.isabs(out):
                    out = os.path.join(transfer_dir(), out)
                out = save_screen(data, out, crop=crop)
                print(f"Écran enregistré dans {out} "
                      f"({len(data)} octets reçus)")
            elif args.cmd == "dir":
                do_dir(link)
            elif args.cmd == "infos":
                do_infos(link)
            elif args.cmd == "get":
                do_get(link, args)
            elif args.cmd == "send":
                for e in todo:
                    kind = "l'application " if isinstance(e, FlashEntry) \
                        else ""
                    print(f"Envoi de {kind}{e.fullname} ({len(e.data)} "
                          "octets)... ", end="", flush=True)
                    if isinstance(e, FlashEntry):
                        name = link.send_flash(e)
                    else:
                        name = link.send_var(e, args.folder)
                    print(f"OK -> {name}")
        finally:
            link.close()
    except TiError as ex:
        print(f"Erreur : {ex}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
