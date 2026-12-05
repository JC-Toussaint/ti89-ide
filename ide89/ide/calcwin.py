"""Calculator window: transfers between the PC (the Transfer folder) and a real TI-89
Titanium over the direct USB cable (tilink.py: TI's DUSB protocol, in Python)."""
import os
import queue
import shutil
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from . import tilink
from . import realcalc
from .fonts import SANS, MONO

COL = {"bg": "#2b2d31", "panel": "#232428", "fg": "#d4d4d4", "muted": "#8b8f98",
       "ok": "#4ade80", "err": "#f87171", "info": "#93c5fd"}

FILE_EXTS = (".89z", ".89p", ".89s", ".89e", ".89f", ".89t", ".89l", ".89m", ".89c",
             ".89x", ".89y", ".89a", ".89i", ".89g", ".89d", ".89k")


def is_wsl():
    try:
        with open("/proc/version") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def prepare_usb(progress):
    """Under WSL: the calculator shared with Linux by usbipd, and accessible."""
    if os.name == "nt" or not is_wsl():
        return
    dev = realcalc.wsl_device()
    if dev is None:
        busid, state = realcalc.usbipd_state()
        if busid is None:
            raise tilink.TiError(state)
        progress(f"Sharing USB port {busid} with WSL…")
        err = realcalc.usbipd_attach()
        if err:
            raise tilink.TiError(err)
        for _ in range(50):
            dev = realcalc.wsl_device()
            if dev:
                break
            time.sleep(0.1)
        if dev is None:
            raise tilink.TiError("the calculator does not show up in WSL after sharing")
    if not os.access(dev, os.R_OK | os.W_OK):
        raise tilink.TiError("no permission on the USB device. Once, in the terminal:\n  "
                             + realcalc.udev_install_command()
                             + "\nthen unplug and plug the calculator back in.")


def size_text(n):
    if n is None:
        return ""
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB"


class CalculatorWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("TI-89 Titanium — Transfer")
        self.configure(bg=COL["bg"])
        self.geometry("1060x620")
        self.minsize(760, 440)
        self.q = queue.Queue()
        self.busy = False
        self.calc_entries = []          # (folder, name, type, size, attr) from dirlist
        self.screen_img = None
        self._build()
        self.refresh_pc()
        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._close)

    # ------------------------------------------------------------ interface
    def _build(self):
        top = tk.Frame(self, bg=COL["bg"])
        top.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        top.columnconfigure(0, weight=1)
        top.columnconfigure(2, weight=1)
        top.rowconfigure(1, weight=1)

        tk.Label(top, text="PC — Transfer folder", bg=COL["bg"], fg=COL["fg"],
                 font=(SANS, 10, "bold"), anchor="w").grid(row=0, column=0, sticky="we")
        tk.Label(top, text="TI-89 Titanium", bg=COL["bg"], fg=COL["fg"],
                 font=(SANS, 10, "bold"), anchor="w").grid(row=0, column=2, sticky="we")

        self.pc = self._tree(top, ("size",), ("Size",), (90,))
        self.pc.master.grid(row=1, column=0, sticky="nsew")
        self.pc.bind("<Double-Button-1>", lambda e: self.send())

        mid = tk.Frame(top, bg=COL["bg"])
        mid.grid(row=1, column=1, padx=6)
        self.btn_send = ttk.Button(mid, text="Send →", command=self.send)
        self.btn_send.pack(fill="x", pady=4)
        self.btn_recv = ttk.Button(mid, text="← Receive", command=self.receive)
        self.btn_recv.pack(fill="x", pady=4)

        self.calc = self._tree(top, ("type", "size", "state"), ("Type", "Size", "State"),
                               (52, 68, 70))
        self.calc.master.grid(row=1, column=2, sticky="nsew")
        self.calc.bind("<Double-Button-1>", lambda e: self.receive())

        pcbar = tk.Frame(top, bg=COL["bg"])
        pcbar.grid(row=2, column=0, sticky="we", pady=(4, 0))
        ttk.Button(pcbar, text="Add file…", command=self.add_file, style="Small.TButton", width=10).pack(side="left")
        ttk.Button(pcbar, text="Delete", command=self.delete_file, style="Small.TButton", width=7).pack(side="left", padx=4)
        ttk.Button(pcbar, text="Refresh", command=self.refresh_pc, style="Small.TButton", width=8).pack(side="left")
        tk.Label(pcbar, text="To calc folder:", bg=COL["bg"], fg=COL["muted"],
                 font=(SANS, 9)).pack(side="left", padx=(12, 2))
        self.dest = tk.StringVar(value="")
        dest = tk.Entry(pcbar, textvariable=self.dest, width=9, bg=COL["panel"], fg=COL["fg"],
                        insertbackground="white", relief="flat", font=(MONO, 10))
        dest.pack(side="left")
        from .app import Tooltip
        Tooltip(dest, "Folder of the calculator where the files are sent.\n"
                      "Empty: the folder written in each file (usually main).")

        calcbar = tk.Frame(top, bg=COL["bg"])
        calcbar.grid(row=2, column=2, sticky="we", pady=(4, 0))
        self.btn_refresh = ttk.Button(calcbar, text="Refresh", command=self.refresh_calc, style="Small.TButton", width=8)
        self.btn_refresh.pack(side="left")
        self.btn_backup = ttk.Button(calcbar, text="Back up all", command=self.backup, style="Small.TButton", width=12)
        self.btn_backup.pack(side="left", padx=4)
        self.with_apps = tk.BooleanVar(value=False)
        tk.Checkbutton(calcbar, text="with Flash apps", variable=self.with_apps,
                       bg=COL["bg"], fg=COL["muted"], selectcolor=COL["panel"],
                       activebackground=COL["bg"], activeforeground="white", bd=0,
                       highlightthickness=0, font=(SANS, 9)).pack(side="left")
        self.btn_screen = ttk.Button(calcbar, text="Screen", command=self.screenshot, style="Small.TButton", width=7)
        self.btn_screen.pack(side="left", padx=4)
        self.btn_infos = ttk.Button(calcbar, text="Infos", command=self.infos, style="Small.TButton", width=6)
        self.btn_infos.pack(side="left")

        # bottom: screenshot / infos, progress, status
        bottom = tk.Frame(self, bg=COL["bg"])
        bottom.pack(fill="x", padx=8, pady=(0, 8))
        self.screen = tk.Label(bottom, bg=COL["panel"], width=40, height=8,
                               text="Screen: press Screen", fg=COL["muted"], font=(SANS, 9))
        self.screen.pack(side="left")
        self.details = tk.Text(bottom, height=8, bg=COL["panel"], fg=COL["fg"], relief="flat",
                               font=(MONO, 9), state="disabled", wrap="word")
        self.details.pack(side="left", fill="both", expand=True, padx=(8, 0))

        prog = tk.Frame(self, bg=COL["bg"])
        prog.pack(fill="x", padx=8, pady=(0, 8))
        self.bar = ttk.Progressbar(prog, mode="determinate", length=220)
        self.bar.pack(side="left")
        self.status = tk.Label(prog, text=f"Transfer folder: {tilink.transfer_dir()}",
                               bg=COL["bg"], fg=COL["muted"], anchor="w", font=(SANS, 9))
        self.status.pack(side="left", fill="x", expand=True, padx=8)

    def _tree(self, master, cols, titles, widths):
        f = tk.Frame(master, bg=COL["panel"])
        tv = ttk.Treeview(f, columns=cols, selectmode="extended")
        tv.heading("#0", text="Name", anchor="w")
        tv.column("#0", width=150, stretch=True)
        for c, t, w in zip(cols, titles, widths):
            tv.heading(c, text=t, anchor="w")
            tv.column(c, width=w, stretch=False, anchor="w")
        sb = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tv.pack(fill="both", expand=True)
        return tv

    def _set_status(self, text, color=None):
        self.status.configure(text=text, fg=color or COL["muted"])

    def _show_details(self, text):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    # ------------------------------------------------------------ PC side
    def refresh_pc(self):
        tv = self.pc
        tv.delete(*tv.get_children())
        root = tilink.transfer_dir()
        nodes = {"": ""}
        for dirpath, dirs, files in os.walk(root):
            dirs.sort()
            rel = os.path.relpath(dirpath, root)
            rel = "" if rel == "." else rel
            parent = nodes.get(os.path.dirname(rel) if rel else "", "")
            if rel:
                nodes[rel] = tv.insert(parent, "end", iid="d:" + rel,
                                       text=os.path.basename(rel) + "/", open=True)
            for name in sorted(files):
                path = os.path.join(dirpath, name)
                tv.insert(nodes[rel], "end", iid="f:" + path, text=name,
                          values=(size_text(os.path.getsize(path)),))

    def _selected_files(self):
        """Selected sendable files (a folder selects the files in it)."""
        out = []
        for iid in self.pc.selection():
            items = [iid] if iid.startswith("f:") else self._leaves(iid)
            for it in items:
                path = it[2:]
                if path.lower().endswith(FILE_EXTS) and path not in out:
                    out.append(path)
        return out

    def _leaves(self, iid):
        out = []
        for c in self.pc.get_children(iid):
            out += [c] if c.startswith("f:") else self._leaves(c)
        return out

    def add_file(self):
        paths = filedialog.askopenfilenames(
            parent=self, title="Add files to the Transfer folder",
            initialdir=self.app._dir() if hasattr(self.app, "_dir") else None,
            filetypes=[("TI-89 files", " ".join("*" + e for e in FILE_EXTS)),
                       ("All files", "*")])
        if not paths:
            return
        for p in paths:
            sub = "apps" if p.lower().endswith(".89k") else "main"
            try:
                sub = tilink.parse_89_file(p)[0].folder or sub
            except Exception:
                pass
            dest = os.path.join(tilink.transfer_dir(), sub)
            os.makedirs(dest, exist_ok=True)
            shutil.copy2(p, dest)
        self.refresh_pc()
        self._set_status(f"{len(paths)} file(s) added to the Transfer folder.", COL["ok"])

    def delete_file(self):
        files = [i[2:] for i in self.pc.selection() if i.startswith("f:")]
        if not files:
            return
        if not messagebox.askyesno("Delete", f"Delete {len(files)} file(s) from the Transfer "
                                   "folder?", parent=self):
            return
        for p in files:
            os.remove(p)
        self.refresh_pc()

    # ------------------------------------------------------------ calculator side
    def _fill_calc(self, entries):
        self.calc_entries = entries
        tv = self.calc
        tv.delete(*tv.get_children())
        folders = {}
        for folder, name, vt, size, attr in entries:
            if vt == tilink.TYPE_FOLDER:
                folders[name] = tv.insert("", "end", iid="F:" + name, text=name + "\\",
                                          open=True)
        apps = None
        for k, (folder, name, vt, size, attr) in enumerate(entries):
            if vt == tilink.TYPE_FOLDER:
                continue
            state = {3: "archived", 1: "locked"}.get(attr, "")
            tname = tilink.VAR_TYPES.get(vt, f"0x{vt:02X}" if vt is not None else "?")
            if vt == tilink.TYPE_APPL:
                if apps is None:
                    apps = tv.insert("", "end", iid="A:", text="Flash applications", open=True)
                parent = apps
            else:
                if folder not in folders:
                    folders[folder] = tv.insert("", "end", iid="F:" + folder,
                                                text=folder + "\\", open=True)
                parent = folders[folder]
            tv.insert(parent, "end", iid=f"V:{k}", text=name,
                      values=(tname, size_text(size), state))

    def _selected_vars(self):
        out = []
        for iid in self.calc.selection():
            kids = [iid] if iid.startswith("V:") else list(self.calc.get_children(iid))
            for k in kids:
                e = self.calc_entries[int(k[2:])]
                if e not in out:
                    out.append(e)
        return out

    # ------------------------------------------------------------ jobs (a thread)
    def _run(self, title, job):
        """Runs job(link, report) in a thread with an open USB link."""
        if self.busy:
            return
        self.busy = True
        for b in (self.btn_send, self.btn_recv, self.btn_refresh, self.btn_backup,
                  self.btn_screen, self.btn_infos):
            b.configure(state="disabled")
        self.bar.configure(value=0, maximum=100)
        self._set_status(title + "…", COL["info"])

        def report(msg):
            self.q.put(("status", msg))

        def work():
            try:
                prepare_usb(report)
                report("Connecting to the calculator…")
                link = tilink.Link(timeout=10.0)
                link.on_progress = lambda done, total: self.q.put(("progress", done, total))
                try:
                    result = job(link, report)
                finally:
                    link.close()
                self.q.put(("done", result))
            except tilink.TiError as e:
                self.q.put(("error", str(e)))
            except Exception as e:                     # pyusb missing, file error...
                self.q.put(("error", f"{type(e).__name__}: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "status":
                    self._set_status(msg[1], COL["info"])
                elif kind == "progress":
                    done, total = msg[1], msg[2]
                    self.bar.configure(maximum=max(total, 1), value=done)
                else:
                    self.busy = False
                    for b in (self.btn_send, self.btn_recv, self.btn_refresh, self.btn_backup,
                              self.btn_screen, self.btn_infos):
                        b.configure(state="normal")
                    if kind == "error":
                        self.bar.configure(value=0)
                        self._set_status("✘ " + msg[1].splitlines()[0], COL["err"])
                        self._show_details(msg[1])
                    elif msg[1] is not None:
                        msg[1]()                       # what to do in the interface
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self._poll)

    # ------------------------------------------------------------ actions
    def refresh_calc(self, after=None):
        """Reads the calculator's list; after: a message shown before the count (the
        result of the transfer that asked for this refresh)."""
        def job(link, report):
            report("Reading the list of variables…")
            entries = link.dirlist()

            def done():
                self._fill_calc(entries)
                n = sum(1 for e in entries if e[2] not in (tilink.TYPE_FOLDER, tilink.TYPE_APPL))
                msg = f"{n} variable(s) on the calculator."
                self._set_status(f"✔ {after}  —  {msg}" if after else f"✔ {msg}", COL["ok"])
            return done
        self._run("Reading the calculator", job)

    def send(self):
        files = self._selected_files()
        if not files:
            self._set_status("Select files of the Transfer folder to send (left).", COL["err"])
            return
        try:
            todo = []
            for path in files:
                if tilink.is_flash_file(path):
                    for b in tilink.parse_flash_file(path):
                        if b.dtype == tilink.TYPE_APPL:
                            todo.append(b)
                        elif b.dtype == tilink.FLASH_AMS:
                            raise tilink.TiError(f"{os.path.basename(path)}: an OS update, "
                                                 "not handled here (use TiLP or TI Connect)")
                else:
                    todo += tilink.parse_89_file(path)
        except (tilink.TiError, OSError) as e:
            self._set_status("✘ " + str(e), COL["err"])
            return
        folder = self.dest.get().strip() or None

        def job(link, report):
            sent = []
            for e in todo:
                report(f"Sending {e.fullname} ({size_text(len(e.data))})…")
                if isinstance(e, tilink.FlashEntry):
                    sent.append(link.send_flash(e))
                else:
                    sent.append(link.send_var(e, folder))

            def done():
                self._show_details("Sent:\n" + "\n".join(sent))
                self.refresh_calc(after=f"Sent: {', '.join(sent)}")
            return done
        self._run("Sending", job)

    def _receive_into(self, link, report, wanted, outdir):
        saved = []
        for folder, name, vt, size, attr in wanted:
            if vt == tilink.TYPE_APPL:
                report(f"Receiving the application {name} ({size_text(size)}, be patient)…")
                e = link.recv_flash(name)
                path = os.path.join(outdir, "apps", f"{name}.89k")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tilink.write_flash_file(path, e)
            else:
                ext = tilink.TYPE_EXT.get(vt)
                if ext is None:
                    continue                           # type not handled
                report(f"Receiving {folder}\\{name}…")
                e = link.recv_var(folder, name, vt, attr)
                path = tilink.var_path(outdir, folder, name, ext)
                tilink.write_89_file(path, e)
            saved.append(path)
        return saved

    def receive(self):
        wanted = self._selected_vars()
        if not wanted:
            self._set_status("Select variables of the calculator to receive (right; "
                             "Refresh first).", COL["err"])
            return

        def job(link, report):
            saved = self._receive_into(link, report, wanted, tilink.transfer_dir())

            def done():
                self.refresh_pc()
                self._set_status(f"✔ {len(saved)} file(s) received in the Transfer folder.",
                                 COL["ok"])
            return done
        self._run("Receiving", job)

    def backup(self):
        apps = self.with_apps.get()

        def job(link, report):
            report("Reading the list of variables…")
            listing = link.dirlist()
            wanted = [e for e in listing if e[2] not in (tilink.TYPE_FOLDER, tilink.TYPE_APPL)]
            if apps:
                wanted += [e for e in listing if e[2] == tilink.TYPE_APPL]
            outdir = os.path.join(tilink.transfer_dir(),
                                  time.strftime("sauvegarde_%Y%m%d_%H%M%S"))
            saved = self._receive_into(link, report, wanted, outdir)

            def done():
                self._fill_calc(listing)
                self.refresh_pc()
                self._set_status(f"✔ Backup: {len(saved)} file(s) in "
                                 f"{os.path.basename(outdir)}", COL["ok"])
            return done
        self._run("Backing up the calculator", job)

    def screenshot(self):
        def job(link, report):
            report("Reading the screen…")
            data = link.screenshot()
            path = os.path.join(tilink.transfer_dir(), time.strftime("ecran_%Y%m%d_%H%M%S.png"))
            path = tilink.save_screen(data, path)

            def done():
                self._show_png(path)
                self.refresh_pc()
                self._set_status(f"✔ Screen saved: {os.path.basename(path)}", COL["ok"])
            return done
        self._run("Screenshot", job)

    def _show_png(self, path):
        try:
            from PIL import Image, ImageTk
            img = Image.open(path).convert("L").resize((320, 200), Image.NEAREST)
            self.screen_img = ImageTk.PhotoImage(img)
            self.screen.configure(image=self.screen_img, text="", width=320, height=200)
        except Exception as e:
            self.screen.configure(text=f"cannot show the image ({e})")

    def infos(self):
        def job(link, report):
            report("Reading the calculator's information…")
            i = link.get_infos()

            def done():
                self._show_details(self.infos_text(i))
                self._set_status("✔ Calculator information read.", COL["ok"])
            return done
        self._run("Information", job)

    @staticmethod
    def infos_text(i):
        def ko(n):
            return "?" if n is None else f"{n / 1024:,.0f} KB"
        lines = [f"Model        : {i.get('produit', 'TI-89 Titanium')}",
                 f"OS version   : {i.get('os', '?')}   boot {i.get('boot', '?')}"]
        if "hw" in i:
            lines.append(f"Hardware     : HW{i['hw']}")
        lines.append(f"Free RAM     : {ko(i.get('ram_free'))} of {ko(i.get('ram_user'))}")
        lines.append(f"Free archive : {ko(i.get('flash_free'))} of {ko(i.get('flash_user'))}")
        if i.get("piles_ok") is not None:
            lines.append("Batteries    : " + ("OK" if i["piles_ok"] else
                                              "LOW (avoid sending applications)"))
        if "horloge" in i:
            lines.append(f"Clock        : {i['horloge']:%d/%m/%Y %H:%M:%S}"
                         + ("" if i.get("horloge_on") else " (stopped)"))
        if "id" in i:
            lines.append(f"ID           : {i['id']}")
        return "\n".join(lines)

    def _close(self):
        if self.busy and not messagebox.askyesno(
                "Transfer in progress", "A transfer is in progress. Close anyway?", parent=self):
            return
        self.app.calc_window = None
        self.destroy()
