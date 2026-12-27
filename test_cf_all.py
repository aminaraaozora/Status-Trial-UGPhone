import time
from DrissionPage import ChromiumPage, ChromiumOptions
from seleniumbase import SB

HOME_URL = "https://hanaminikata.com"
TARGET_URL = "https://hanaminikata.com/tools/buydevice_ugphone"   # 🎯 TRANG ĐÍCH THẬT
UI_MARKER = "Tạo máy UGPhone"
SOAK_MINUTES = 15   # sau PASS+DATA: peek mỗi phút, KHÔNG goto — chứng minh trụ

# Bộ marker đúng theo bot v5.7 (đã tôi luyện qua log/ảnh thật)
CF_MARKERS = (
    "just a moment", "attention required", "access denied", "checking your browser",
    # biến thể MỚI — bằng chứng ảnh last_error.png (bệnh v5.6)
    "performing security verification", "verifying you are human",
    "this website uses a security service", "verifies you are not a bot",
)
SRV_MARKERS = ("error code 520", "returning an unknown error",
               "error 521", "error 522", "bad gateway")

def classify(title, html):
    t = (title or "").lower()
    low = (html or "").lower()
    if UI_MARKER.lower() in low:          # GREEN trước tiên (tránh nhầm bundle SPA)
        return "GREEN"
    if any(m in t or m in low for m in CF_MARKERS):
        return "CF"
    if any(m in low for m in SRV_MARKERS):
        return "SRV"
    if "dashboard analytics" in t or "đăng nhập để xem dashboard" in low:
        return "DASHBOARD-KICK"
    return "OTHER"

def soak(label, get_title, get_html, shot):
    """Peek mỗi phút SOAK_MINUTES phút, KHÔNG goto. Trả list sự cố."""
    events = []
    print(f"  [*] SOAK {SOAK_MINUTES}p bằng {label} (peek-only)...")
    for i in range(1, SOAK_MINUTES + 1):
        time.sleep(60)
        try:
            s = classify(get_title(), get_html())
        except Exception:
            s = "ERROR"
        print(f"      soak {i:02d}/{SOAK_MINUTES}: {s}")
        if s != "GREEN":
            events.append((i, s))
            try:
                shot(f"soak_{label}_{i:02d}_{s}.png")
            except Exception:
                pass
    return events

def _verdict_with_soak(base, events):
    if not events:
        return base + "+SOAK-CLEAN"
    return base + f"+SOAK-DIRTY({len(events)})"

def test_drission() -> str:
    print("[1/2] Đang chạy thử với DrissionPage...")
    co = ChromiumOptions()
    co.set_argument("--no-sandbox")
    co.set_argument("--disable-gpu")
    co.set_argument("--disable-dev-shm-usage")
    co.set_argument("--lang=vi-VN")
    page = ChromiumPage(co)
    try:
        print(f"  -> Warm-up trang chủ lấy cookie: {HOME_URL}")
        page.get(HOME_URL)
        time.sleep(6)
        print(f"  -> Trang đích: {TARGET_URL}")
        page.get(TARGET_URL)
        time.sleep(12)

        title = page.title
        html = page.html or ""
        print(f"  [*] DrissionPage Title: {title!r}")
        page.get_screenshot(path="result_drission.png")

        state = classify(title, html)
        if state != "GREEN":
            print(f"  [{state}] Không vào được trang đích.")
            return state
        sel = page.ele("tag:select", timeout=3)
        has_sg = "singapore" in html.lower()
        print(f"  [*] select = {'FOUND' if sel else 'NONE'} | Singapore = {has_sg}")
        if not (sel or has_sg):
            return "PASS-NO-DATA"
        print("  [PASS+DATA] DrissionPage vào đúng buydevice + thấy data!")
        events = soak("drission",
                      lambda: page.title,
                      lambda: page.html or "",
                      lambda p: page.get_screenshot(path=p))
        return _verdict_with_soak("PASS+DATA", events)
    except Exception as e:
        print(f"  [!] Lỗi DrissionPage: {e}")
        return "ERROR"
    finally:
        try: page.quit()
        except Exception: pass

def test_seleniumbase() -> str:
    print("\n[2/2] Đang chạy thử với SeleniumBase UC Mode...")
    try:
        with SB(uc=True, test=True, locale_code="vi") as sb:
            print(f"  -> Warm-up trang chủ lấy cookie: {HOME_URL}")
            sb.uc_open_with_reconnect(HOME_URL, reconnect_time=6)
            sb.sleep(4)
            try: sb.uc_gui_click_captcha()   # không có captcha thì bỏ qua, không fail
            except Exception: pass
            sb.sleep(6)

            print(f"  -> Trang đích: {TARGET_URL}")
            sb.uc_open_with_reconnect(TARGET_URL, reconnect_time=6)
            sb.sleep(4)
            try: sb.uc_gui_click_captcha()
            except Exception: pass
            sb.sleep(10)

            title = sb.get_page_title()
            html = sb.get_page_source() or ""
            print(f"  [*] SeleniumBase Title: {title!r}")
            sb.save_screenshot("result_sb.png")

            state = classify(title, html)
            if state != "GREEN":
                print(f"  [{state}] Không vào được trang đích.")
                return state
            has_sg = "singapore" in html.lower()
            print(f"  [*] Singapore = {has_sg}")
            if not has_sg:
                return "PASS-NO-DATA"
            print("  [PASS+DATA] SeleniumBase vào đúng buydevice + thấy data!")
            events = soak("sb",
                          sb.get_page_title,
                          lambda: sb.get_page_source() or "",
                          sb.save_screenshot)
            return _verdict_with_soak("PASS+DATA", events)
    except Exception as e:
        print(f"  [!] Lỗi SeleniumBase: {e}")
        return "ERROR"

if __name__ == "__main__":
    v1 = test_drission()
    print(f"\n  => DrissionPage: {v1}")
    final, engine = v1, "DrissionPage"
    if not v1.startswith("PASS+DATA"):
        v2 = test_seleniumbase()
        print(f"  => SeleniumBase: {v2}")
        if v2.startswith("PASS+DATA") or (v2.startswith("PASS") and not v1.startswith("PASS")):
            final, engine = v2, "SeleniumBase"

    print("\n" + "=" * 55)
    print(f"KẾT LUẬN WIN TEST ({engine}): {final}")
    print("  PASS+DATA+SOAK-CLEAN  -> Windows thắng cả trang đích + độ bền => PORT v6.0")
    print("  PASS+DATA+SOAK-DIRTY  -> vào được nhưng còn kick/CF giữa chừng => xem soak_*.png, port có điều kiện")
    print("  PASS-NO-DATA          -> qua CF nhưng thiếu data => xem result_*.png")
    print("  CF / DASHBOARD-KICK / SRV / OTHER / ERROR -> Windows không cứu trang đích => giữ v5.7 ubuntu")
    print("=" * 55)
    raise SystemExit(0 if final.startswith("PASS+DATA") else 1)
