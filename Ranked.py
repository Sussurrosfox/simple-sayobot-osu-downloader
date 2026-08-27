# -*- coding: utf-8 -*-
"""
Ranked地图下载器 (复刻版)
复刻自 SayoMapsDownloader b3.1（小夜 Ranked 图下载器）

功能：
  1. 从 sayobot API 拉取指定日期起 ranked 的铺面列表
  2. 按 beatmapset_id 去重，跳过 download_unavailable 的图
  3. 下载 .osz 到本程序所在目录下的 Songs\\ 文件夹

与原版的差异：
  - 旧直连路径 dl.sayobot.cn/beatmaps/{年}/{月日}/{文件名} 已失效(404)，
    改用现行接口 dl.sayobot.cn/beatmaps/download/sets/{set_id}
  - GUI 用 tkinter 实现（原版为 OpenGL/GLFW）
"""
import json
import os
import queue
import re
import ssl
import sys
import threading
import urllib.request
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import tkinter as tk
from tkinter import ttk, messagebox

API_LIST = "https://api.sayobot.cn/ppy/get_beatmaps?since=%s&m=%d"
API_DL = "https://dl.sayobot.cn/beatmaps/download/sets/%d"
UA = "SayoMapsDownloader-replica/1.0"
REFERER = "https://osu.sayobot.cn/SayoMapsDownloader.exe"

MODES = [("全部模式", None), ("osu! (std)", 0), ("taiko", 1), ("catch (fruits)", 2), ("mania", 3)]

BASE_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
SONGS_DIR = os.path.join(BASE_DIR, "Songs")

_ssl_ctx = ssl.create_default_context()


def http_get(url, referer=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    if referer:
        req.add_header("Referer", REFERER)
    return urllib.request.urlopen(req, timeout=60, context=_ssl_ctx)


def fetch_ranked_sets(since: str, mode, log, stop_flag=None):
    """拉取 since 日期起 ranked 的图，按 set_id 去重。返回 [(sid, artist, title), ...]

    API 每页最多返回 500 条难度记录，需按 approved_date 翻页直到不足一页。
    多模式时并行请求（每个 API 请求服务端延迟约 2s）"""
    mode_list = [0, 1, 2, 3] if mode is None else [mode]

    def fetch_page(m, cursor):
        url = API_LIST % (urllib.parse.quote(cursor), m)
        last = None
        for i in range(3):
            try:
                with http_get(url) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except Exception as e:
                last = e
                log(f"[API] m={m} 第{i+1}次请求失败({e})，重试中...")
        raise last

    def fetch_mode(m):
        cursor = since
        rows_all = []
        page = 0
        while True:
            if stop_flag is not None and stop_flag.is_set():
                break
            page += 1
            log(f"[API] m={m} 第{page}页 since={cursor}")
            rows = fetch_page(m, cursor)
            log(f"[API] m={m} 第{page}页返回 {len(rows)} 条")
            rows_all.extend(rows)
            if len(rows) < 500:
                break  # 已到最后一页
            cursor = rows[-1]["approved_date"]  # 以本页最后一条的时间继续翻页
        return rows_all

    seen = {}
    with ThreadPoolExecutor(max_workers=len(mode_list)) as ex:
        for rows in ex.map(fetch_mode, mode_list):
            for row in rows:
                if str(row.get("download_unavailable", "0")) == "1":
                    continue
                try:
                    sid = int(row["beatmapset_id"])
                except (KeyError, ValueError):
                    continue
                if sid not in seen:
                    seen[sid] = (row.get("artist", ""), row.get("title", ""))
    return sorted(seen.items())


def download_set(sid, artist, title, log):
    """下载一个谱面集的 .osz 到 Songs\\，已存在则跳过。失败重试 5 次（镜像站高并发可能 503）。"""
    import time
    last = None
    for attempt in range(1, 6):
        try:
            return _download_set_once(sid, artist, title, log)
        except Exception as e:
            last = e
            wait = attempt * 3
            if attempt < 5:
                log(f"[重试] {sid} 第{attempt}次失败({e})，{wait}s 后重试")
                time.sleep(wait)
    raise last


def _download_set_once(sid, artist, title, log):
    os.makedirs(SONGS_DIR, exist_ok=True)
    # 已存在同名 setid 开头的文件则跳过
    prefix = f"{sid} "
    for f in os.listdir(SONGS_DIR):
        if f.startswith(prefix) and f.endswith(".osz"):
            log(f"[跳过] {sid} 已存在: {f}")
            return False
    url = API_DL % sid
    with http_get(url, referer=True) as resp:
        # 从最终 URL 的 filename 参数或 Content-Disposition 取文件名
        cd = resp.headers.get("Content-Disposition", "")
        fname = None
        m_ = re.search(r"filename\*=utf-8''([^;]+)", cd, re.I)
        if m_:
            fname = urllib.parse.unquote(m_.group(1))
        elif "filename=" in cd:
            fname = cd.split("filename=")[-1].split(";")[0].strip().strip('"')
        if not fname:
            q = urllib.parse.urlparse(resp.geturl()).query
            qs = urllib.parse.parse_qs(q)
            if "filename" in qs:
                fname = qs["filename"][0]
        if not fname:
            fname = f"{sid} {artist} - {title}.osz"
        if not fname.endswith(".osz"):
            fname += ".osz"
        # 清理非法字符
        fname = "".join(c for c in fname if c not in '\\/:*?"<>|')
        data = resp.read()
    if not data.startswith(b"PK"):
        log(f"[失败] {sid} 返回的不是osz(可能404)，已跳过")
        return False
    path = os.path.join(SONGS_DIR, fname)
    with open(path, "wb") as f:
        f.write(data)
    log(f"[完成] {fname} ({len(data)/1048576:.1f} MB)")
    return True


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Ranked地图下载器 (复刻自 SayoMapsDownloader b3.1)")
        self.geometry("640x440")
        self.worker = None
        self.stop_flag = threading.Event()
        self.q = queue.Queue()

        top = ttk.Frame(self, padding=8)
        top.pack(fill=tk.X)

        ttk.Label(top, text="起始日期:").grid(row=0, column=0, sticky=tk.W)
        self.since_var = tk.StringVar(value=(date.today() - timedelta(days=3)).isoformat())
        ttk.Entry(top, textvariable=self.since_var, width=12).grid(row=0, column=1, sticky=tk.W, padx=4)

        ttk.Label(top, text="模式:").grid(row=0, column=2, sticky=tk.W, padx=(12, 0))
        self.mode_var = tk.StringVar(value=MODES[0][0])
        ttk.Combobox(top, textvariable=self.mode_var, state="readonly",
                     values=[m[0] for m in MODES], width=14).grid(row=0, column=3, sticky=tk.W, padx=4)

        ttk.Label(top, text="最多下载:").grid(row=0, column=4, sticky=tk.W, padx=(12, 0))
        self.limit_var = tk.StringVar(value="0")
        ttk.Entry(top, textvariable=self.limit_var, width=6).grid(row=0, column=5, sticky=tk.W, padx=4)
        ttk.Label(top, text="(0=不限)").grid(row=0, column=6, sticky=tk.W)

        ttk.Label(top, text="并发数:").grid(row=0, column=7, sticky=tk.W, padx=(12, 0))
        self.workers_var = tk.StringVar(value="4")
        ttk.Entry(top, textvariable=self.workers_var, width=4).grid(row=0, column=8, sticky=tk.W, padx=4)
        ttk.Label(top, text="(推荐4-6)").grid(row=0, column=9, sticky=tk.W)

        self.start_btn = ttk.Button(top, text="开始下载", command=self.start)
        self.start_btn.grid(row=1, column=0, pady=8, sticky=tk.W)
        self.stop_btn = ttk.Button(top, text="停止", command=self.stop, state=tk.DISABLED)
        self.stop_btn.grid(row=1, column=1, pady=8, sticky=tk.W, padx=4)
        ttk.Label(top, text=f"保存到: {SONGS_DIR}").grid(row=1, column=2, columnspan=5, sticky=tk.W, padx=8)

        self.progress = ttk.Progressbar(self, mode="determinate")
        self.progress.pack(fill=tk.X, padx=8)

        self.log_box = tk.Text(self, height=18, state=tk.DISABLED, wrap=tk.NONE)
        sb = ttk.Scrollbar(self, command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=sb.set)
        self.log_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 0), pady=8)
        sb.pack(side=tk.RIGHT, fill=tk.Y, pady=8, padx=(0, 8))

        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def log(self, msg):
        self.q.put(("log", msg))

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.log_box.configure(state=tk.NORMAL)
                    self.log_box.insert(tk.END, val + "\n")
                    self.log_box.see(tk.END)
                    self.log_box.configure(state=tk.DISABLED)
                elif kind == "progress":
                    self.progress["value"] = val
                elif kind == "done":
                    self.start_btn.configure(state=tk.NORMAL)
                    self.stop_btn.configure(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def start(self):
        since = self.since_var.get().strip()
        try:
            date.fromisoformat(since)
        except ValueError:
            messagebox.showerror("错误", "日期格式应为 YYYY-MM-DD")
            return
        try:
            limit = int(self.limit_var.get())
        except ValueError:
            limit = 0
        try:
            workers = max(1, min(8, int(self.workers_var.get())))
        except ValueError:
            workers = 4
        mode_name = self.mode_var.get()
        mode = dict(MODES)[mode_name]
        self.stop_flag.clear()
        self.start_btn.configure(state=tk.DISABLED)
        self.stop_btn.configure(state=tk.NORMAL)
        self.progress["value"] = 0
        self.worker = threading.Thread(target=self._run, args=(since, mode, limit, workers), daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_flag.set()
        self.log("[*] 正在停止...")

    def _run(self, since, mode, limit, workers):
        try:
            sets = fetch_ranked_sets(since, mode, self.log, self.stop_flag)
            total = len(sets)
            if limit > 0:
                sets = sets[:limit]
            self.log(f"[*] 共 {total} 个图集，本次下载 {len(sets)} 个（并发 {workers}）")
            self.done_count = 0
            self.ok_count = 0
            lock = threading.Lock()

            def task(sid, artist, title):
                if self.stop_flag.is_set():
                    return
                self.log(f"[开始] {sid} {artist} - {title}")
                try:
                    got = download_set(sid, artist, title, self.log)
                except Exception as e:
                    got = False
                    self.log(f"[失败] {sid}: {e}")
                with lock:
                    if got:
                        self.ok_count += 1
                    self.done_count += 1
                    d, t = self.done_count, len(sets)
                self.q.put(("progress", d * 100 / max(1, t)))
                self.q.put(("log", f"[{d}/{t}] 已完成"))

            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(task, sid, a, t) for sid, (a, t) in sets]
                for f in as_completed(futs):
                    if self.stop_flag.is_set():
                        for x in futs:
                            x.cancel()
                        self.log("[*] 已停止")
                        break
            self.log(f"[*] 结束：新下载 {self.ok_count} 个")
        except Exception as e:
            self.log(f"[错误] {e}")
        finally:
            self.q.put(("progress", 100))
            self.q.put(("done", None))

    def _on_close(self):
        self.stop_flag.set()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
