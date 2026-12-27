import time
from DrissionPage import ChromiumPage, ChromiumOptions
from seleniumbase import SB

HOME_URL = "https://hanaminikata.com"
TARGET_URL = "https://hanaminikata.com"


def is_passed(title: str) -> bool:
    if not title:
        return False
    blocked_keywords = [
        "Just a moment",
        "Attention Required",
        "Access denied",
        "Checking your browser",
    ]
    return not any(k.lower() in title.lower() for k in blocked_keywords)


def test_drission() -> bool:
    print("[1/2] Đang chạy thử với DrissionPage...")
    co = ChromiumOptions()
    co.set_argument("--no-sandbox")
    co.set_argument("--disable-gpu")
    co.set_argument("--disable-dev-shm-usage")
    co.set_argument("--lang=vi-VN")

    page = ChromiumPage(co)
    try:
        print(f"  -> Mở trang chủ lấy cookie: {HOME_URL}")
        page.get(HOME_URL)
        time.sleep(6)

        print(f"  -> Chuyển sang trang mục tiêu: {TARGET_URL}")
        page.get(TARGET_URL)
        time.sleep(12)

        title = page.title
        print(f"  [*] DrissionPage Title: {title!r}")
        page.get_screenshot(path="result_drission.png")

        if is_passed(title):
            print("  [PASS] Vượt Cloudflare thành công bằng DrissionPage!")
            body_text = page.ele("tag:body").text[:500].replace("\n", " ")
            print(f"  [*] Dữ liệu đọc được: {body_text}")
            return True
    except Exception as e:
        print(f"  [!] Lỗi DrissionPage: {e}")
    finally:
        try:
            page.quit()
        except Exception:
            pass
    return False


def test_seleniumbase() -> bool:
    print("\n[2/2] Đang chạy thử với SeleniumBase UC Mode...")
    try:
        with SB(uc=True, test=True, locale_code="vi") as sb:
            print(f"  -> Mở trang chủ lấy cookie: {HOME_URL}")
            sb.uc_open_with_reconnect(HOME_URL, reconnect_time=6)
            sb.sleep(4)
            sb.uc_gui_click_captcha()
            sb.sleep(6)

            print(f"  -> Chuyển sang trang mục tiêu: {TARGET_URL}")
            sb.uc_open_with_reconnect(TARGET_URL, reconnect_time=6)
            sb.sleep(4)
            sb.uc_gui_click_captcha()
            sb.sleep(10)

            title = sb.get_page_title()
            print(f"  [*] SeleniumBase Title: {title!r}")
            sb.save_screenshot("result_sb.png")

            if is_passed(title):
                print("  [PASS] Vượt Cloudflare thành công bằng SeleniumBase!")
                body_text = sb.get_text("body")[:500].replace("\n", " ")
                print(f"  [*] Dữ liệu đọc được: {body_text}")
                return True
    except Exception as e:
        print(f"  [!] Lỗi SeleniumBase: {e}")
    return False


if __name__ == "__main__":
    passed = test_drission()
    if not passed:
        passed = test_seleniumbase()

    print("\n" + "=" * 55)
    if passed:
        print("KẾT LUẬN: VƯỢT CLOUDFLARE THÀNH CÔNG -> CÓ THỂ PORT CODE")
    else:
        print("KẾT LUẬN: VẪN KẸT LOOP CLOUDFLARE -> CHẶN CỨNG THEO IP")
    print("=" * 55)
