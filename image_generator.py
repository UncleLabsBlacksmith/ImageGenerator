"""
OpenRouter Image Generator - Tkinter GUI by Uncle Engineer

ความสามารถ
  - เลือกโมเดลสร้างภาพได้ทุกตัวของ OpenRouter (ดึงสดจาก /api/v1/images/models)
  - เพิ่มโมเดลเองแบบ manual ได้ (เก็บถาวรใน settings.json)
  - พารามิเตอร์ปรับตามที่โมเดลนั้นรองรับจริง (resolution / aspect / seed / n / quality / ...)
  - บันทึกภาพลงโฟลเดอร์อัตโนมัติ
  - เก็บประวัติเป็นรายการภาพ (thumbnail) + prompt + ต้นทุนต่อภาพ
  - แดชบอร์ดสรุปค่าใช้จ่าย รวม/แยกโมเดล กรองตามวันที่ ส่งออก CSV
  - ตั้งค่า API key ได้จากเมนูในโปรแกรม (บันทึกลงไฟล์ .env ให้เอง)

ติดตั้ง:
    pip install requests python-dotenv pillow

ถ้ายังไม่ได้ติดตั้ง เปิดโปรแกรมแล้วจะมีหน้าต่างบอกวิธีติดตั้งพร้อมคำสั่งที่คัดลอกได้
"""

import base64
import csv
import importlib
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import ttk, filedialog, messagebox

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(APP_DIR, ".env")
ENV_KEY_NAME = "OPENROUTER_API_KEY"

# (ชื่อโมดูลที่ import, ชื่อแพ็กเกจสำหรับ pip, ใช้ทำอะไร)
REQUIRED_PACKAGES = [
    ("requests", "requests", "เรียก API ของ OpenRouter"),
    ("dotenv", "python-dotenv", "อ่าน/เขียน API key ในไฟล์ .env"),
    ("PIL", "pillow", "เปิด ย่อ และแสดงผลรูปภาพ"),
]


def check_packages():
    """คืนลิสต์แพ็กเกจที่ยังไม่ได้ติดตั้ง"""
    missing = []
    for module, package, why in REQUIRED_PACKAGES:
        try:
            importlib.import_module(module)
        except ImportError:
            missing.append((module, package, why))
    return missing


MISSING_PACKAGES = check_packages()

if not MISSING_PACKAGES:
    import requests
    from dotenv import load_dotenv
    from PIL import Image, ImageTk

    load_dotenv(ENV_FILE)

API_KEY = os.getenv(ENV_KEY_NAME)
API_URL = "https://openrouter.ai/api/v1/images"
MODELS_URL = "https://openrouter.ai/api/v1/images/models"
KEY_INFO_URL = "https://openrouter.ai/api/v1/key"
KEYS_PAGE_URL = "https://openrouter.ai/keys"


DATA_DIR = os.path.join(APP_DIR, "data")
THUMB_DIR = os.path.join(DATA_DIR, "thumbs")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
MODELS_CACHE = os.path.join(DATA_DIR, "models_cache.json")
PRICING_CACHE = os.path.join(DATA_DIR, "pricing_cache.json")
DEFAULT_OUTPUT_DIR = os.path.join(APP_DIR, "outputs")

DEFAULT_MODEL = "bytedance-seed/seedream-4.5"

NONE_LABEL = "— ไม่ส่ง —"
THUMB_SIZE = 64
MAX_HISTORY_ROWS = 400

# ชื่อสไตล์ -> (พื้นหลัง, hover, กดค้าง, สีตัวอักษร)
# ปุ่มทั้งโปรแกรมใช้สีเดียวกัน (App) ยกเว้นปุ่ม "สร้างภาพ" ที่เป็นสีเด่น (Primary)
BUTTON_COLORS = {
    "Primary.TButton": ("#2563eb", "#1d4ed8", "#1e40af", "#ffffff"),   # สร้างภาพ
    "App.TButton":     ("#475569", "#334155", "#1e293b", "#ffffff"),   # ปุ่มอื่นทั้งหมด
}

EXT_BY_MEDIA = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}

# ใช้เมื่อโมเดลไม่บอก supported_parameters (เช่นโมเดลที่ผู้ใช้เพิ่มเอง)
FALLBACK_PARAMS = {
    "resolution": {"type": "enum", "values": ["1K", "2K", "4K"]},
    "aspect_ratio": {"type": "enum", "values": [
        "1:1", "3:2", "2:3", "4:3", "3:4", "4:5", "5:4",
        "16:9", "9:16", "21:9", "9:21", "2:1", "1:2", "auto",
    ]},
    "quality": {"type": "enum", "values": ["auto", "low", "medium", "high"]},
    "background": {"type": "enum", "values": ["auto", "opaque", "transparent"]},
    "output_format": {"type": "enum", "values": ["png", "jpeg", "webp"]},
    "n": {"type": "range", "min": 1, "max": 10},
    "output_compression": {"type": "range", "min": 0, "max": 100},
    "seed": {"type": "boolean"},
}

# ลำดับและป้ายกำกับของพารามิเตอร์บน UI
PARAM_LABELS = [
    ("resolution", "Resolution"),
    ("aspect_ratio", "Aspect"),
    ("quality", "Quality"),
    ("background", "Background"),
    ("output_format", "Format"),
    ("n", "จำนวนภาพ"),
    ("output_compression", "Compression"),
    ("seed", "Seed"),
]


# ---------------------------------------------------------------- utils
def ensure_dirs():
    for d in (DATA_DIR, THUMB_DIR, DEFAULT_OUTPUT_DIR):
        os.makedirs(d, exist_ok=True)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def fmt_cost(value, estimated=False, dash="-"):
    if not isinstance(value, (int, float)):
        return dash
    prefix = "~" if estimated else ""
    if value and abs(value) < 0.001:
        return f"{prefix}${value:.5f}"
    return f"{prefix}${value:.4f}"


def rec_cost(rec):
    """ต้นทุนต่อภาพของ 1 รายการ (รองรับประวัติเก่าที่เก็บ cost ไว้แค่ภาพแรก)"""
    c = rec.get("cost")
    return float(c) if isinstance(c, (int, float)) else 0.0


def slugify(text, maxlen=40):
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text or "").strip("-")
    return s[:maxlen] or "image"


def open_in_explorer(path, select=False):
    try:
        if sys.platform == "win32":
            if select and os.path.isfile(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                os.startfile(path)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R" if select else "-a", path] if select
                             else ["open", path])
        else:
            subprocess.Popen(["xdg-open", path if not select else os.path.dirname(path)])
        return True
    except Exception:
        return False


# ------------------------------------------------------- env / api key
def read_env_key():
    """อ่าน API key จากไฟล์ .env โดยตรง (ไม่พึ่ง python-dotenv)"""
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith(ENV_KEY_NAME + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return None


def write_env_key(value):
    """เขียน/อัปเดต OPENROUTER_API_KEY ในไฟล์ .env โดยเก็บบรรทัดอื่นไว้เหมือนเดิม"""
    lines = []
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        pass

    new_line = f"{ENV_KEY_NAME}={value}"
    replaced = False
    for i, line in enumerate(lines):
        if line.strip().startswith(ENV_KEY_NAME + "="):
            lines[i] = new_line
            replaced = True
            break
    if not replaced:
        lines.append(new_line)

    tmp = ENV_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")
    os.replace(tmp, ENV_FILE)


def mask_key(value):
    if not value:
        return "(ยังไม่ได้ตั้งค่า)"
    if len(value) <= 14:
        return value[:4] + "..."
    return f"{value[:10]}...{value[-4:]}  ({len(value)} ตัวอักษร)"


def make_text_readonly(text, window, menu_parent=None):
    """ทำให้ Text แก้ไขไม่ได้ แต่ยังเลือกข้อความ / Ctrl+C / Ctrl+A / คลิกขวาคัดลอกได้"""

    def copy_selection(_event=None):
        try:
            data = text.get("sel.first", "sel.last")
        except tk.TclError:
            data = text.get("1.0", "end").strip()
        if data:
            window.clipboard_clear()
            window.clipboard_append(data)
        return "break"

    def select_all(_event=None):
        text.tag_add("sel", "1.0", "end-1c")
        text.mark_set("insert", "1.0")
        return "break"

    def block(event):
        # ปล่อยเฉพาะปุ่มที่ใช้เลื่อน/เลือก ที่เหลือไม่ให้แก้ข้อความ
        if event.state & 0x4:            # กด Ctrl ค้าง
            return None
        if event.keysym in ("Left", "Right", "Up", "Down", "Home", "End",
                            "Prior", "Next", "Shift_L", "Shift_R",
                            "Control_L", "Control_R", "Alt_L", "Alt_R", "Escape"):
            return None
        return "break"

    text.bind("<Control-c>", copy_selection)
    text.bind("<Control-C>", copy_selection)
    text.bind("<Control-Insert>", copy_selection)
    text.bind("<Control-a>", select_all)
    text.bind("<Control-A>", select_all)
    text.bind("<Key>", block)

    menu = tk.Menu(menu_parent or window, tearoff=0)
    menu.add_command(label="คัดลอก  (Ctrl+C)", command=copy_selection)
    menu.add_command(label="เลือกทั้งหมด  (Ctrl+A)", command=select_all)

    def popup(event):
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    text.bind("<Button-3>", popup)
    return copy_selection, select_all


# ------------------------------------------------------- copyable dialog
class TextDialog:
    """กล่องข้อความที่เลือก/คัดลอก (Ctrl+C) ได้ ใช้ tkinter ล้วน ไม่ต้องมีแพ็กเกจเสริม"""

    def __init__(self, parent, title, body, width=86, height=22,
                 copy_text=None, on_close=None):
        self.on_close = on_close
        self.copy_text = copy_text
        if parent is None:
            self.win = tk.Tk()
            self.owns_root = True
        else:
            self.win = tk.Toplevel(parent)
            self.owns_root = False
        self.win.title(title)
        self.win.minsize(600, 320)

        frame = tk.Frame(self.win, padx=12, pady=12)
        frame.pack(fill="both", expand=True)

        tk.Label(frame, text=title, font=("Tahoma", 12, "bold"),
                 anchor="w", fg="#1e293b").pack(fill="x", pady=(0, 8))

        box = tk.Frame(frame)
        box.pack(fill="both", expand=True)
        self.text = tk.Text(box, wrap="word", width=width, height=height,
                            font=("Consolas", 10), padx=10, pady=10,
                            bg="#f8fafc", fg="#0f172a", relief="solid", borderwidth=1)
        sb = tk.Scrollbar(box, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.text.insert("1.0", body)
        make_text_readonly(self.text, self.win)   # เลือก/Ctrl+C ได้ แต่พิมพ์ทับไม่ได้

        tk.Label(frame, text="เลือกข้อความแล้วกด Ctrl+C เพื่อคัดลอกได้เลย",
                 fg="#64748b", anchor="w").pack(fill="x", pady=(8, 0))

        btns = tk.Frame(frame)
        btns.pack(fill="x", pady=(10, 0))
        if copy_text:
            tk.Button(btns, text="คัดลอกคำสั่งติดตั้ง", command=self.copy,
                      bg="#475569", fg="white", activebackground="#334155",
                      activeforeground="white", relief="flat",
                      font=("Tahoma", 9, "bold"), padx=14, pady=6).pack(side="left")
        tk.Button(btns, text="ปิด", command=self.close,
                  bg="#475569", fg="white", activebackground="#334155",
                  activeforeground="white", relief="flat",
                  font=("Tahoma", 9, "bold"), padx=20, pady=6).pack(side="right")

        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.text.focus_set()

    def copy(self):
        self.win.clipboard_clear()
        self.win.clipboard_append(self.copy_text or self.text.get("1.0", "end").strip())
        self.win.update()

    def close(self):
        if callable(self.on_close):
            self.on_close()
        if self.owns_root:
            self.win.destroy()
        else:
            self.win.destroy()

    def wait(self):
        if self.owns_root:
            self.win.mainloop()


def requirements_text(missing=None):
    """ข้อความคำแนะนำการติดตั้งแพ็กเกจ (คัดลอกได้)"""
    missing_names = {pkg for _, pkg, _ in (missing or [])}
    pip_cmd = "pip install " + " ".join(pkg for _, pkg, _ in REQUIRED_PACKAGES)
    py = sys.executable or "python"

    lines = []
    if missing:
        lines += [
            "โปรแกรมนี้ยังขาดแพ็กเกจที่จำเป็น จึงยังเริ่มทำงานไม่ได้",
            "ติดตั้งตามขั้นตอนด้านล่างแล้วเปิดโปรแกรมใหม่อีกครั้ง",
        ]
    else:
        lines += ["แพ็กเกจที่โปรแกรมนี้ต้องใช้ (ตอนนี้ติดตั้งครบแล้ว)"]
    lines += ["", "รายการแพ็กเกจ", "-" * 66]
    for module, package, why in REQUIRED_PACKAGES:
        mark = "[ ขาด ]" if package in missing_names else "[ ครบ ]"
        lines.append(f"  {mark}  {package:<14} (import {module:<9}) : {why}")

    lines += [
        "",
        "วิธีติดตั้ง — เปิด Command Prompt หรือ PowerShell แล้วรันคำสั่งนี้",
        "-" * 66,
        f"    {pip_cmd}",
        "",
        "ถ้าในเครื่องมี Python หลายตัว ให้ระบุตัวที่ใช้รันโปรแกรมนี้โดยตรง",
        "-" * 66,
        f'    "{py}" -m pip install ' + " ".join(p for _, p, _ in REQUIRED_PACKAGES),
        "",
        "ถ้าติดตั้งแล้วยังไม่ผ่าน ลองอัปเกรด pip ก่อน",
        "-" * 66,
        f'    "{py}" -m pip install --upgrade pip',
        "",
        "ตรวจสอบว่าติดตั้งสำเร็จหรือยัง",
        "-" * 66,
        '    python -c "import requests, dotenv, PIL; print(\'ok\')"',
        "",
        "ข้อมูลเครื่องที่ใช้อยู่",
        "-" * 66,
        f"    Python  : {sys.version.split()[0]}",
        f"    ที่อยู่  : {py}",
        f"    โปรแกรม : {os.path.abspath(__file__)}",
    ]
    return "\n".join(lines), pip_cmd


def show_missing_packages_dialog(missing):
    """แสดงหน้าต่างเตือนตอนยังไม่ได้ติดตั้งแพ็กเกจ (เรียกก่อนสร้างแอปหลัก)"""
    body, pip_cmd = requirements_text(missing)
    try:
        dlg = TextDialog(None, "ยังติดตั้งแพ็กเกจไม่ครบ", body,
                         copy_text=pip_cmd, height=24)
        dlg.win.geometry("820x600")
        dlg.wait()
    except Exception:
        print(body)
        print()
        print("ติดตั้งด้วยคำสั่ง:", pip_cmd)


# ---------------------------------------------------------------- app
class ImageGenApp:
    def __init__(self, root):
        ensure_dirs()
        self.root = root
        root.title("OpenRouter Image Generator by Uncle Engineer")
        root.geometry("1320x820")
        root.minsize(1040, 660)

        self.queue = queue.Queue()
        self.settings = load_json(SETTINGS_FILE, {})
        self.history = load_json(HISTORY_FILE, {}).get("items", [])

        self.output_dir = self.settings.get("output_dir") or DEFAULT_OUTPUT_DIR
        self.custom_models = list(self.settings.get("custom_models", []))

        self.models = []              # [{id, name, supported_parameters, manual}]
        self.model_by_id = {}
        self.pricing = load_json(PRICING_CACHE, {})   # model_id -> {per_image, detail}
        self.pricing_pending = set()
        self.dashboard = None
        self.api_dialog = None
        self.display_to_id = {}
        self.current_model_id = self.settings.get("model") or DEFAULT_MODEL

        self.pil_image = None
        self.raw_bytes = None
        self.media_type = "image/png"
        self.current_path = None
        self.tk_image = None
        self.last_size = (0, 0)
        self.thumb_refs = {}
        self.row_by_iid = {}
        self.busy = False
        self.start_time = 0.0

        self._build_ui()
        self._apply_saved_prompt()
        self._load_models_from_cache()
        self._refresh_models(background=True)
        self._rebuild_history_tree()

        self.root.after(100, self._poll_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        if not API_KEY:
            self._set_status("ยังไม่ได้ตั้งค่า API Key — เมนู ตั้งค่า > ตั้งค่า API Key...")

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        style = ttk.Style()
        style.configure("History.Treeview", rowheight=THUMB_SIZE + 8)
        self._setup_button_styles(style)

        bottom = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        bottom.pack(side="bottom", fill="x")
        self.progress = ttk.Progressbar(bottom, mode="indeterminate", length=160)
        self.progress.pack(side="right")
        self.status_var = tk.StringVar(value="พร้อมใช้งาน")
        ttk.Label(bottom, textvariable=self.status_var, anchor="w").pack(
            side="left", fill="x", expand=True)

        self._build_menubar()

        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=8, pady=8)

        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=0)
        paned.add(right, weight=1)

        self._build_history_panel(left)
        self._build_main_panel(right)

        self.root.bind("<Control-Return>", lambda e: self.generate())

    def _build_menubar(self):
        menubar = tk.Menu(self.root)

        m_file = tk.Menu(menubar, tearoff=0)
        m_file.add_command(label="เปิดโฟลเดอร์บันทึกภาพ", command=self.open_output_dir)
        m_file.add_command(label="เปลี่ยนโฟลเดอร์บันทึก...", command=self.choose_output_dir)
        m_file.add_separator()
        m_file.add_command(label="แดชบอร์ดค่าใช้จ่าย", command=self.open_dashboard)
        m_file.add_separator()
        m_file.add_command(label="ออกจากโปรแกรม", command=self._on_close)
        menubar.add_cascade(label="ไฟล์", menu=m_file)

        m_set = tk.Menu(menubar, tearoff=0)
        m_set.add_command(label="ตั้งค่า API Key...", command=self.open_api_key_dialog)
        m_set.add_command(label="ตรวจสอบ API Key ปัจจุบัน", command=self.check_api_key)
        m_set.add_separator()
        m_set.add_command(label="รีเฟรชรายการโมเดล",
                          command=lambda: self._refresh_models(background=True))
        menubar.add_cascade(label="ตั้งค่า", menu=m_set)

        m_help = tk.Menu(menubar, tearoff=0)
        m_help.add_command(label="แพ็กเกจที่ต้องติดตั้ง...", command=self.show_requirements)
        m_help.add_command(label="เกี่ยวกับโปรแกรม", command=self.show_about)
        menubar.add_cascade(label="ช่วยเหลือ", menu=m_help)

        self.root.configure(menu=menubar)

    def _setup_button_styles(self, style):
        """ปุ่มสีชัดเจน แยกตามความหมาย: หลัก / รอง / อันตราย / เครื่องมือ"""
        for name, (bg, hover, pressed, fg) in BUTTON_COLORS.items():
            style.configure(
                name,
                background=bg, foreground=fg,
                bordercolor=bg, lightcolor=bg, darkcolor=bg,
                focuscolor=bg, relief="flat", borderwidth=0,
                padding=(12, 7), font=("Tahoma", 9, "bold"),
            )
            style.map(
                name,
                background=[("disabled", "#c3cad4"), ("pressed", pressed), ("active", hover)],
                foreground=[("disabled", "#8b93a1")],
                bordercolor=[("disabled", "#c3cad4"), ("pressed", pressed), ("active", hover)],
                lightcolor=[("disabled", "#c3cad4"), ("pressed", pressed), ("active", hover)],
                darkcolor=[("disabled", "#c3cad4"), ("pressed", pressed), ("active", hover)],
                relief=[("pressed", "flat"), ("active", "flat")],
            )
        style.configure("Primary.TButton", padding=(20, 10), font=("Tahoma", 10, "bold"))
        style.configure("Card.TFrame", background="#ffffff", relief="solid", borderwidth=1)

    def _build_history_panel(self, parent):
        parent.configure(width=430)
        head = ttk.Frame(parent)
        head.pack(fill="x", pady=(0, 6))
        ttk.Label(head, text="ประวัติการสร้างภาพ",
                  font=("Tahoma", 10, "bold")).pack(side="left")
        ttk.Button(head, text="เปิดโฟลเดอร์", style="App.TButton",
                   command=self.open_output_dir).pack(side="right")
        ttk.Button(head, text="แดชบอร์ดค่าใช้จ่าย", style="App.TButton",
                   command=self.open_dashboard).pack(side="right", padx=(0, 6))

        search = ttk.Frame(parent)
        search.pack(fill="x", pady=(0, 6))
        ttk.Label(search, text="ค้นหา:").pack(side="left")
        self.hist_search_var = tk.StringVar()
        self.hist_search_var.trace_add("write", lambda *a: self._rebuild_history_tree())
        ttk.Entry(search, textvariable=self.hist_search_var).pack(
            side="left", fill="x", expand=True, padx=(6, 0))

        self.hist_total_var = tk.StringVar(value="")
        ttk.Label(parent, textvariable=self.hist_total_var, foreground="#0f766e",
                  font=("Tahoma", 9, "bold")).pack(fill="x", pady=(0, 4))

        self.hist_btns = ttk.Frame(parent)
        self.hist_btns.pack(side="bottom", fill="x", pady=(6, 0))

        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True)

        cols = ("time", "model", "cost", "prompt")
        self.tree = ttk.Treeview(wrap, columns=cols, show="tree headings",
                                 style="History.Treeview", selectmode="browse")
        self.tree.heading("#0", text="")
        self.tree.heading("time", text="เวลา")
        self.tree.heading("model", text="โมเดล")
        self.tree.heading("cost", text="ต้นทุน/ภาพ")
        self.tree.heading("prompt", text="Prompt")
        self.tree.column("#0", width=THUMB_SIZE + 16, minwidth=THUMB_SIZE + 16, stretch=False)
        self.tree.column("time", width=100, minwidth=90, stretch=False)
        self.tree.column("model", width=115, minwidth=90, stretch=False)
        self.tree.column("cost", width=80, minwidth=70, stretch=False, anchor="e")
        self.tree.column("prompt", width=200, minwidth=120, stretch=True)
        self.tree.tag_configure("estimated", foreground="#92400e")

        vsb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", self._on_history_select)
        self.tree.bind("<Double-1>", lambda e: self.use_history_prompt())
        self.tree.bind("<Button-3>", self._show_history_menu)

        self.hist_menu = tk.Menu(self.root, tearoff=0)
        self.hist_menu.add_command(label="ใช้ prompt นี้", command=self.use_history_prompt)
        self.hist_menu.add_command(label="ใช้ prompt + ตั้งค่าเดิม",
                                   command=lambda: self.use_history_prompt(with_params=True))
        self.hist_menu.add_separator()
        self.hist_menu.add_command(label="เปิดไฟล์ภาพ", command=self.open_history_file)
        self.hist_menu.add_command(label="เปิดที่ตั้งไฟล์",
                                   command=lambda: self.open_history_file(reveal=True))
        self.hist_menu.add_command(label="คัดลอก prompt", command=self.copy_history_prompt)
        self.hist_menu.add_separator()
        self.hist_menu.add_command(label="ลบรายการ", command=self.delete_history_item)

        btns = self.hist_btns
        ttk.Button(btns, text="ใช้ prompt นี้", style="App.TButton",
                   command=lambda: self.use_history_prompt(with_params=True)).pack(side="left")
        ttk.Button(btns, text="ลบรายการ", style="App.TButton",
                   command=self.delete_history_item).pack(side="left", padx=6)
        ttk.Button(btns, text="ล้างประวัติ", style="App.TButton",
                   command=self.clear_history).pack(side="right")

    def _build_main_panel(self, parent):
        # ---- model row
        mrow = ttk.LabelFrame(parent, text="โมเดล", padding=8)
        mrow.pack(fill="x")

        line1 = ttk.Frame(mrow)
        line1.pack(fill="x")
        ttk.Label(line1, text="เลือก:").pack(side="left")
        self.model_var = tk.StringVar()
        self.model_combo = ttk.Combobox(line1, textvariable=self.model_var,
                                        state="readonly", width=60)
        self.model_combo.pack(side="left", fill="x", expand=True, padx=(6, 6))
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_selected)
        ttk.Button(line1, text="รีเฟรช", style="App.TButton",
                   command=lambda: self._refresh_models(background=True)).pack(side="left")

        line2 = ttk.Frame(mrow)
        line2.pack(fill="x", pady=(6, 0))
        ttk.Label(line2, text="กรอง:").pack(side="left")
        self.model_filter_var = tk.StringVar()
        self.model_filter_var.trace_add("write", lambda *a: self._refill_model_combo())
        ttk.Entry(line2, textvariable=self.model_filter_var, width=22).pack(
            side="left", padx=(6, 16))

        ttk.Label(line2, text="เพิ่มเอง:").pack(side="left")
        self.manual_var = tk.StringVar()
        manual_entry = ttk.Entry(line2, textvariable=self.manual_var, width=30)
        manual_entry.pack(side="left", padx=(6, 4))
        manual_entry.bind("<Return>", lambda e: self.add_manual_model())
        ttk.Button(line2, text="+ เพิ่ม", style="App.TButton",
                   command=self.add_manual_model).pack(side="left")
        ttk.Button(line2, text="ลบโมเดลที่เพิ่มเอง", style="App.TButton",
                   command=self.remove_manual_model).pack(side="left", padx=(6, 0))

        self.model_info_var = tk.StringVar(value="")
        ttk.Label(mrow, textvariable=self.model_info_var, foreground="#666",
                  wraplength=820, justify="left").pack(fill="x", pady=(6, 0))

        # ---- prompt
        prow = ttk.LabelFrame(parent, text="Prompt", padding=8)
        prow.pack(fill="x", pady=(8, 0))
        self.prompt_box = tk.Text(prow, height=4, wrap="word", font=("Tahoma", 11))
        self.prompt_box.pack(fill="x")

        # ---- params
        self.opts = ttk.LabelFrame(parent, text="พารามิเตอร์", padding=8)
        self.opts.pack(fill="x", pady=(8, 0))

        grid = ttk.Frame(self.opts)
        grid.pack(fill="x")
        self.param_widgets = {}
        for i, (key, label) in enumerate(PARAM_LABELS):
            col = (i % 4) * 2
            row = i // 4
            lbl = ttk.Label(grid, text=label + ":")
            lbl.grid(row=row, column=col, sticky="e", padx=(0, 6), pady=4)
            var = tk.StringVar(value=NONE_LABEL)
            if key in ("n", "output_compression", "seed"):
                w = ttk.Entry(grid, textvariable=var, width=14)
            else:
                w = ttk.Combobox(grid, textvariable=var, state="readonly", width=14)
            w.grid(row=row, column=col + 1, sticky="w", padx=(0, 18), pady=4)
            self.param_widgets[key] = {"label": lbl, "widget": w, "var": var}

        line3 = ttk.Frame(self.opts)
        line3.pack(fill="x", pady=(6, 0))
        self.unlock_var = tk.BooleanVar(value=bool(self.settings.get("unlock_params", False)))
        ttk.Checkbutton(line3, text="ปลดล็อกพารามิเตอร์ทั้งหมด (ไม่สนใจว่าโมเดลรองรับหรือไม่)",
                        variable=self.unlock_var,
                        command=self._apply_model_params).pack(side="left")

        # ---- output folder + actions
        arow = ttk.Frame(parent, padding=(0, 8))
        arow.pack(fill="x")
        ttk.Label(arow, text="โฟลเดอร์บันทึก:").pack(side="left")
        self.outdir_var = tk.StringVar(value=self.output_dir)
        ttk.Entry(arow, textvariable=self.outdir_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=(6, 6))
        ttk.Button(arow, text="เปลี่ยน...", style="App.TButton",
                   command=self.choose_output_dir).pack(side="left")

        arow2 = ttk.Frame(parent)
        arow2.pack(fill="x")
        self.gen_btn = ttk.Button(arow2, text="▶  สร้างภาพ  (Ctrl+Enter)", style="Primary.TButton",
                                  command=self.generate)
        self.gen_btn.pack(side="right")
        self.save_btn = ttk.Button(arow2, text="บันทึกสำเนา...", style="App.TButton",
                                   command=self.save_image_as, state="disabled")
        self.save_btn.pack(side="right", padx=(0, 8))

        # ---- preview
        self.preview_frame = ttk.Frame(parent, relief="groove", borderwidth=1)
        self.preview_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.preview_label = ttk.Label(
            self.preview_frame, anchor="center", justify="center", foreground="#888",
            text="ยังไม่มีภาพ\n\nเลือกโมเดล พิมพ์ prompt แล้วกด \"สร้างภาพ\"")
        self.preview_label.pack(fill="both", expand=True)
        self.preview_frame.bind("<Configure>", self._on_resize)

    def _apply_saved_prompt(self):
        last = self.settings.get("prompt")
        if not last and self.history:
            last = self.history[0].get("prompt")
        self.prompt_box.insert("1.0", last or
                               "โปสเตอร์ร้านกาแฟสไตล์มินิมอล แสงธรรมชาติ โทนอบอุ่น")

    def _set_status(self, text):
        self.status_var.set(text)

    # ------------------------------------------------------- models
    def _load_models_from_cache(self):
        cached = load_json(MODELS_CACHE, {}).get("data")
        if cached:
            self._set_models(cached, note="จากแคช")
        else:
            self._set_models([], note="กำลังโหลดรายการโมเดล...")

    def _refresh_models(self, background=True):
        self._set_status("กำลังโหลดรายการโมเดลจาก OpenRouter...")
        t = threading.Thread(target=self._fetch_models_worker, daemon=True)
        t.start()
        if not background:
            t.join(timeout=30)

    def _fetch_models_worker(self):
        try:
            headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
            r = requests.get(MODELS_URL, headers=headers, timeout=60)
            r.raise_for_status()
            data = r.json().get("data") or []
            items = [{
                "id": m.get("id"),
                "name": m.get("name") or m.get("id"),
                "description": (m.get("description") or "")[:400],
                "supported_parameters": m.get("supported_parameters") or {},
            } for m in data if m.get("id")]
            items.sort(key=lambda m: m["name"].lower())
            self.queue.put(("models", items))
        except Exception as e:
            self.queue.put(("models_err", f"{type(e).__name__}: {e}"))

    def _set_models(self, api_models, note=""):
        merged = list(api_models)
        known = {m["id"] for m in merged}
        for mid in self.custom_models:
            if mid not in known:
                merged.append({"id": mid, "name": mid, "description": "",
                               "supported_parameters": {}, "manual": True})
        self.models = merged
        self.model_by_id = {m["id"]: m for m in merged}
        self._refill_model_combo()

        if self.current_model_id not in self.model_by_id and merged:
            self.current_model_id = merged[0]["id"]
        self._select_model(self.current_model_id)
        if note:
            self._set_status(f"โมเดลสร้างภาพ {len(merged)} รายการ ({note})")

    # --------------------------------------------------- pricing
    def _ensure_pricing(self, model_id):
        """ดึงราคาต่อภาพของโมเดล (แคชไว้ใน pricing_cache.json)"""
        if not model_id or model_id in self.pricing or model_id in self.pricing_pending:
            return
        self.pricing_pending.add(model_id)
        threading.Thread(target=self._fetch_pricing_worker,
                         args=(model_id,), daemon=True).start()

    def _fetch_pricing_worker(self, model_id):
        info = {"per_image": None, "detail": "ไม่ทราบราคา"}
        try:
            headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
            r = requests.get(f"{MODELS_URL}/{model_id}/endpoints",
                             headers=headers, timeout=45)
            if r.status_code == 200:
                eps = (r.json() or {}).get("endpoints") or []
                prices = (eps[0].get("pricing") or []) if eps else []
                parts = []
                for pr in prices:
                    cost, unit = pr.get("cost_usd"), pr.get("unit")
                    billable = pr.get("billable", "")
                    if cost is None:
                        continue
                    if billable == "output_image" and unit == "image":
                        info["per_image"] = float(cost)
                    parts.append(f"{billable} ${cost:g}/{unit}")
                if parts:
                    info["detail"] = " · ".join(parts)
        except Exception as e:
            info["detail"] = f"ดึงราคาไม่สำเร็จ ({type(e).__name__})"
        self.queue.put(("pricing", (model_id, info)))

    def _price_text(self, model_id):
        info = self.pricing.get(model_id)
        if not info:
            return "ราคา: กำลังตรวจสอบ..."
        if info.get("per_image") is not None:
            return f"ราคา: ${info['per_image']:.4f}/ภาพ"
        return f"ราคา: {info.get('detail', 'ไม่ทราบ')}"

    def _model_display(self, m):
        if m.get("manual"):
            return f"★ {m['id']}"
        return f"{m['name']}  [{m['id']}]"

    def _refill_model_combo(self):
        needle = self.model_filter_var.get().strip().lower()
        shown = [m for m in self.models
                 if not needle or needle in m["id"].lower() or needle in m["name"].lower()]
        self.display_to_id = {self._model_display(m): m["id"] for m in shown}
        values = list(self.display_to_id.keys())
        self.model_combo.configure(values=values)
        # ถ้าโมเดลปัจจุบันยังอยู่ในรายการที่กรอง ให้คงไว้
        cur = self.model_by_id.get(self.current_model_id)
        if cur and self._model_display(cur) in self.display_to_id:
            self.model_var.set(self._model_display(cur))
        elif values:
            self.model_var.set(values[0])

    def _select_model(self, model_id):
        m = self.model_by_id.get(model_id)
        if not m:
            return
        self.current_model_id = model_id
        disp = self._model_display(m)
        if disp not in self.display_to_id:
            self.model_filter_var.set("")
        self.model_var.set(disp)
        self._apply_model_params()

    def _on_model_selected(self, _event=None):
        mid = self.display_to_id.get(self.model_var.get())
        if mid:
            self.current_model_id = mid
            self._apply_model_params()

    def _model_params_spec(self):
        m = self.model_by_id.get(self.current_model_id) or {}
        spec = m.get("supported_parameters") or {}
        if self.unlock_var.get() or (m.get("manual") and not spec):
            merged = dict(FALLBACK_PARAMS)
            merged.update(spec)
            return merged
        return spec

    def _apply_model_params(self):
        m = self.model_by_id.get(self.current_model_id) or {}
        spec = self._model_params_spec()

        for key, entry in self.param_widgets.items():
            w, var = entry["widget"], entry["var"]
            rule = spec.get(key)
            if not rule:
                var.set("")
                w.configure(state="disabled")
                entry["label"].configure(foreground="#aaa")
                continue

            entry["label"].configure(foreground="")
            if isinstance(w, ttk.Combobox):
                values = [NONE_LABEL] + list(rule.get("values", []))
                w.configure(values=values, state="readonly")
                if var.get() not in values:
                    var.set(NONE_LABEL)
            else:
                w.configure(state="normal")
                if key == "n" and not var.get().strip():
                    var.set("1")

        self._ensure_pricing(self.current_model_id)
        supported = ", ".join(sorted(spec.keys())) or "ไม่มีพารามิเตอร์เพิ่มเติม"
        desc = (m.get("description") or "").split("\n")[0][:160]
        tag = " (เพิ่มเอง)" if m.get("manual") else ""
        self.model_info_var.set(
            f"{m.get('name', self.current_model_id)}{tag}"
            f"   |   {self._price_text(self.current_model_id)}"
            f"   |   รองรับ: {supported}"
            + (f"\n{desc}" if desc else ""))

    def add_manual_model(self):
        mid = self.manual_var.get().strip()
        if not mid:
            return
        if mid in self.model_by_id:
            self.manual_var.set("")
            self._select_model(mid)
            self._set_status(f"มีโมเดล {mid} อยู่แล้ว — เลือกให้แล้ว")
            return
        self.custom_models.append(mid)
        self.models.append({"id": mid, "name": mid, "description": "",
                            "supported_parameters": {}, "manual": True})
        self.model_by_id[mid] = self.models[-1]
        self.manual_var.set("")
        self.model_filter_var.set("")
        self._refill_model_combo()
        self._select_model(mid)
        self._save_settings()
        self._set_status(f"เพิ่มโมเดล {mid} แล้ว")

    def remove_manual_model(self):
        mid = self.current_model_id
        if mid not in self.custom_models:
            messagebox.showinfo("ลบไม่ได้",
                                "ลบได้เฉพาะโมเดลที่เพิ่มเอง (มีเครื่องหมาย ★)")
            return
        if not messagebox.askyesno("ยืนยัน", f"ลบโมเดล {mid} ออกจากรายการ?"):
            return
        self.custom_models.remove(mid)
        self.models = [m for m in self.models if m["id"] != mid]
        self.model_by_id.pop(mid, None)
        self._refill_model_combo()
        if self.models:
            self._select_model(self.display_to_id.get(self.model_var.get(),
                                                      self.models[0]["id"]))
        self._save_settings()
        self._set_status(f"ลบโมเดล {mid} แล้ว")

    # ------------------------------------------------------- generate
    def _collect_params(self):
        spec = self._model_params_spec()
        payload = {}
        for key, entry in self.param_widgets.items():
            if key not in spec:
                continue
            raw = entry["var"].get().strip()
            if not raw or raw == NONE_LABEL:
                continue
            if key in ("n", "seed", "output_compression"):
                try:
                    payload[key] = int(raw)
                except ValueError:
                    raise ValueError(f"{key} ต้องเป็นตัวเลขจำนวนเต็ม (ได้ '{raw}')")
                rule = spec.get(key) or {}
                if rule.get("type") == "range":
                    lo, hi = rule.get("min"), rule.get("max")
                    if lo is not None and payload[key] < lo:
                        raise ValueError(f"{key} ต้องไม่น้อยกว่า {lo}")
                    if hi is not None and payload[key] > hi:
                        raise ValueError(f"{key} ต้องไม่เกิน {hi}")
            else:
                payload[key] = raw
        return payload

    def generate(self):
        if self.busy:
            return
        if not API_KEY:
            if messagebox.askyesno(
                    "ยังไม่ได้ตั้งค่า API Key",
                    "ยังไม่พบ OPENROUTER_API_KEY\n\n"
                    "ต้องการตั้งค่า API key ตอนนี้เลยไหม?"):
                self.open_api_key_dialog()
            return
        if not self.current_model_id:
            messagebox.showwarning("ยังไม่ได้เลือกโมเดล", "กรุณาเลือกโมเดลก่อน")
            return

        prompt = self.prompt_box.get("1.0", "end").strip()
        if not prompt:
            messagebox.showwarning("Prompt ว่าง", "กรุณาพิมพ์ prompt ก่อน")
            return

        try:
            params = self._collect_params()
        except ValueError as e:
            messagebox.showwarning("ค่าพารามิเตอร์ไม่ถูกต้อง", str(e))
            return

        payload = {"model": self.current_model_id, "prompt": prompt}
        payload.update(params)

        try:
            os.makedirs(self.output_dir, exist_ok=True)
        except Exception as e:
            messagebox.showerror("โฟลเดอร์บันทึกใช้ไม่ได้", str(e))
            return

        self.busy = True
        self.gen_btn.configure(state="disabled")
        self.progress.start(12)
        self.start_time = time.time()
        self._set_status(f"กำลังสร้างภาพด้วย {self.current_model_id} ...")

        est = (self.pricing.get(self.current_model_id) or {}).get("per_image")
        threading.Thread(target=self._worker,
                         args=(payload, params, self.output_dir, est), daemon=True).start()

    def _worker(self, payload, params, outdir, price_per_image=None):
        try:
            r = requests.post(
                API_URL,
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=600,
            )
            if r.status_code != 200:
                self.queue.put(("error", f"HTTP {r.status_code}\n{r.text[:1200]}"))
                return

            data = r.json()
            items = data.get("data") or []
            if not items:
                self.queue.put(("error", "ไม่ได้รับภาพกลับมา\n" + json.dumps(data)[:1000]))
                return

            request_cost = (data.get("usage") or {}).get("cost")
            stamp = datetime.now()
            slug = slugify(payload["model"].replace("/", "_"))
            records = []

            for idx, item in enumerate(items):
                raw = None
                if item.get("b64_json"):
                    raw = base64.b64decode(item["b64_json"])
                elif item.get("url"):
                    raw = requests.get(item["url"], timeout=300).content
                if not raw:
                    continue

                media = item.get("media_type") or "image/png"
                ext = EXT_BY_MEDIA.get(media, ".png")
                suffix = f"_{idx + 1}" if len(items) > 1 else ""
                fname = f"{stamp:%Y%m%d-%H%M%S}_{slug}{suffix}{ext}"
                path = os.path.join(outdir, fname)
                with open(path, "wb") as f:
                    f.write(raw)

                records.append({
                    "id": f"{stamp:%Y%m%d%H%M%S}-{idx}",
                    "time": stamp.isoformat(timespec="seconds"),
                    "model": payload["model"],
                    "prompt": payload["prompt"],
                    "params": params,
                    "file": path,
                    "media_type": media,
                    "bytes": raw,
                })

            # ต้นทุนต่อภาพ: ใช้ค่าจริงจาก usage หารจำนวนภาพ ถ้าไม่มีค่อยใช้ราคาป้ายของโมเดล
            n_img = len(records)
            if isinstance(request_cost, (int, float)) and n_img:
                per_image, estimated = request_cost / n_img, False
            elif isinstance(price_per_image, (int, float)):
                per_image, estimated = price_per_image, True
                request_cost = price_per_image * n_img
            else:
                per_image, estimated = None, False
            for rec in records:
                rec["cost"] = per_image
                rec["cost_estimated"] = estimated
                rec["request_cost"] = request_cost
                rec["batch"] = n_img

            if not records:
                self.queue.put(("error", "ตอบกลับมาแต่ไม่มีข้อมูลภาพที่อ่านได้\n"
                                + json.dumps(data)[:1000]))
                return
            self.queue.put(("ok", records))

        except requests.exceptions.Timeout:
            self.queue.put(("error", "หมดเวลารอ (timeout) — ลองใหม่อีกครั้ง"))
        except Exception as e:
            self.queue.put(("error", f"{type(e).__name__}: {e}"))

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "ok":
                    self._on_success(payload)
                elif kind == "error":
                    self._on_error(payload)
                elif kind == "models":
                    self._set_models(payload, note="อัปเดตล่าสุด")
                    save_json(MODELS_CACHE, {"fetched": time.time(), "data": payload})
                elif kind == "models_err":
                    self._set_status(f"โหลดรายการโมเดลไม่สำเร็จ: {payload}")
                elif kind == "pricing":
                    mid, info = payload
                    self.pricing[mid] = info
                    self.pricing_pending.discard(mid)
                    save_json(PRICING_CACHE, self.pricing)
                    if mid == self.current_model_id:
                        self._apply_model_params()
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _finish(self):
        self.busy = False
        self.progress.stop()
        self.gen_btn.configure(state="normal")

    def _on_success(self, records):
        self._finish()
        elapsed = time.time() - self.start_time
        request_cost = records[0].get("request_cost")
        estimated = records[0].get("cost_estimated")

        for rec in records:
            raw = rec.pop("bytes", None)
            try:
                img = Image.open(io.BytesIO(raw))
                img.load()
            except Exception:
                img = None
            rec["width"], rec["height"] = img.size if img else (0, 0)
            rec["thumb"] = self._make_thumb(rec["id"], img)
            self.history.insert(0, rec)

        last = records[-1]
        self._show_image_file(last["file"])
        self._save_history()
        self._rebuild_history_tree()
        self._save_settings()

        w, h = last.get("width", 0), last.get("height", 0)
        cost_txt = ""
        if isinstance(request_cost, (int, float)):
            cost_txt = f" | {'ประมาณ ' if estimated else ''}${request_cost:.4f}"
        self._set_status(
            f"สำเร็จ — {len(records)} ภาพ | {w}x{h} px | {elapsed:.1f} วินาที{cost_txt}"
            f" | บันทึกที่ {self.output_dir}")

    def _on_error(self, msg):
        self._finish()
        self._set_status("เกิดข้อผิดพลาด")
        messagebox.showerror("สร้างภาพไม่สำเร็จ", msg)

    # ------------------------------------------------------- history
    def _make_thumb(self, rec_id, img):
        if img is None:
            return ""
        try:
            t = img.copy()
            t.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
            if t.mode not in ("RGB", "RGBA"):
                t = t.convert("RGBA")
            path = os.path.join(THUMB_DIR, f"{rec_id}.png")
            t.save(path, "PNG")
            return path
        except Exception:
            return ""

    def _thumb_image(self, rec):
        path = rec.get("thumb") or ""
        key = rec.get("id")
        if key in self.thumb_refs:
            return self.thumb_refs[key]
        src = path if os.path.isfile(path) else rec.get("file")
        if not src or not os.path.isfile(src):
            return None
        try:
            img = Image.open(src)
            img.load()
            img.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            self.thumb_refs[key] = photo
            return photo
        except Exception:
            return None

    def _rebuild_history_tree(self):
        needle = self.hist_search_var.get().strip().lower() if hasattr(
            self, "hist_search_var") else ""
        self.tree.delete(*self.tree.get_children())
        self.row_by_iid.clear()

        shown = 0
        total_cost = 0.0
        for rec in self.history:
            if needle and needle not in (rec.get("prompt", "") + " "
                                         + rec.get("model", "")).lower():
                continue
            if shown >= MAX_HISTORY_ROWS:
                break
            shown += 1
            when = rec.get("time", "").replace("T", " ")[5:16]
            model_short = rec.get("model", "").split("/")[-1]
            prompt = " ".join(rec.get("prompt", "").split())
            photo = self._thumb_image(rec)
            est = bool(rec.get("cost_estimated"))
            cost_txt = fmt_cost(rec.get("cost"), est)
            total_cost += rec_cost(rec)
            iid = self.tree.insert("", "end", text="", image=photo or "",
                                   values=(when, model_short, cost_txt, prompt),
                                   tags=("estimated",) if est else ())
            self.row_by_iid[iid] = rec

        if getattr(self, "dashboard", None) is not None and self.dashboard.win.winfo_exists():
            self.dashboard.refresh()

        all_cost = sum(rec_cost(r) for r in self.history)
        if needle:
            self.hist_total_var.set(
                f"แสดง {shown} ภาพ · รวม {fmt_cost(total_cost, dash='$0')}"
                f"   (ทั้งหมด {len(self.history)} ภาพ · {fmt_cost(all_cost, dash='$0')})")
        else:
            self.hist_total_var.set(
                f"ทั้งหมด {len(self.history)} ภาพ · รวม {fmt_cost(all_cost, dash='$0')}")

    def _show_history_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        try:
            self.hist_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.hist_menu.grab_release()

    def _selected_record(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return self.row_by_iid.get(sel[0])

    def _on_history_select(self, _event=None):
        rec = self._selected_record()
        if not rec:
            return
        path = rec.get("file")
        if path and os.path.isfile(path):
            self._show_image_file(path)
            p = " ".join(rec.get("prompt", "").split())
            params = ", ".join(f"{k}={v}" for k, v in (rec.get("params") or {}).items())
            cost_txt = fmt_cost(rec.get("cost"), bool(rec.get("cost_estimated")))
            self._set_status(f"{rec.get('model')} | {rec.get('width')}x{rec.get('height')}"
                             f" | ต้นทุน {cost_txt}"
                             + (f" | {params}" if params else "")
                             + f" | {p[:90]}")
        else:
            self._set_status(f"ไม่พบไฟล์: {path}")

    def use_history_prompt(self, with_params=False):
        rec = self._selected_record()
        if not rec:
            return
        self.prompt_box.delete("1.0", "end")
        self.prompt_box.insert("1.0", rec.get("prompt", ""))
        if with_params:
            mid = rec.get("model")
            if mid and mid in self.model_by_id:
                self._select_model(mid)
            elif mid:
                self.manual_var.set(mid)
                self.add_manual_model()
            for key, val in (rec.get("params") or {}).items():
                entry = self.param_widgets.get(key)
                if entry and str(entry["widget"].cget("state")) != "disabled":
                    entry["var"].set(str(val))
        self._set_status("ดึง prompt จากประวัติแล้ว")

    def copy_history_prompt(self):
        rec = self._selected_record()
        if not rec:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(rec.get("prompt", ""))
        self._set_status("คัดลอก prompt แล้ว")

    def open_history_file(self, reveal=False):
        rec = self._selected_record()
        if not rec:
            return
        path = rec.get("file")
        if not path or not os.path.isfile(path):
            messagebox.showwarning("ไม่พบไฟล์", str(path))
            return
        open_in_explorer(path, select=reveal)

    def delete_history_item(self):
        rec = self._selected_record()
        if not rec:
            return
        path = rec.get("file")
        ans = messagebox.askyesnocancel(
            "ลบรายการ",
            "ลบไฟล์ภาพออกจากดิสก์ด้วยหรือไม่?\n\n"
            f"{path}\n\n"
            "Yes = ลบทั้งรายการและไฟล์\n"
            "No = ลบเฉพาะรายการในประวัติ (เก็บไฟล์ไว้)")
        if ans is None:
            return
        if ans and path and os.path.isfile(path):
            try:
                os.remove(path)
            except Exception as e:
                messagebox.showerror("ลบไฟล์ไม่สำเร็จ", str(e))
                return
        thumb = rec.get("thumb")
        if ans and thumb and os.path.isfile(thumb):
            try:
                os.remove(thumb)
            except Exception:
                pass
        self.thumb_refs.pop(rec.get("id"), None)
        self.history = [h for h in self.history if h.get("id") != rec.get("id")]
        self._save_history()
        self._rebuild_history_tree()
        self._set_status("ลบรายการแล้ว")

    def clear_history(self):
        if not self.history:
            return
        if not messagebox.askyesno(
                "ล้างประวัติ",
                "ล้างรายการประวัติทั้งหมด?\n(ไฟล์ภาพในโฟลเดอร์จะยังอยู่ครบ)"):
            return
        self.history = []
        self.thumb_refs.clear()
        self._save_history()
        self._rebuild_history_tree()
        self._set_status("ล้างประวัติแล้ว (ไฟล์ภาพยังอยู่)")

    def _save_history(self):
        save_json(HISTORY_FILE, {"version": 1, "items": self.history})

    # ------------------------------------------------------- preview / save
    def _show_image_file(self, path):
        try:
            with open(path, "rb") as f:
                self.raw_bytes = f.read()
            img = Image.open(io.BytesIO(self.raw_bytes))
            img.load()
        except Exception as e:
            self._set_status(f"เปิดภาพไม่สำเร็จ: {e}")
            return
        self.pil_image = img
        self.current_path = path
        self.save_btn.configure(state="normal")
        self.last_size = (0, 0)
        self._render_preview()

    def _on_resize(self, _event):
        if self.pil_image is not None:
            self._render_preview()

    def _render_preview(self):
        if self.pil_image is None:
            return
        w = self.preview_frame.winfo_width() - 8
        h = self.preview_frame.winfo_height() - 8
        if w < 40 or h < 40 or (w, h) == self.last_size:
            return
        self.last_size = (w, h)
        img = self.pil_image.copy()
        img.thumbnail((w, h), Image.LANCZOS)
        self.tk_image = ImageTk.PhotoImage(img)
        self.preview_label.configure(image=self.tk_image, text="")

    def choose_output_dir(self):
        path = filedialog.askdirectory(initialdir=self.output_dir,
                                       title="เลือกโฟลเดอร์สำหรับบันทึกภาพ")
        if not path:
            return
        self.output_dir = path
        self.outdir_var.set(path)
        self._save_settings()
        self._set_status(f"โฟลเดอร์บันทึก: {path}")

    def open_output_dir(self):
        os.makedirs(self.output_dir, exist_ok=True)
        open_in_explorer(self.output_dir)

    def save_image_as(self):
        if not self.raw_bytes:
            return
        ext = os.path.splitext(self.current_path or "")[1] or ".png"
        path = filedialog.asksaveasfilename(
            defaultextension=ext,
            initialfile=os.path.basename(self.current_path or f"image{ext}"),
            filetypes=[("Image", "*.png *.jpg *.jpeg *.webp"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "wb") as f:
                f.write(self.raw_bytes)
            self._set_status(f"บันทึกสำเนาแล้ว: {path}")
        except Exception as e:
            messagebox.showerror("บันทึกไม่สำเร็จ", str(e))

    # ------------------------------------------------------- settings
    # ------------------------------------------------------- api key / help
    def open_api_key_dialog(self):
        if self.api_dialog is not None and self.api_dialog.win.winfo_exists():
            self.api_dialog.win.lift()
            self.api_dialog.win.focus_force()
            return
        self.api_dialog = ApiKeyDialog(self)

    def on_api_key_changed(self):
        """เรียกหลังบันทึก key ใหม่ — ใช้งานได้ทันทีโดยไม่ต้องเปิดโปรแกรมใหม่"""
        if API_KEY:
            self._set_status("บันทึก API key แล้ว — กำลังโหลดรายการโมเดลใหม่...")
            self.pricing_pending.clear()
            self._refresh_models(background=True)
        else:
            self._set_status("ล้าง API key แล้ว — ตั้งค่าใหม่ได้ที่เมนู ตั้งค่า > ตั้งค่า API Key")

    def check_api_key(self):
        if not API_KEY:
            messagebox.showwarning(
                "ยังไม่ได้ตั้งค่า API Key",
                "ยังไม่พบ API key\nไปที่เมนู ตั้งค่า > ตั้งค่า API Key... เพื่อใส่ key")
            return
        self._set_status("กำลังตรวจสอบ API key ...")
        self.root.update_idletasks()
        try:
            r = requests.get(KEY_INFO_URL,
                             headers={"Authorization": f"Bearer {API_KEY}"}, timeout=30)
            if r.status_code == 200:
                d = (r.json() or {}).get("data") or {}
                usage = d.get("usage")
                remain = d.get("limit_remaining")
                msg = [f"key: {mask_key(API_KEY)}", f"ชื่อ key: {d.get('label') or '(ไม่มีชื่อ)'}"]
                if isinstance(usage, (int, float)):
                    msg.append(f"ใช้ไปแล้วทั้งหมด: ${usage:.4f}")
                if isinstance(d.get("usage_daily"), (int, float)):
                    msg.append(f"ใช้วันนี้: ${d['usage_daily']:.4f}")
                if isinstance(d.get("usage_monthly"), (int, float)):
                    msg.append(f"ใช้เดือนนี้: ${d['usage_monthly']:.4f}")
                if isinstance(remain, (int, float)):
                    msg.append(f"เครดิตคงเหลือ: ${remain:.4f}")
                elif d.get("limit") is None:
                    msg.append("วงเงิน: ไม่จำกัด (ตามเครดิตในบัญชี)")
                messagebox.showinfo("API Key ใช้งานได้", "\n".join(msg))
                self._set_status("API key ใช้งานได้")
            elif r.status_code == 401:
                messagebox.showerror("API Key ใช้ไม่ได้",
                                     "key ไม่ถูกต้องหรือถูกยกเลิกแล้ว (401)\n"
                                     "ตั้งค่าใหม่ที่เมนู ตั้งค่า > ตั้งค่า API Key")
                self._set_status("API key ใช้ไม่ได้ (401)")
            else:
                messagebox.showerror("ตรวจสอบไม่สำเร็จ",
                                     f"HTTP {r.status_code}\n{r.text[:400]}")
                self._set_status(f"ตรวจสอบ key ไม่สำเร็จ ({r.status_code})")
        except Exception as e:
            messagebox.showerror("เชื่อมต่อไม่ได้", f"{type(e).__name__}: {e}")
            self._set_status("ตรวจสอบ key ไม่สำเร็จ")

    def show_requirements(self):
        body, pip_cmd = requirements_text(check_packages())
        TextDialog(self.root, "แพ็กเกจที่โปรแกรมต้องใช้", body,
                   copy_text=pip_cmd, height=20)

    def show_about(self):
        body, _ = requirements_text(check_packages())
        about = (
            "OpenRouter Image Generator by Uncle Engineer\n"
            "โปรแกรมสร้างภาพผ่าน OpenRouter Images API\n"
            "\n"
            f"โฟลเดอร์โปรแกรม  : {APP_DIR}\n"
            f"ไฟล์ตั้งค่า key   : {ENV_FILE}\n"
            f"โฟลเดอร์บันทึกภาพ : {self.output_dir}\n"
            f"ไฟล์ประวัติ       : {HISTORY_FILE}\n"
            f"API Key ปัจจุบัน  : {mask_key(API_KEY)}\n"
            "\n"
            + "-" * 66 + "\n"
            + body
        )
        TextDialog(self.root, "เกี่ยวกับโปรแกรม", about, height=22)

    # ------------------------------------------------------- dashboard
    def open_dashboard(self):
        if self.dashboard is not None and self.dashboard.win.winfo_exists():
            self.dashboard.refresh()
            self.dashboard.win.deiconify()
            self.dashboard.win.lift()
            self.dashboard.win.focus_force()
            return
        self.dashboard = CostDashboard(self)

    def _save_settings(self):
        self.settings.update({
            "model": self.current_model_id,
            "custom_models": self.custom_models,
            "output_dir": self.output_dir,
            "unlock_params": bool(self.unlock_var.get()),
            "prompt": self.prompt_box.get("1.0", "end").strip(),
        })
        save_json(SETTINGS_FILE, self.settings)

    def _on_close(self):
        self._save_settings()
        self._save_history()
        self.root.destroy()


# ---------------------------------------------------------------- api key ui
class ApiKeyDialog:
    """ตั้งค่า OPENROUTER_API_KEY: วาง key -> ทดสอบ -> บันทึกลงไฟล์ .env"""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("ตั้งค่า API Key ของ OpenRouter")
        self.win.geometry("720x470")
        self.win.minsize(640, 430)
        self.win.transient(app.root)
        self.win.grab_set()

        frame = ttk.Frame(self.win, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="OpenRouter API Key", font=("Tahoma", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, foreground="#64748b", justify="left",
                  text="key จะถูกบันทึกลงไฟล์ .env ข้างโปรแกรม และใช้งานได้ทันที "
                       "โดยไม่ต้องเปิดโปรแกรมใหม่").pack(anchor="w", pady=(2, 10))

        cur = ttk.Frame(frame)
        cur.pack(fill="x")
        ttk.Label(cur, text="ค่าปัจจุบัน:").pack(side="left")
        self.current_var = tk.StringVar(value=mask_key(API_KEY))
        ttk.Label(cur, textvariable=self.current_var,
                  foreground="#0f766e", font=("Consolas", 9)).pack(side="left", padx=(6, 0))

        ttk.Label(frame, text="วาง API key ใหม่:").pack(anchor="w", pady=(12, 2))
        self.key_var = tk.StringVar(value=API_KEY or "")
        self.entry = ttk.Entry(frame, textvariable=self.key_var, show="*",
                               font=("Consolas", 10))
        self.entry.pack(fill="x")

        opts = ttk.Frame(frame)
        opts.pack(fill="x", pady=(6, 0))
        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="แสดง key", variable=self.show_var,
                        command=self._toggle_show).pack(side="left")
        ttk.Button(opts, text="วางจากคลิปบอร์ด", style="App.TButton",
                   command=self._paste).pack(side="left", padx=(10, 0))
        ttk.Button(opts, text="ทดสอบ key", style="App.TButton",
                   command=self.test_key).pack(side="left", padx=(6, 0))

        ttk.Label(frame, text="วิธีขอ key (เลือกข้อความแล้ว Ctrl+C ได้)",
                  font=("Tahoma", 9, "bold")).pack(anchor="w", pady=(14, 4))
        self.info = tk.Text(frame, height=9, wrap="word", font=("Consolas", 9),
                            bg="#f8fafc", fg="#0f172a", relief="solid", borderwidth=1,
                            padx=10, pady=8)
        self.info.pack(fill="both", expand=True)
        self.info.insert("1.0", self._help_text())
        make_text_readonly(self.info, self.win)

        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text="บันทึก", style="App.TButton",
                   command=self.save).pack(side="right")
        ttk.Button(btns, text="ยกเลิก", style="App.TButton",
                   command=self.close).pack(side="right", padx=(0, 6))
        ttk.Button(btns, text="เปิดหน้าเว็บขอ key", style="App.TButton",
                   command=self._open_web).pack(side="left")

        self.status_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.status_var, foreground="#0f766e",
                  wraplength=660, justify="left").pack(fill="x", pady=(8, 0))

        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.entry.focus_set()

    @staticmethod
    def _help_text():
        return (
            "1. เข้าเว็บ " + KEYS_PAGE_URL + "  (ล็อกอินบัญชี OpenRouter ก่อน)\n"
            "2. กด Create Key ตั้งชื่อ เช่น image-generator แล้วกด Create\n"
            "3. คัดลอก key ที่ขึ้นต้นด้วย sk-or-v1-... (เว็บจะโชว์เต็มครั้งเดียว)\n"
            "4. วางลงช่องด้านบน กด \"ทดสอบ key\" แล้วกด \"บันทึก\"\n"
            "\n"
            "หมายเหตุ\n"
            "  - key ถูกเก็บในไฟล์ " + ENV_FILE + "\n"
            "  - รูปแบบในไฟล์คือบรรทัดเดียว: " + ENV_KEY_NAME + "=sk-or-v1-xxxx\n"
            "  - อย่าแชร์ key ให้คนอื่น เพราะจะใช้เครดิตในบัญชีของคุณ"
        )

    def _toggle_show(self):
        self.entry.configure(show="" if self.show_var.get() else "*")

    def _paste(self):
        try:
            self.key_var.set(self.win.clipboard_get().strip())
            self.status_var.set("วางค่าจากคลิปบอร์ดแล้ว")
        except tk.TclError:
            self.status_var.set("คลิปบอร์ดว่าง")

    def _open_web(self):
        try:
            import webbrowser
            webbrowser.open(KEYS_PAGE_URL)
        except Exception:
            self.status_var.set(f"เปิดเว็บไม่ได้ — เข้าเองที่ {KEYS_PAGE_URL}")

    def test_key(self):
        key = self.key_var.get().strip()
        if not key:
            self.status_var.set("ยังไม่ได้ใส่ key")
            return
        self.status_var.set("กำลังตรวจสอบ key ...")
        self.win.update_idletasks()
        try:
            r = requests.get(KEY_INFO_URL, headers={"Authorization": f"Bearer {key}"},
                             timeout=30)
            if r.status_code == 200:
                d = (r.json() or {}).get("data") or {}
                label = d.get("label") or "(ไม่มีชื่อ)"
                usage = d.get("usage")
                limit = d.get("limit")
                remain = d.get("limit_remaining")
                parts = [f"key ใช้งานได้ — ชื่อ: {label}"]
                if isinstance(usage, (int, float)):
                    parts.append(f"ใช้ไปแล้ว ${usage:.4f}")
                if isinstance(remain, (int, float)):
                    parts.append(f"เครดิตคงเหลือ ${remain:.4f}")
                elif limit is None:
                    parts.append("ไม่จำกัดวงเงิน (ใช้ตามเครดิตในบัญชี)")
                self.status_var.set("  |  ".join(parts))
            elif r.status_code == 401:
                self.status_var.set("key ไม่ถูกต้องหรือถูกยกเลิกแล้ว (401)")
            else:
                self.status_var.set(f"ตรวจสอบไม่ผ่าน — HTTP {r.status_code}: {r.text[:120]}")
        except Exception as e:
            self.status_var.set(f"เชื่อมต่อไม่ได้: {type(e).__name__}: {e}")

    def save(self):
        key = self.key_var.get().strip()
        if not key:
            if not messagebox.askyesno("ล้างค่า key",
                                       "ช่องว่างอยู่ — ต้องการล้าง key ที่บันทึกไว้หรือไม่?",
                                       parent=self.win):
                return
        elif not key.startswith("sk-or-"):
            if not messagebox.askyesno(
                    "รูปแบบไม่เหมือน key ของ OpenRouter",
                    "key ของ OpenRouter ปกติขึ้นต้นด้วย sk-or-v1-\n"
                    "ต้องการบันทึกค่านี้ต่อไปหรือไม่?", parent=self.win):
                return
        try:
            write_env_key(key)
        except Exception as e:
            messagebox.showerror("บันทึกไม่สำเร็จ", str(e), parent=self.win)
            return

        globals()["API_KEY"] = key or None
        os.environ[ENV_KEY_NAME] = key
        self.current_var.set(mask_key(key))
        self.app.on_api_key_changed()
        messagebox.showinfo("บันทึกแล้ว",
                            f"บันทึก API key ลงไฟล์แล้ว:\n{ENV_FILE}", parent=self.win)
        self.close()

    def close(self):
        self.app.api_dialog = None
        self.win.grab_release()
        self.win.destroy()


# ---------------------------------------------------------------- dashboard
class CostDashboard:
    """หน้าต่างสรุปค่าใช้จ่าย: ยอดรวม / แยกตามโมเดล / กราฟรายวัน + กรองตามวันที่"""

    PRESETS = [
        ("วันนี้", 0),
        ("7 วัน", 6),
        ("30 วัน", 29),
        ("90 วัน", 89),
        ("ทั้งหมด", None),
    ]

    def __init__(self, app):
        self.app = app
        self.rows = []
        self.buckets = []
        self.win = tk.Toplevel(app.root)
        self.win.title("แดชบอร์ดค่าใช้จ่าย")
        self.win.geometry("1060x780")
        self.win.minsize(880, 620)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.start_var = tk.StringVar()
        self.end_var = tk.StringVar()
        self._build()
        self.apply_preset(None)          # เริ่มที่ "ทั้งหมด"

    # ------------------------------------------------------------ ui
    def _build(self):
        filt = ttk.LabelFrame(self.win, text="ช่วงวันที่", padding=8)
        filt.pack(fill="x", padx=10, pady=(10, 0))

        row = ttk.Frame(filt)
        row.pack(fill="x")
        ttk.Label(row, text="จาก:").pack(side="left")
        ttk.Entry(row, textvariable=self.start_var, width=12).pack(side="left", padx=(6, 10))
        ttk.Label(row, text="ถึง:").pack(side="left")
        ttk.Entry(row, textvariable=self.end_var, width=12).pack(side="left", padx=(6, 10))
        ttk.Label(row, text="(รูปแบบ YYYY-MM-DD)", foreground="#777").pack(side="left")

        ttk.Button(row, text="ส่งออก CSV", style="App.TButton",
                   command=self.export_csv).pack(side="right")
        ttk.Button(row, text="ใช้ตัวกรอง", style="App.TButton",
                   command=self.refresh).pack(side="right", padx=(0, 6))

        chips = ttk.Frame(filt)
        chips.pack(fill="x", pady=(8, 0))
        ttk.Label(chips, text="ทางลัด:").pack(side="left", padx=(0, 6))
        for label, days in self.PRESETS:
            ttk.Button(chips, text=label, style="App.TButton",
                       command=lambda d=days: self.apply_preset(d)).pack(side="left", padx=3)

        # ---- การ์ดสรุป
        self.cards_frame = ttk.Frame(self.win)
        self.cards_frame.pack(fill="x", padx=10, pady=10)
        self.cards = {}
        specs = [
            ("total", "ค่าใช้จ่ายรวม", "#2563eb"),
            ("images", "จำนวนภาพ", "#059669"),
            ("runs", "จำนวนครั้งที่สร้าง", "#7c3aed"),
            ("avg", "เฉลี่ยต่อภาพ", "#d97706"),
            ("top", "โมเดลที่ใช้เงินมากสุด", "#dc2626"),
        ]
        for i, (key, title, color) in enumerate(specs):
            card = tk.Frame(self.cards_frame, bg="#ffffff", highlightthickness=1,
                            highlightbackground="#d7dde5", padx=12, pady=10)
            card.grid(row=0, column=i, sticky="nsew", padx=4)
            self.cards_frame.columnconfigure(i, weight=1)
            tk.Frame(card, bg=color, height=4).pack(fill="x", pady=(0, 8))
            tk.Label(card, text=title, bg="#ffffff", fg="#64748b",
                     font=("Tahoma", 8)).pack(anchor="w")
            val = tk.Label(card, text="-", bg="#ffffff", fg=color,
                           font=("Tahoma", 15, "bold"))
            val.pack(anchor="w")
            sub = tk.Label(card, text="", bg="#ffffff", fg="#94a3b8", font=("Tahoma", 8))
            sub.pack(anchor="w")
            self.cards[key] = (val, sub)

        # ---- กราฟรายวัน
        chart_box = ttk.LabelFrame(self.win, text="ค่าใช้จ่ายตามช่วงเวลา", padding=6)
        chart_box.pack(fill="x", padx=10)
        self.canvas = tk.Canvas(chart_box, height=230, bg="#ffffff",
                                highlightthickness=1, highlightbackground="#d7dde5")
        self.canvas.pack(fill="x")
        self.canvas.bind("<Configure>", lambda e: self._draw_chart())

        # ---- ตารางแยกตามโมเดล
        table_box = ttk.LabelFrame(self.win, text="แยกตามโมเดล", padding=6)
        table_box.pack(fill="both", expand=True, padx=10, pady=10)

        cols = ("model", "images", "runs", "total", "avg", "share")
        self.table = ttk.Treeview(table_box, columns=cols, show="headings", height=9)
        heads = [
            ("model", "โมเดล", 300, "w"),
            ("images", "ภาพ", 70, "e"),
            ("runs", "ครั้ง", 70, "e"),
            ("total", "ค่าใช้จ่ายรวม", 120, "e"),
            ("avg", "เฉลี่ย/ภาพ", 110, "e"),
            ("share", "สัดส่วน", 240, "w"),
        ]
        for key, text, width, anchor in heads:
            self.table.heading(key, text=text,
                               command=lambda k=key: self._sort_table(k))
            self.table.column(key, width=width, anchor=anchor,
                              stretch=(key in ("model", "share")))
        vsb = ttk.Scrollbar(table_box, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=vsb.set)
        self.table.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.table.tag_configure("total", background="#eef2ff",
                                 font=("Tahoma", 9, "bold"))

        self.note_var = tk.StringVar(value="")
        ttk.Label(self.win, textvariable=self.note_var, foreground="#64748b").pack(
            fill="x", padx=12, pady=(0, 8))

        self._sort_key = "total"
        self._sort_desc = True

    # --------------------------------------------------------- data
    def apply_preset(self, days):
        today = datetime.now().date()
        if days is None:
            dates = [d for d in (self._rec_date(r) for r in self.app.history) if d]
            start = min(dates) if dates else today
        else:
            start = today - timedelta(days=days)
        self.start_var.set(start.isoformat())
        self.end_var.set(today.isoformat())
        self.refresh()

    @staticmethod
    def _rec_date(rec):
        try:
            return datetime.strptime((rec.get("time") or "")[:10], "%Y-%m-%d").date()
        except ValueError:
            return None

    def _range(self):
        def parse(var, fallback):
            txt = var.get().strip()
            if not txt:
                return fallback
            try:
                return datetime.strptime(txt, "%Y-%m-%d").date()
            except ValueError:
                raise ValueError(f"วันที่ '{txt}' ไม่ถูกรูปแบบ (ต้องเป็น YYYY-MM-DD)")
        today = datetime.now().date()
        start = parse(self.start_var, date(1970, 1, 1))
        end = parse(self.end_var, today)
        if start > end:
            start, end = end, start
            self.start_var.set(start.isoformat())
            self.end_var.set(end.isoformat())
        return start, end

    def refresh(self):
        try:
            start, end = self._range()
        except ValueError as e:
            messagebox.showwarning("ช่วงวันที่ไม่ถูกต้อง", str(e), parent=self.win)
            return

        self.rows = []
        for rec in self.app.history:
            d = self._rec_date(rec)
            if d is None or d < start or d > end:
                continue
            self.rows.append((d, rec))

        self._update_cards()
        self._update_table()
        self._bucketize()
        self._draw_chart()
        self.note_var.set(
            f"ช่วง {start.isoformat()} ถึง {end.isoformat()}"
            f"  |  {len(self.rows)} ภาพจากประวัติทั้งหมด {len(self.app.history)} ภาพ"
            "  |  ~ = ราคาประมาณจากราคาป้ายของโมเดล (API ไม่ได้ส่งค่าใช้จ่ายจริงมา)")

    def _by_model(self):
        agg = {}
        for _, rec in self.rows:
            mid = rec.get("model") or "(ไม่ทราบ)"
            a = agg.setdefault(mid, {"images": 0, "cost": 0.0, "runs": set()})
            a["images"] += 1
            a["cost"] += rec_cost(rec)
            a["runs"].add(str(rec.get("id", "")).rsplit("-", 1)[0])
        return agg

    def _update_cards(self):
        total = sum(rec_cost(r) for _, r in self.rows)
        images = len(self.rows)
        runs = len({str(r.get("id", "")).rsplit("-", 1)[0] for _, r in self.rows})
        avg = total / images if images else 0.0
        agg = self._by_model()
        top = max(agg.items(), key=lambda kv: kv[1]["cost"], default=None)

        self.cards["total"][0].configure(text=fmt_cost(total, dash="$0"))
        self.cards["total"][1].configure(
            text=f"{len(agg)} โมเดล" if agg else "ไม่มีข้อมูล")
        self.cards["images"][0].configure(text=str(images))
        self.cards["images"][1].configure(text=f"{runs} คำสั่ง")
        self.cards["runs"][0].configure(text=str(runs))
        self.cards["runs"][1].configure(
            text=f"เฉลี่ย {images / runs:.1f} ภาพ/ครั้ง" if runs else "")
        self.cards["avg"][0].configure(text=fmt_cost(avg, dash="$0"))
        self.cards["avg"][1].configure(text="ต่อ 1 ภาพ")
        if top:
            self.cards["top"][0].configure(text=top[0].split("/")[-1][:22],
                                           font=("Tahoma", 11, "bold"))
            share = (top[1]["cost"] / total * 100) if total else 0
            self.cards["top"][1].configure(
                text=f"{fmt_cost(top[1]['cost'], dash='$0')} ({share:.0f}%)")
        else:
            self.cards["top"][0].configure(text="-", font=("Tahoma", 15, "bold"))
            self.cards["top"][1].configure(text="")

    def _sort_table(self, key):
        if self._sort_key == key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key, self._sort_desc = key, True
        self._update_table()

    def _update_table(self):
        self.table.delete(*self.table.get_children())
        agg = self._by_model()
        total = sum(a["cost"] for a in agg.values())

        def sort_value(item):
            mid, a = item
            return {
                "model": mid.lower(),
                "images": a["images"],
                "runs": len(a["runs"]),
                "total": a["cost"],
                "avg": a["cost"] / a["images"] if a["images"] else 0,
                "share": a["cost"],
            }.get(self._sort_key, a["cost"])

        items = sorted(agg.items(), key=sort_value, reverse=self._sort_desc)
        for mid, a in items:
            pct = (a["cost"] / total * 100) if total else 0
            bar = "█" * max(1, int(round(pct / 4))) if pct > 0 else ""
            self.table.insert("", "end", values=(
                mid,
                a["images"],
                len(a["runs"]),
                fmt_cost(a["cost"], dash="$0"),
                fmt_cost(a["cost"] / a["images"] if a["images"] else 0, dash="$0"),
                f"{bar} {pct:.1f}%",
            ))
        if items:
            self.table.insert("", "end", tags=("total",), values=(
                "รวมทั้งหมด",
                sum(a["images"] for a in agg.values()),
                sum(len(a["runs"]) for a in agg.values()),
                fmt_cost(total, dash="$0"),
                "",
                "100%",
            ))

    # -------------------------------------------------------- chart
    def _bucketize(self):
        try:
            start, end = self._range()
        except ValueError:
            return
        span = (end - start).days + 1
        if span <= 31:
            step, fmt = "day", "%d/%m"
        elif span <= 210:
            step, fmt = "week", "%d/%m"
        else:
            step, fmt = "month", "%m/%y"

        def key_of(d):
            if step == "day":
                return d
            if step == "week":
                return d - timedelta(days=d.weekday())
            return d.replace(day=1)

        totals = {}
        for d, rec in self.rows:
            totals[key_of(d)] = totals.get(key_of(d), 0.0) + rec_cost(rec)

        keys = []
        cur = key_of(start)
        guard = 0
        while cur <= end and guard < 400:
            keys.append(cur)
            guard += 1
            if step == "day":
                cur = cur + timedelta(days=1)
            elif step == "week":
                cur = cur + timedelta(days=7)
            else:
                cur = (cur.replace(day=28) + timedelta(days=5)).replace(day=1)

        self.buckets = [(k.strftime(fmt), totals.get(k, 0.0)) for k in keys]
        if len(self.buckets) > 60:
            self.buckets = self.buckets[-60:]

    def _draw_chart(self):
        c = self.canvas
        c.delete("all")
        w = c.winfo_width() or 900
        h = int(c["height"])
        left, right, top, bottom = 66, 14, 16, 34
        pw, ph = max(w - left - right, 60), max(h - top - bottom, 40)

        if not self.buckets or all(v <= 0 for _, v in self.buckets):
            c.create_text(w / 2, h / 2, text="ไม่มีค่าใช้จ่ายในช่วงที่เลือก",
                          fill="#94a3b8", font=("Tahoma", 10))
            return

        vmax = max(v for _, v in self.buckets)
        nice = vmax * 1.15 or 1

        for i in range(5):
            y = top + ph - ph * i / 4
            c.create_line(left, y, left + pw, y, fill="#eef2f7")
            c.create_text(left - 8, y, anchor="e", font=("Tahoma", 8), fill="#94a3b8",
                          text=fmt_cost(nice * i / 4, dash="$0"))

        n = len(self.buckets)
        slot = pw / n
        bw = max(3, min(46, slot * 0.68))
        show_labels = n <= 16
        step_lbl = max(1, n // 12)

        for i, (label, value) in enumerate(self.buckets):
            cx = left + slot * (i + 0.5)
            bh = (value / nice) * ph if nice else 0
            y0, y1 = top + ph - bh, top + ph
            if value > 0:
                c.create_rectangle(cx - bw / 2, y0, cx + bw / 2, y1,
                                   fill="#2563eb", outline="")
                if show_labels:
                    c.create_text(cx, y0 - 8, text=fmt_cost(value, dash=""),
                                  font=("Tahoma", 8), fill="#1e293b")
            if i % step_lbl == 0:
                c.create_text(cx, top + ph + 14, text=label,
                              font=("Tahoma", 8), fill="#64748b")

        c.create_line(left, top + ph, left + pw, top + ph, fill="#cbd5e1")

    # -------------------------------------------------------- export
    def export_csv(self):
        if not self.rows:
            messagebox.showinfo("ไม่มีข้อมูล", "ไม่มีรายการในช่วงที่เลือก",
                                parent=self.win)
            return
        path = filedialog.asksaveasfilename(
            parent=self.win,
            defaultextension=".csv",
            initialfile=f"cost_{self.start_var.get()}_{self.end_var.get()}.csv",
            filetypes=[("CSV", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(["time", "model", "cost_usd", "estimated",
                                 "width", "height", "params", "prompt", "file"])
                for _, rec in sorted(self.rows, key=lambda x: x[1].get("time", "")):
                    writer.writerow([
                        rec.get("time", ""),
                        rec.get("model", ""),
                        f"{rec_cost(rec):.6f}",
                        "yes" if rec.get("cost_estimated") else "no",
                        rec.get("width", ""),
                        rec.get("height", ""),
                        json.dumps(rec.get("params") or {}, ensure_ascii=False),
                        " ".join((rec.get("prompt") or "").split()),
                        rec.get("file", ""),
                    ])
            self.app._set_status(f"ส่งออก CSV แล้ว: {path}")
            messagebox.showinfo("ส่งออกสำเร็จ", path, parent=self.win)
        except Exception as e:
            messagebox.showerror("ส่งออกไม่สำเร็จ", str(e), parent=self.win)

    def close(self):
        self.app.dashboard = None
        self.win.destroy()


def main():
    # ยังติดตั้งแพ็กเกจไม่ครบ -> แจ้งเป็นหน้าต่างข้อความที่คัดลอกคำสั่งได้ แล้วจบการทำงาน
    if MISSING_PACKAGES:
        show_missing_packages_dialog(MISSING_PACKAGES)
        return 1

    root = tk.Tk()
    try:
        ttk.Style().theme_use("clam")
    except tk.TclError:
        pass
    app = ImageGenApp(root)
    if not API_KEY:
        root.after(400, app.open_api_key_dialog)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
