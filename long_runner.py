import os
import json
import time
import re
import requests
import threading
import subprocess
from datetime import datetime
import pytz
from DrissionPage import ChromiumPage, ChromiumOptions

# =====================================================================
# CẤU HÌNH
# =====================================================================
TARGET_URL = "https://hanaminikata.com/tools/buydevice_ugphone"
WEBHOOK_URL = os.environ.get('DISCORD_WEBHOOK_URL')
ROLE_PING_ID = os.environ.get('ROLE_PING_ID')

OWNER_ID = os.environ.get('OWNER_ID', '1160199218313564210')
OWNER_PING_FAIL_THRESHOLD = 2      # lỗi nghiêm trọng >= 2p mới ping
OWNER_PING_DELETE_S = 300          # ping sống đúng 5 phút rồi xóa
OWNER_PING_RESEND_MIN = 30         # cooldown 30p giữa 2 ping (persist qua job)

# 🆕 Ảnh thumbnail bên phải embed. PHẢI là raw URL (blob URL là trang HTML, Discord không đọc).
# Dùng bản JPG 2.73MB: proxy ảnh embed Discord giới hạn ~8MB, bản PNG 20.93MB sẽ không render.
# Nếu sau này thay ảnh mới cùng tên file, thêm ?v=2 vào cuối URL để phá cache Discord.
EMBED_THUMB_URL = "https://raw.githubusercontent.com/aminaraaozora/Status-Trial-UGPhone/main/images/UGPhone_Recovery.jpg"

DURATION_MINUTES = 345
PING_AUTO_DELETE = 300
WAIT_AFTER_GOTO_S = 12
UI_MARKER_TEXT = "Tạo máy UGPhone"

REFRESH_EVERY_MIN = 10
MAX_REAL_GOTO = 40
GOTO_UNK_RETRY = 3
GOTO_UNK_RETRY_WAIT_S = 8
MAX_RECOVERY_GOTO = 40

CF_STUCK_RESTART_MIN = 4
CF_GRACE_MIN = 2
MAX_CF_RESTART = 3
STARTUP_CF_MAX_RESTART = 1
CF_RESTART_COOLDOWN_S = 30
UNK_GIVEUP_MIN = 8
MAX_BROWSER_REOPEN = 3
REOPEN_COOLDOWN_S = 60

READ_FAIL_VIAS = ('incomplete', 'no-options')

DATA_DIR = "data"
DEBUG_DIR = os.path.join(DATA_DIR, "debug")
MSG_ID_FILE = os.path.join(DATA_DIR, "message_id.txt")
PREV_STATE_FILE = os.path.join(DATA_DIR, "prev_state.json")
OWNER_PING_STATE_FILE = os.path.join(DATA_DIR, "owner_ping_state.json")
DEBUG_SHOT = os.path.join(DEBUG_DIR, "last_error.png")

# MỖI flag = 2 ký tự regional-indicator (U+1F1E6..U+1F1FF). ĐỪNG để cụt.
REGIONS = {
    'SG': {'name': 'Singapore', 'flag': '🇸🇬'},
    'HK': {'name': 'Hong Kong',  'flag': '🇭🇰'},
    'JP': {'name': 'Japan',       'flag': '🇯🇵'},
    'DE': {'name': 'Germany',     'flag': '🇩🇪'},
    'US': {'name': 'America',     'flag': '🇺🇸'},
}

tz_vn = pytz.timezone('Asia/Ho_Chi_Minh')
def get_time_24h():
    return datetime.now(tz_vn).strftime("%H:%M ngày %d/%m/%Y")

def ensure_dirs():
    for d in (DATA_DIR, DEBUG_DIR):
        if not os.path.exists(d):
            os.makedirs(d)

# =====================================================================
# push ảnh debug NGAY khi chụp (throttle 60s)
# =====================================================================
_last_debug_push_ts = [0.0]
def push_debug_shot():
    now = time.time()
    if now - _last_debug_push_ts[0] < 60:
        return
    _last_debug_push_ts[0] = now
    try:
        subprocess.run(["git", "add", "data/debug/last_error.png"], check=False, timeout=30)
        r = subprocess.run(["git", "diff", "--cached", "--quiet"], check=False)
        if r.returncode == 0:
            return
        c = subprocess.run(
            ["git", "-c", "user.name=github-actions[bot]",
                     "-c", "user.email=github-actions[bot]@users.noreply.github.com",
                     "commit", "-m", "debug: last_error.png [skip ci]"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False, timeout=30)
        if c.returncode != 0:
            print(f"⚠️ commit debug FAIL (returncode {c.returncode}): {c.stderr.strip()[:120]}")
            return
        p = subprocess.run(["git", "push"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", check=False, timeout=60)
        if p.returncode != 0:
            print(f"⚠️ push debug FAIL (returncode {p.returncode}): {p.stderr.strip()[:120]}")
        else:
            print("📤 Đã push ảnh debug lên repo (soi ngay được, không đợi job chết)")
    except Exception as e:
        print(f"⚠️ push debug lỗi (bỏ qua, còn commit cuối job): {e}")

def snap_and_push(browser):
    browser.screenshot_debug()
    push_debug_shot()

# =====================================================================
# PHÂN LOẠI (CHỈ DOM live; không login/token)
# =====================================================================
def has_real_ui(html):
    return bool(html) and (UI_MARKER_TEXT.lower() in html.lower())

def is_server_error(html):
    if not html:
        return False
    low = html.lower()
    return any(m in low for m in (
        'error code 520', 'returning an unknown error',
        'error 521', 'error 522', 'error 523',
        'bad gateway', 'service temporarily unavailable',
        'gateway time-out', 'gateway timeout', 'origin error'))

def is_cf_verifying(html):
    if not html:
        return False
    low = html.lower()
    return any(m in low for m in (
        'verifying you are human', 'this may take a few seconds',
        'checking your browser', 'just a moment',
        'performing security verification',
        'this website uses a security service',
        'verifies you are not a bot',
        'protect against malicious bots',
    ))

def classify(html):
    if has_real_ui(html):
        return 'GREEN'
    if is_server_error(html):
        return 'SRV'
    if is_cf_verifying(html):
        return 'CF'
    return 'UNK'

def error_summary_reason(mode, via):
    if mode == 'SRV':
        return ("Không cập nhật được trạng thái máy",
                "Máy chủ Hanami đang nghỉ (lỗi 520/5xx). Đây KHÔNG phải lỗi bot — "
                "bot sẽ tự tiếp tục khi server sống lại.")
    if mode == 'CF':
        return ("Không cập nhật được trạng thái máy",
                "Cloudflare đang yêu cầu xác minh con người và chưa nhả.")
    if mode == 'UNK':
        return ("Không cập nhật được trạng thái máy",
                "Trang bị đá về Dashboard gốc (anti-console/idle redirect), bot đã thử "
                "ép về buydevice nhưng chưa về được.")
    if via == 'incomplete':
        return ("Thiếu dữ liệu một vài khu vực",
                "Bot đọc được ô chọn nhưng thiếu chấm màu của một/vài khu vực.")
    if via == 'no-options':
        return ("Không đọc được danh sách khu vực",
                "Bot thấy giao diện nhưng không parse ra đủ 5 khu vực.")
    return ("Không lấy được dữ liệu",
            f"Bot chưa xác định được nguyên nhân (mode={mode}, via={via}).")

# =====================================================================
# PARSE
# =====================================================================
def _stock_of_text(t):
    low = t.lower()
    if 'có máy' in low or 'đang còn máy' in low: return True
    if 'hết máy' in low: return False
    if '🟢' in t: return True
    if any(k in t for k in ['🔴', '🟥', '🟠', '⚪']): return False
    return None

def parse_regions_from_text(text):
    chunks = []
    for pattern in [
        r'<option[^>]*>(.*?)</option>',
        r'<li[^>]*>(.*?)</li>',
        r'<div[^>]*class="[^"]*(?:option|item|region|status|server|country)[^"]*"[^>]*>(.*?)</div>',
    ]:
        for m in re.findall(pattern, text or '', re.S | re.I):
            chunks.append(m)
    if not chunks:
        chunks = [text or '']
    regions = {}
    for code, info in REGIONS.items():
        val = None
        for ch in chunks:
            plain = re.sub(r'<[^>]+>', ' ', ch)
            if info['name'].lower() in plain.lower():
                v = _stock_of_text(plain)
                if v is not None:
                    val = v
                    break
        regions[code] = val
    return regions

def regions_complete(regions):
    return regions is not None and all(v is not None for v in regions.values())

# =====================================================================
# BROWSER WRAPPER (DrissionPage / Chrome-CDP) — config đã SOAK-CLEAN
# =====================================================================
class ChromeCDPBrowser:
    def __init__(self):
        opt = ChromiumOptions()
        opt.set_argument('--no-sandbox')
        opt.set_argument('--disable-dev-shm-usage')
        opt.set_argument('--disable-gpu')
        opt.set_argument('--lang=vi-VN')
        self.page = ChromiumPage(opt)
        self.name = "DrissionPage-ChromeCDP"
        print(f"✅ Browser {self.name} đã khởi động (headed + CDP, Windows desktop thật)")

    def real_goto(self, url):
        try:
            self.page.get(url)
            self.page.wait(WAIT_AFTER_GOTO_S)
            return True
        except Exception as e:
            print(f"❌ real_goto lỗi: {e}")
            return False

    def peek_html(self):
        try:
            return self.page.html or ""
        except Exception as e:
            print(f"⚠️ peek_html lỗi (coi như mềm): {e}")
            return ""

    def wait(self, seconds):
        try:
            self.page.wait(seconds)
        except Exception:
            time.sleep(seconds)

    def parse_data(self):
        html = self.peek_html()
        if not html:
            return None, 'no-options'
        parsed = parse_regions_from_text(html)
        if regions_complete(parsed):
            return parsed, 'DOM'
        if has_real_ui(html):
            return None, 'incomplete'
        return None, 'no-options'

    def click_turnstile(self):
        sels = [
            'css:iframe[src*="challenges.cloudflare.com"]',
            'css:iframe[title*="Cloudflare"]',
            'css:#cf-turnstile iframe',
            'text:Verify you are human',
        ]
        for sel in sels:
            try:
                el = self.page.ele(sel, timeout=2)
                if el:
                    el.click()
                    print(f"🖱️ Đã click widget ({sel})")
                    self.page.wait(6)
                    return True
            except Exception:
                continue
        print("ℹ️ Không click được widget (managed-auto, chờ tự nhả) -> vô hại")
        return False

    def screenshot_debug(self):
        try:
            ensure_dirs()
            self.page.get_screenshot(path=DEBUG_SHOT)
            print(f"📸 Đã chụp debug -> {DEBUG_SHOT}")
        except Exception as e:
            print(f"⚠️ Chụp debug thất bại: {e}")

    def is_really_alive(self):
        try:
            _ = self.page.title
            return True
        except Exception:
            return False

    def close(self):
        try: self.page.quit()
        except Exception: pass

def open_browser():
    try:
        b = ChromeCDPBrowser()
        if not b.real_goto(TARGET_URL):
            b.close()
            return None
        return b
    except Exception as e:
        print(f"❌ Mở browser lỗi: {e}")
        return None

# =====================================================================
# RECOVERY UNK -> ép về buydevice
# =====================================================================
def try_recover(browser, counters):
    if counters['unk_recovery_done'] or counters['recovery_goto_used'] >= MAX_RECOVERY_GOTO:
        return False, None, None
    counters['unk_recovery_done'] = True
    counters['recovery_goto_used'] += 1
    print(f"↩️ UNK (bị đá về Dashboard) -> recovery goto ép về buydevice "
          f"(lần {counters['recovery_goto_used']}/{MAX_RECOVERY_GOTO})...")
    ok = browser.real_goto(TARGET_URL)
    if not ok:
        print("↩️ Recovery goto lỗi -> không cure được, chuyển UNK dai dẳng.")
        return False, None, None
    peek = browser.peek_html()
    if classify(peek) == 'GREEN':
        regions, via = browser.parse_data()
        if regions is not None:
            print("↩️ Recovery THÀNH CÔNG -> GREEN. Bot tự fix redirect, KHÔNG ping chủ.")
            return True, regions, via
    print("↩️ Recovery goto VẪN không GREEN -> không phải redirect lạc trang "
          "(hoặc anti-console kick cả goto), chuyển UNK dai dẳng.")
    return False, None, None

# =====================================================================
# OWNER PING v6.0 — sống 5p rồi xóa, cooldown 30p PERSIST qua job.
#   Chuỗi bảo đảm KHÔNG MỒ CÔI:
#   (1) persist ID+hạn xóa NGAY khi post (không đợi cuối vòng/break)
#   (2) flush mỗi phút + job sau load pending -> xóa bù tin quá hạn
#   (3) BÓ TAY: ping -> chờ đủ 5p -> XÓA -> job MỚI dừng (finally honor_wait)
# =====================================================================
def load_ping_state():
    try:
        d = json.load(open(OWNER_PING_STATE_FILE, encoding="utf-8"))
        return {"last_ping_ts": float(d.get("last_ping_ts") or 0),
                "pending": [p for p in d.get("pending", []) if p.get("id")]}
    except Exception:
        return {"last_ping_ts": 0.0, "pending": []}

def save_ping_state(ps):
    ensure_dirs()
    open(OWNER_PING_STATE_FILE, "w", encoding="utf-8").write(json.dumps(ps))

def flush_owner_pings(ps, honor_wait=False):
    """Xóa ping đến hạn. honor_wait=True (finally): CHỜ nốt hạn 5p rồi xóa,
    job chỉ dừng SAU khi tin cầu cứu đã bị xóa."""
    if not ps["pending"]:
        return
    keep = []
    for p in ps["pending"]:
        delay = p.get("delete_at", 0) - time.time()
        if honor_wait and delay > 0:
            print(f"⏳ Chờ {int(delay)}s còn lại của hạn 5p trước khi xóa ping rồi mới dừng job...")
            time.sleep(min(delay, OWNER_PING_DELETE_S))
        if not WEBHOOK_URL:
            continue
        try:
            r = requests.delete(f"{WEBHOOK_URL}/messages/{p['id']}", timeout=15)
            if r.status_code in (200, 204, 404):
                print(f"🧹 Đã xóa ping chủ (msg={p['id']})")
                continue
            if r.status_code in (401, 403):
                print(f"⚠️ Webhook hết quyền ({r.status_code}) -> bỏ ping {p['id']}, không retry vô hạn")
                continue
            print(f"⚠️ Xóa ping fail HTTP {r.status_code} -> giữ để retry")
        except Exception as e:
            print(f"⚠️ Xóa ping lỗi: {e} -> giữ để retry")
        keep.append(p)
    ps["pending"] = keep
    save_ping_state(ps)

def maybe_owner_ping(ps, fail_streak):
    if fail_streak < OWNER_PING_FAIL_THRESHOLD:
        return
    now = time.time()
    if now - ps["last_ping_ts"] < OWNER_PING_RESEND_MIN * 60:
        return   # cooldown 30p persist -> tối đa 2 ping/giờ, không bao giờ 99+
    content = (f"<@{OWNER_ID}> ⚠️ Bot đang bị lỗi rồi kìa, mau mau fix lỗi nhanh "
               f"để cho các ae biết server máy nào còn ‼️")
    if not WEBHOOK_URL:
        print("📣 (khong webhook) OWNER PING skipped")
        return
    try:
        r = requests.post(f"{WEBHOOK_URL}?wait=true", json={"content": content}, timeout=15)
        if r.status_code == 200:
            pid = r.json().get("id")
            if pid:
                ps["last_ping_ts"] = now
                ps["pending"].append({"id": pid, "delete_at": now + OWNER_PING_DELETE_S})
                save_ping_state(ps)   # persist NGAY — break/job chết không mất ID
                print(f"📣 Ping chủ (msg={pid}), tự xóa sau {OWNER_PING_DELETE_S}s")
    except Exception as e:
        print(f"⚠️ Ping chủ lỗi: {e}")

# =====================================================================
# DISCORD & STATE
# =====================================================================
def load_state():
    msg_id, prev_state = None, {}
    if os.path.exists(MSG_ID_FILE):
        msg_id = open(MSG_ID_FILE, encoding="utf-8").read().strip()
    if os.path.exists(PREV_STATE_FILE):
        try: prev_state = json.load(open(PREV_STATE_FILE, encoding="utf-8"))
        except Exception: pass
    return msg_id, prev_state

def save_state(msg_id, regions):
    ensure_dirs()
    open(MSG_ID_FILE, 'w', encoding="utf-8").write(str(msg_id))
    json.dump(regions, open(PREV_STATE_FILE, 'w', encoding="utf-8"))

def delete_message_after(mid, delay):
    def _d():
        try: requests.delete(f"{WEBHOOK_URL}/messages/{mid}")
        except Exception: pass
    threading.Timer(delay, _d).start()

def build_embed(regions):
    color = 0x57f287 if any(regions.get(c) for c in REGIONS) else 0xed4245
    fields = [{"name": f"{i['flag']} {i['name']}",
               "value": "🟢 Còn máy" if regions.get(c) else "🔴 Hết máy",
               "inline": True} for c, i in REGIONS.items()]
    return {"title": "📱 Trạng thái UGPhone Trial", "color": color,
            "thumbnail": {"url": EMBED_THUMB_URL},   # 🆕 ảnh bên phải embed
            "fields": fields, "footer": {"text": f"Uptime: {get_time_24h()}"}}

def build_embed_error(summary, reason, fail_streak):
    desc = (f"🚨 **Đang gặp lỗi:** {summary}\n"
            f"🤔 **Lí do:** {reason}\n"
            f"🛠️ Chúng tôi sẽ tìm ra nguyên nhân và cố gắng sửa chữa lỗi đang gặp phải.")
    return {"title": "📱 Trạng thái UGPhone Trial", "color": 0xed4245,
            "thumbnail": {"url": EMBED_THUMB_URL},   # 🆕 cả embed lỗi cũng có ảnh
            "description": desc,
            "footer": {"text": f"Uptime: {get_time_24h()} | Fail liên tiếp: {fail_streak}p"}}

def push_embed(regions, msg_id=None):
    if not WEBHOOK_URL: return None
    payload = {"embeds": [build_embed(regions)]}
    if msg_id:
        try:
            r = requests.patch(f"{WEBHOOK_URL}/messages/{msg_id}", json=payload)
            if r.status_code == 200: return msg_id
        except Exception: pass
    try:
        r = requests.post(f"{WEBHOOK_URL}?wait=true", json=payload)
        if r.status_code == 200: return r.json().get("id")
    except Exception: pass
    return msg_id

def push_embed_error(summary, reason, fail_streak, msg_id=None):
    if not WEBHOOK_URL: return None
    payload = {"embeds": [build_embed_error(summary, reason, fail_streak)]}
    if msg_id:
        try:
            r = requests.patch(f"{WEBHOOK_URL}/messages/{msg_id}", json=payload)
            if r.status_code == 200: return msg_id
        except Exception: pass
    try:
        r = requests.post(f"{WEBHOOK_URL}?wait=true", json=payload)
        if r.status_code == 200: return r.json().get("id")
    except Exception: pass
    return msg_id

def check_and_ping(regions, prev_state):
    if not ROLE_PING_ID or not WEBHOOK_URL: return
    new_stock = [REGIONS[c]['name'] for c, v in regions.items() if v and not prev_state.get(c, False)]
    if new_stock:
        try:
            r = requests.post(f"{WEBHOOK_URL}?wait=true",
                              json={"content": f"<@&{ROLE_PING_ID}> 🟢 Server **{', '.join(new_stock)}** vừa có máy!"})
            if r.status_code == 200:
                pid = r.json().get("id")
                if pid: delete_message_after(pid, PING_AUTO_DELETE)
        except Exception: pass

# =====================================================================
# MAIN LOOP
# =====================================================================
def main():
    print("🏁 v6.0 starting (Windows + Chrome-CDP | ping 5p tự xóa | thumbnail embed)")
    ensure_dirs()
    msg_id, prev_state = load_state()
    ps = load_ping_state()
    flush_owner_pings(ps)   # xóa bù ping quá hạn job trước để lại (nếu có)
    state = {'recovery_goto_used': 0, 'unk_recovery_done': False}
    last_regions = prev_state if prev_state else {c: False for c in REGIONS}

    browser = open_browser()
    if not browser:
        print("❌ Không mở được browser lần đầu. Kết thúc job êm (relay sau thử).")
        return
    real_goto_used = 1
    mins_since_goto = 0

    mode = classify(browser.peek_html())
    cf_min = 0; srv_min = 0; unk_min = 0
    cf_clicked = False
    cf_snapped = False
    if mode == 'CF':
        browser.click_turnstile(); cf_clicked = True
        mode = classify(browser.peek_html())
        if mode == 'CF':
            snap_and_push(browser); cf_snapped = True
    if mode == 'SRV':
        snap_and_push(browser)
        print("🟠 Mở job đã thấy server Hanami 520/5xx -> CHỜ thụ động (log thôi, không ping).")
    if mode == 'UNK':
        cured, rc, vc = try_recover(browser, state)
        if cured:
            mode = 'GREEN'; unk_min = 0
            print("↩️ Mở job recovery -> GREEN.")
        else:
            snap_and_push(browser)
            print("❓ Mở job đã UNK (Dashboard) và recovery fail -> chờ, quá 8p dừng êm.")
    print(f"🧭 Mode khởi đầu: {mode} (goto đã dùng {real_goto_used}/{MAX_REAL_GOTO})")

    cf_restart_used = 0
    fail_streak = 0
    critical_fail_streak = 0
    reopen_count = 0
    ever_green = False
    last_minute_key = None
    start_time = time.time()
    exit_reason = None

    try:
        while (time.time() - start_time) / 60 < DURATION_MINUTES:
            vn_now = datetime.now(tz_vn)
            minute_key = (vn_now.day, vn_now.hour, vn_now.minute)
            if minute_key == last_minute_key:
                time.sleep(0.5)
                continue
            last_minute_key = minute_key
            hhmm = vn_now.strftime('%H:%M')
            mins_since_goto += 1
            mode_before = mode
            flush_owner_pings(ps)   # mỗi phút: xóa ping đến hạn 5p

            if not browser.is_really_alive():
                print(f"💀 [{hhmm}] Browser chết (title fail) -> reopen...")
                try: browser.close()
                except Exception: pass
                reopen_count += 1
                if reopen_count > MAX_BROWSER_REOPEN:
                    exit_reason = 'dead'
                    print(f"🛑 Reopen {reopen_count} lần (quá {MAX_BROWSER_REOPEN}) -> bó tay, ping rồi chờ xóa xong mới dừng.")
                    maybe_owner_ping(ps, OWNER_PING_FAIL_THRESHOLD)
                    break
                time.sleep(REOPEN_COOLDOWN_S)
                browser = open_browser()
                if not browser:
                    exit_reason = 'dead-openfail'
                    print("❌ Reopen thất bại -> bó tay, ping rồi chờ xóa xong mới dừng.")
                    maybe_owner_ping(ps, OWNER_PING_FAIL_THRESHOLD)
                    break
                real_goto_used += 1; mins_since_goto = 0
                mode = classify(browser.peek_html())
                cf_min = 0; srv_min = 0; unk_min = 0; cf_clicked = False; cf_snapped = False
                if mode == 'CF':
                    browser.click_turnstile(); cf_clicked = True
                    mode = classify(browser.peek_html())
                    if mode == 'CF':
                        snap_and_push(browser); cf_snapped = True
                if mode == 'UNK':
                    cured, rc, vc = try_recover(browser, state)
                    if cured:
                        mode = 'GREEN'; unk_min = 0
                    else:
                        snap_and_push(browser)

            regions = None
            via = "NONE"
            summary = None
            reason = None

            try:
                if mode == 'GREEN':
                    if mins_since_goto >= REFRESH_EVERY_MIN and real_goto_used < MAX_REAL_GOTO:
                        print(f"🔁 [{hhmm}] goto re-hydrate thưa lần {real_goto_used+1}/{MAX_REAL_GOTO} (chống stale)")
                        browser.real_goto(TARGET_URL)
                        real_goto_used += 1; mins_since_goto = 0
                        peek = browser.peek_html()
                        nm = classify(peek)
                        if nm == 'UNK':
                            for i in range(1, GOTO_UNK_RETRY + 1):
                                print(f"♻️ [{hhmm}] UNK sau goto -> retry peek {i}/{GOTO_UNK_RETRY} (chờ hydrate {GOTO_UNK_RETRY_WAIT_S}s)...")
                                browser.wait(GOTO_UNK_RETRY_WAIT_S)
                                peek = browser.peek_html()
                                nm = classify(peek)
                                if nm != 'UNK':
                                    print(f"✅ [{hhmm}] Retry {i} -> {nm} (hydrate chậm, cứu được).")
                                    break
                            if nm == 'UNK':
                                print(f"⚠️ [{hhmm}] UNK sau goto VẪN UNK sau retry -> không phải hydrate chậm.")
                    else:
                        peek = browser.peek_html()
                        nm = classify(peek)
                    if nm == 'GREEN':
                        regions, via = browser.parse_data()
                        if regions is None:
                            summary, reason = error_summary_reason('GREEN', via)
                            snap_and_push(browser)
                            print(f"⚠️ [{hhmm}] GREEN nhưng parse thiếu ({via}) -> critical, giữ browser.")
                    elif nm == 'SRV':
                        mode, srv_min, cf_min, unk_min, cf_clicked = 'SRV', 1, 0, 0, False
                        cf_snapped = False
                        snap_and_push(browser)
                        print(f"🟠 [{hhmm}] Server Hanami 520/5xx -> CHỜ thụ động.")
                    elif nm == 'CF':
                        mode, cf_min, srv_min, unk_min, cf_clicked = 'CF', 1, 0, 0, False
                        snap_and_push(browser); cf_snapped = True
                        print(f"🟡 [{hhmm}] Rơi vào CF verify -> click best-effort rồi chờ tự nhả.")
                        browser.click_turnstile(); cf_clicked = True
                    else:
                        cured, rc, vc = try_recover(browser, state)
                        if cured:
                            regions, via = rc, vc
                            cf_snapped = False
                            print(f"↩️ [{hhmm}] Recovery cure idle-redirect -> GREEN (không ping).")
                        else:
                            mode, unk_min, srv_min, cf_min, cf_clicked = 'UNK', 1, 0, 0, False
                            cf_snapped = False
                            snap_and_push(browser)
                            print(f"❓ [{hhmm}] peek trả Dashboard (UNK) + recovery fail -> chờ, quá {UNK_GIVEUP_MIN}p dừng êm.")
                else:
                    peek = browser.peek_html()
                    nm = classify(peek)
                    if nm == 'GREEN':
                        print(f"✅ [{hhmm}] Hồi phục về GREEN (mode cũ={mode}) -> parse data.")
                        mode = 'GREEN'; cf_min = srv_min = unk_min = 0; cf_clicked = False; mins_since_goto = 0
                        cf_snapped = False
                        regions, via = browser.parse_data()
                        if regions is None:
                            summary, reason = error_summary_reason('GREEN', via)
                            snap_and_push(browser)
                    elif nm == 'SRV':
                        mode, srv_min, cf_min, unk_min = 'SRV', srv_min + 1, 0, 0
                        cf_snapped = False
                        if srv_min == 1: snap_and_push(browser)
                        print(f"🟠 [{hhmm}] Server Hanami 520/5xx (phút thứ {srv_min}) -> chờ thụ động, KHÔNG reload.")
                    elif nm == 'CF':
                        mode, cf_min, srv_min, unk_min = 'CF', cf_min + 1, 0, 0
                        if mode_before != 'CF' or not cf_snapped:
                            snap_and_push(browser); cf_snapped = True
                        if not cf_clicked:
                            browser.click_turnstile(); cf_clicked = True
                        if cf_min >= CF_STUCK_RESTART_MIN:
                            eff_max_restart = STARTUP_CF_MAX_RESTART if not ever_green else MAX_CF_RESTART
                            if cf_restart_used >= eff_max_restart or real_goto_used >= MAX_REAL_GOTO:
                                exit_reason = 'cf'
                                tag = "chưa từng xanh, IP bị nghi" if not ever_green else "đã từng xanh (TTL/flap)"
                                print(f"🛑 [{hhmm}] Kẹt CF {cf_min}p (ctx {cf_restart_used}/{eff_max_restart}, goto {real_goto_used}/{MAX_REAL_GOTO}; {tag}) -> nhường job sau lấy runner/IP mới (CF KHÔNG ping).")
                                break
                            cf_restart_used += 1; real_goto_used += 1
                            print(f"🔄 [{hhmm}] Kẹt CF {cf_min}p -> mở context Chrome mới lần {cf_restart_used}/{eff_max_restart} (cooldown {CF_RESTART_COOLDOWN_S}s)")
                            try: browser.close()
                            except Exception: pass
                            time.sleep(CF_RESTART_COOLDOWN_S)
                            browser = open_browser()
                            if not browser:
                                exit_reason = 'cf'
                                print("❌ Mở context mới thất bại -> vẫn là bệnh CF, nhường job sau (không ping).")
                                break
                            mins_since_goto = 0
                            mode = classify(browser.peek_html())
                            cf_min = 0; srv_min = 0; unk_min = 0; cf_clicked = False; cf_snapped = False
                            if mode == 'CF':
                                browser.click_turnstile(); cf_clicked = True
                                mode = classify(browser.peek_html())
                                if mode == 'CF':
                                    snap_and_push(browser); cf_snapped = True
                            if mode == 'UNK':
                                cured, rc, vc = try_recover(browser, state)
                                if cured:
                                    mode = 'GREEN'; unk_min = 0
                                else:
                                    snap_and_push(browser)
                        else:
                            print(f"⏳ [{hhmm}] Kẹt CF {cf_min}/{CF_STUCK_RESTART_MIN}p (đã click, chờ tự nhả) -> KHÔNG reload.")
                    else:
                        new_unk = unk_min + 1
                        if new_unk == 1:
                            cured, rc, vc = try_recover(browser, state)
                            if cured:
                                mode = 'GREEN'; cf_min = srv_min = unk_min = 0; cf_clicked = False; mins_since_goto = 0
                                cf_snapped = False
                                regions, via = rc, vc
                                print(f"↩️ [{hhmm}] Recovery cure (từ mode cũ) -> GREEN (không ping).")
                            else:
                                mode, unk_min, srv_min, cf_min = 'UNK', new_unk, 0, 0
                                cf_snapped = False
                                snap_and_push(browser)
                                if unk_min >= UNK_GIVEUP_MIN:
                                    exit_reason = 'unk'
                                    print(f"🛑 [{hhmm}] Trang không rõ mặt {unk_min}p -> bó tay, ping rồi chờ xóa xong mới dừng.")
                                    maybe_owner_ping(ps, OWNER_PING_FAIL_THRESHOLD)
                                    break
                                print(f"❓ [{hhmm}] UNK (Dashboard) recovery fail {unk_min}/{UNK_GIVEUP_MIN}p -> chờ thụ động.")
                        else:
                            mode, unk_min, srv_min, cf_min = 'UNK', new_unk, 0, 0
                            if unk_min >= UNK_GIVEUP_MIN:
                                exit_reason = 'unk'
                                print(f"🛑 [{hhmm}] Trang không rõ mặt {unk_min}p -> bó tay, ping rồi chờ xóa xong mới dừng.")
                                maybe_owner_ping(ps, OWNER_PING_FAIL_THRESHOLD)
                                break
                            print(f"❓ [{hhmm}] UNK dai dẳng {unk_min}/{UNK_GIVEUP_MIN}p (đã recovery episode này) -> chờ thụ động.")
            except Exception as e:
                print(f"⚠️ [{hhmm}] Lỗi mềm ngoài dự kiến: {e} -> chụp debug, giữ browser/mode.")
                try: snap_and_push(browser)
                except Exception: pass

            # ===== KẾT QUẢ =====
            if regions is not None:
                check_and_ping(regions, prev_state)
                prev_state = regions
                last_regions = regions
                fail_streak = 0
                critical_fail_streak = 0
                ever_green = True
                state['unk_recovery_done'] = False
                cf_snapped = False
                ket_qua = ", ".join(f"{c}: {bool(regions.get(c))}" for c in ['SG','HK','JP','DE','US'])
                print(f"✅ Check [{hhmm}] ({via}): {ket_qua}")
                msg_id = push_embed(last_regions, msg_id)
            else:
                if summary is None:
                    summary, reason = error_summary_reason(mode, via)
                critical_now = (mode == 'UNK') or (mode == 'GREEN' and via in READ_FAIL_VIAS)
                if critical_now:
                    fail_streak += 1
                    critical_fail_streak += 1
                    print(f"❌ Fail [{fail_streak}] [{hhmm}] (mode={mode} CRITICAL) :: {summary} | {reason[:80]}")
                    msg_id = push_embed_error(summary, reason, fail_streak, msg_id)
                    maybe_owner_ping(ps, critical_fail_streak)
                elif mode == 'CF' and cf_min <= CF_GRACE_MIN:
                    print(f"⏳ [{hhmm}] CF thoáng qua (cf_min={cf_min}<={CF_GRACE_MIN}) -> giữ embed xanh, chưa tính fail.")
                    msg_id = push_embed(last_regions, msg_id)
                    critical_fail_streak = 0
                else:
                    fail_streak += 1
                    critical_fail_streak = 0
                    print(f"❌ Fail [{fail_streak}] [{hhmm}] (mode={mode} tự-lo, KHÔNG ping) :: {summary} | {reason[:80]}")
                    msg_id = push_embed_error(summary, reason, fail_streak, msg_id)

            save_state(msg_id, last_regions)
            print(f"🕐 Footer: {vn_now.strftime('%H:%M:%S')} (mode={mode} | ever_green:{ever_green} | reopen:{reopen_count} | cf-ctx:{cf_restart_used} | goto:{real_goto_used}/{MAX_REAL_GOTO} | recovery:{state['recovery_goto_used']}/{MAX_RECOVERY_GOTO} | since_goto:{mins_since_goto} | ping_pending:{len(ps['pending'])})")

            if exit_reason:
                break
            time.sleep(0.5)

    except KeyboardInterrupt:
        print("🛑 Dừng bot.")
    finally:
        # 🔒 v6.0: BÓ TAY là phải XÓA XONG tin cầu cứu mới được dừng.
        # Chờ nốt hạn 5p của ping đang treo -> xóa đồng bộ -> rồi mới thoát.
        try: flush_owner_pings(ps, honor_wait=True)
        except Exception: pass
        if browser:
            try: browser.close()
            except Exception: pass
        print(f"⏰ Kết thúc job. reason={exit_reason or 'hết 345p'} (reopen:{reopen_count} cf-ctx:{cf_restart_used} goto:{real_goto_used} recovery:{state['recovery_goto_used']})")

if __name__ == "__main__":
    main()
