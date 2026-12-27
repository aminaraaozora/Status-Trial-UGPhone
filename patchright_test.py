import sys
from patchright.sync_api import sync_playwright

TARGET_URL = "https://hanaminikata.com/tools/buydevice_ugphone"
UI_MARKER = "Tạo máy UGPhone"
CF_MARKERS = (
    "performing security verification", "verifying you are human",
    "this website uses a security service", "verifies you are not a bot",
    "just a moment", "checking your browser",
)

def main():
    verdict = "OTHER"
    with sync_playwright() as p:
        # mặc định = Chromium bundle PATCHED của Patchright (KHÔNG channel='chrome')
        browser = p.chromium.launch(headless=False)
        page = browser.new_page(viewport={'width': 1920, 'height': 1080})
        try:
            print(f"[+] goto: {TARGET_URL}")
            page.goto(TARGET_URL, wait_until="domcontentloaded")
            print("[*] chờ 12s cho Cloudflare tự verify...")
            page.wait_for_timeout(12000)

            title = page.title() or ""
            html = (page.content() or "").lower()
            print(f"[*] title = {title!r}")

            try:
                page.screenshot(path="patchright_test.png")
                print("[*] đã chụp patchright_test.png")
            except Exception as e:
                print(f"[!] chụp screenshot lỗi: {e}")

            if UI_MARKER.lower() in html:
                verdict = "PASS"
            elif any(m in html for m in CF_MARKERS):
                verdict = "CF-STUCK"
            else:
                verdict = "OTHER"

            if verdict == "PASS":
                # chứng minh đọc được data (dropdown 5 khu vực)
                sel = page.query_selector("select")
                has_sg = "singapore" in html
                print(f"[*] select element = {'FOUND' if sel else 'NONE'} | chứa 'Singapore' = {has_sg}")
                verdict = "PASS+DATA" if (sel or has_sg) else "PASS-NO-DATA"
        except Exception as e:
            print(f"[!] EXCEPTION: {e}")
            verdict = "ERROR"
        finally:
            try: browser.close()
            except Exception: pass

    print("=" * 50)
    print(f"KẾT LUẬN PATCHRIGHT TEST: {verdict}")
    print("  PASS+DATA  -> Patchright vượt CF + đọc data => CHỜ thêm bằng chứng job thực (xem dưới)")
    print("  PASS-NO-DATA -> vượt CF nhưng chưa đọc data => xem screenshot, chỉnh selector")
    print("  CF-STUCK   -> Patchright CŨNG kẹt CF phút 0 => bệnh IP, không engine nào cứu, KHÔNG port")
    print("  OTHER/ERROR-> trang lạ/API sai => xem screenshot + log (1 trong 3 chỗ em flag)")
    print("=" * 50)
    sys.exit(0 if verdict.startswith("PASS") else 1)

if __name__ == "__main__":
    main()
