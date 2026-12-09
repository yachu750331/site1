"""
個股強弱更新工具（視窗版）。雙擊「更新個股強弱.bat」開啟。

按鈕：
- 編輯清單：用 Excel／預設程式開啟 watchlist.csv
- 更新資料：抓 Tiingo、計算、寫入 strength/data/
- 開啟頁面：用瀏覽器開 site1/index.html（個股強弱分頁）
"""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

import build_strength as bs


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("個股強弱趨勢 · 資料更新")
        self.geometry("640x460")
        self.minsize(520, 360)
        self.q: queue.Queue = queue.Queue()
        self.running = False

        pad = {"padx": 12, "pady": 6}

        # API 金鑰
        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        ttk.Label(top, text="Tiingo API 金鑰").pack(side="left")
        self.key_var = tk.StringVar(value=bs.load_api_key())
        self.key_entry = ttk.Entry(top, textvariable=self.key_var, show="•", width=40)
        self.key_entry.pack(side="left", padx=8, fill="x", expand=True)
        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="顯示", variable=self.show_var,
                        command=lambda: self.key_entry.config(show="" if self.show_var.get() else "•")
                        ).pack(side="left")

        # 按鈕列
        btns = ttk.Frame(self)
        btns.pack(fill="x", **pad)
        self.run_btn = ttk.Button(btns, text="更新資料", command=self.start)
        self.run_btn.pack(side="left")
        ttk.Button(btns, text="編輯清單", command=self.open_watchlist).pack(side="left", padx=8)
        ttk.Button(btns, text="開啟頁面", command=self.open_page).pack(side="left")

        self.pbar = ttk.Progressbar(self, mode="determinate")
        self.pbar.pack(fill="x", **pad)

        # 紀錄
        self.log_box = tk.Text(self, height=16, wrap="word", font=("Consolas", 10))
        self.log_box.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.log(f"清單檔：{bs.WATCHLIST}")
        self.log(f"輸出到：{bs.OUT_DIR}")
        if not self.key_var.get():
            self.log("尚未設定金鑰：到 tiingo.com 登入後在 Account → API 複製，貼到上方欄位")

        self.after(100, self.poll)

    # ── 執行緒間訊息 ──
    def log(self, msg: str):
        self.log_box.insert("end", msg + "\n")
        self.log_box.see("end")

    def poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.log(val)
                elif kind == "progress":
                    i, n = val
                    self.pbar.config(maximum=n, value=i)
                elif kind == "done":
                    self.finish(val)
        except queue.Empty:
            pass
        self.after(100, self.poll)

    # ── 動作 ──
    def start(self):
        if self.running:
            return
        key = self.key_var.get().strip()
        if not key:
            messagebox.showwarning("缺少金鑰", "請先填入 Tiingo API 金鑰")
            return
        bs.save_api_key(key)
        self.running = True
        self.run_btn.config(state="disabled", text="更新中…")
        self.pbar.config(value=0)
        self.log("─" * 40)

        def work():
            try:
                bs.run(key,
                       log=lambda m: self.q.put(("log", m)),
                       progress=lambda i, n: self.q.put(("progress", (i, n))))
                self.q.put(("done", None))
            except Exception as e:
                self.q.put(("done", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def finish(self, err):
        self.running = False
        self.run_btn.config(state="normal", text="更新資料")
        if err:
            self.log(f"✗ 失敗：{err}")
            messagebox.showerror("更新失敗", err)
        else:
            if messagebox.askyesno("完成", "資料已更新，要開啟頁面嗎？"):
                self.open_page()

    def open_watchlist(self):
        try:
            os.startfile(bs.WATCHLIST)  # Windows
        except AttributeError:
            webbrowser.open(bs.WATCHLIST.as_uri())

    def open_page(self):
        page = bs.SITE_DIR / "strength" / "index.html"
        webbrowser.open(page.as_uri())


if __name__ == "__main__":
    App().mainloop()
