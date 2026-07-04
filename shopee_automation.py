import os
import re
import subprocess
import unicodedata
from pathlib import Path
from threading import Lock
from urllib.parse import urljoin

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from voucher_parser import parse_vouchers


LOGIN_URL = "https://shopee.vn/buyer/login"
AFFILIATE_URL = "https://affiliate.shopee.vn/offer/custom_link"
AFFILIATE_URL_MARKER = "affiliate.shopee.vn/offer/custom_link"
AUTH_URL_MARKERS = (
    "/buyer/login",
    "verify",
    "captcha",
    "account/signin",
)
AUTH_REQUIRED_TEXT_RE = re.compile(
    r"(xac minh tai khoan|xac minh bao mat|vui long xac minh|security check|"
    r"verification required|captcha|ma xac minh|verification code|otp)",
    re.IGNORECASE,
)
AUTH_FORM_SELECTORS = (
    "input[type='password']",
    "input[name*='password' i]",
    "input[name*='otp' i]",
    "input[name*='captcha' i]",
    "input[autocomplete='one-time-code']",
    "iframe[src*='captcha' i]",
)
BROWSER_CLOSED_MARKERS = (
    "target page, context or browser has been closed",
    "browser has been closed",
    "context has been closed",
    "page has been closed",
)


class AuthenticationRequired(RuntimeError):
    pass


def resolve_edge(shortcut: str) -> str | None:
    shortcut_path = Path(shortcut)
    if shortcut_path.exists():
        command = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
            f"'{str(shortcut_path).replace(chr(39), chr(39) * 2)}'); $s.TargetPath"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", command],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            target = result.stdout.strip()
            if target and Path(target).exists():
                return target
        except (OSError, subprocess.SubprocessError):
            pass

    candidates = [
        Path(os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe")),
        Path(os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")),
        Path(os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe")),
    ]
    return str(next((path for path in candidates if path.exists()), "")) or None


def open_edge_shortcut(shortcut: str) -> bool:
    shortcut_path = Path(shortcut)
    if not shortcut_path.exists():
        return False
    try:
        os.startfile(str(shortcut_path))
        return True
    except OSError:
        return False


class ShopeeAutomation:
    def __init__(
        self,
        user_data_dir: Path,
        profile_name: str,
        edge_shortcut: str,
        fallback_user_data_dir: Path | None = None,
    ):
        self.user_data_dir = user_data_dir
        self.fallback_user_data_dir = fallback_user_data_dir
        self.active_user_data_dir = None
        self.profile_name = profile_name
        self.edge_shortcut = edge_shortcut
        self.lock = Lock()
        self._playwright = None
        self.context = None
        self.page = None
        self.main_wait_ms = int(os.getenv("SCAN_MAIN_WAIT_SECONDS", "20")) * 1_000
        self.scroll_wait_ms = int(os.getenv("SCAN_SCROLL_SECONDS", "15")) * 1_000
        self.condition_wait_ms = int(os.getenv("SCAN_CONDITION_WAIT_SECONDS", "15")) * 1_000

    @staticmethod
    def _close_pages(pages):
        for page in pages:
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                pass

    def _close_browser_unlocked(self):
        if self.context:
            try:
                self.context.close()
            except Exception:
                pass
            self.context = None
            self.page = None
        if self._playwright:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def reset_browser(self):
        with self.lock:
            self._close_browser_unlocked()

    def _browser_is_alive(self) -> bool:
        if not self.context:
            return False
        try:
            _ = self.context.pages
            return True
        except Exception:
            return False

    @staticmethod
    def _is_browser_closed_error(error: Exception) -> bool:
        if not isinstance(error, PlaywrightError):
            return False
        message = str(error).lower()
        return any(marker in message for marker in BROWSER_CLOSED_MARKERS)

    @staticmethod
    def _is_profile_lock_error(error: Exception) -> bool:
        message = str(error).lower()
        return any(
            marker in message
            for marker in (
                "processsingleton",
                "profile is already in use",
                "lock file can not be created",
                "profile directory",
            )
        )

    def _launch_context(self, executable: str, user_data_dir: Path):
        return self._playwright.chromium.launch_persistent_context(
            str(user_data_dir),
            executable_path=executable,
            headless=False,
            no_viewport=True,
            timeout=15_000,
            args=[
                "--start-maximized",
                "--disable-gpu",
                f"--profile-directory={self.profile_name}",
                "--disable-blink-features=AutomationControlled",
            ],
        )

    @staticmethod
    def _start_auto_scroll(tab):
        tab.evaluate(
            """
            () => {
              window.scrollTo(0, 0);
              clearInterval(window.__shopeeScanScroll);
              window.__shopeeScanScroll = setInterval(() => {
                window.scrollBy(0, Math.max(500, window.innerHeight * 0.8));
                if (window.scrollY + window.innerHeight >= document.body.scrollHeight - 10) {
                  clearInterval(window.__shopeeScanScroll);
                }
              }, 650);
            }
            """
        )

    @staticmethod
    def _stop_auto_scroll(tab):
        tab.evaluate(
            "() => { clearInterval(window.__shopeeScanScroll); window.scrollTo(0, 0); }"
        )

    def _raise_if_auth_required(self, tab=None, area: str = "Shopee"):
        tab = tab or self.page
        try:
            url = (tab.url or "").lower()
            if any(marker in url for marker in AUTH_URL_MARKERS):
                tab.bring_to_front()
                raise AuthenticationRequired(
                    f"{area} dang yeu cau dang nhap hoac xac thuc. "
                    "Vui long xu ly truc tiep trong cua so Edge, sau do bam lai tac vu."
                )
            for selector in AUTH_FORM_SELECTORS:
                locator = tab.locator(selector).first
                if locator.count() and locator.is_visible(timeout=500):
                    tab.bring_to_front()
                    raise AuthenticationRequired(
                        f"{area} dang yeu cau dang nhap hoac xac thuc. "
                        "Vui long xu ly truc tiep trong cua so Edge, sau do bam lai tac vu."
                    )
            body = tab.locator("body").inner_text(timeout=3_000)
        except AuthenticationRequired:
            raise
        except Exception:
            return

        normalized = body.replace("\u0111", "d").replace("\u0110", "D")
        normalized = unicodedata.normalize("NFD", normalized).encode("ascii", "ignore").decode("ascii")
        normalized = normalized.lower()
        if AUTH_REQUIRED_TEXT_RE.search(normalized):
            tab.bring_to_front()
            raise AuthenticationRequired(
                f"{area} dang yeu cau dang nhap hoac xac thuc. "
                "Vui long xu ly truc tiep trong cua so Edge, sau do bam lai tac vu."
            )

    def _ensure_browser(self, target_url: str | None = None):
        if self._browser_is_alive():
            if not self.page or self.page.is_closed():
                pages = [page for page in self.context.pages if not page.is_closed()]
                self.page = pages[0] if pages else self.context.new_page()
            if target_url and (self.page.url or "").split("#", 1)[0] != target_url:
                self._goto(target_url)
            return
        self._close_browser_unlocked()
        executable = resolve_edge(self.edge_shortcut)
        if not executable:
            raise RuntimeError("Không tìm thấy Microsoft Edge từ shortcut hoặc thư mục cài đặt.")

        fallback = self.fallback_user_data_dir
        use_fallback = fallback and fallback.resolve() != self.user_data_dir.resolve()
        if not self.user_data_dir.exists() and not use_fallback:
            raise RuntimeError(f"Không tìm thấy hồ sơ Edge: {self.user_data_dir}")

        self._playwright = sync_playwright().start()
        primary_error = None
        try:
            if self.user_data_dir.exists():
                self.context = self._launch_context(executable, self.user_data_dir)
                self.active_user_data_dir = self.user_data_dir
            else:
                primary_error = RuntimeError(f"Không tìm thấy hồ sơ Edge: {self.user_data_dir}")
        except Exception as error:
            primary_error = error

        if not self.context and use_fallback:
            try:
                fallback.mkdir(parents=True, exist_ok=True)
                self.context = self._launch_context(executable, fallback)
                self.active_user_data_dir = fallback
            except Exception as fallback_error:
                self._playwright.stop()
                self._playwright = None
                raise RuntimeError(
                    "Không thể mở Edge bằng profile cá nhân hoặc profile local của app. "
                    "Hãy đóng toàn bộ Edge rồi thử lại, hoặc kiểm tra EDGE_USER_DATA_DIR trong .env."
                ) from fallback_error

        if not self.context:
            self._playwright.stop()
            self._playwright = None
            if primary_error and self._is_profile_lock_error(primary_error):
                raise RuntimeError(
                    "Không thể mở profile Edge cá nhân vì profile đang được một cửa sổ Edge khác sử dụng. "
                    "Hãy đóng toàn bộ Edge rồi thử lại."
                ) from primary_error
            raise RuntimeError("Không thể mở profile Edge đã cấu hình.") from primary_error

        self.context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin="https://affiliate.shopee.vn"
        )
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        if target_url:
            self._goto(target_url)

    def _goto(self, url: str):
        self.page.evaluate("url => { window.location.href = url; }", url)
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=30_000)
        except PlaywrightTimeoutError:
            pass
        self.page.wait_for_timeout(1_500)
        self._raise_if_auth_required(self.page)

    @staticmethod
    def _is_affiliate_custom_link_tab(tab) -> bool:
        try:
            return AFFILIATE_URL_MARKER in (tab.url or "").lower()
        except Exception:
            return False

    @staticmethod
    def _is_blank_tab(tab) -> bool:
        try:
            url = (tab.url or "").lower()
            return url in {"", "about:blank", "chrome://newtab/", "edge://newtab/"}
        except Exception:
            return False

    def _close_extra_conversion_tabs(self, keep_tab):
        for tab in list(self.context.pages):
            if tab == keep_tab or tab.is_closed():
                continue
            if self._is_affiliate_custom_link_tab(tab) or self._is_blank_tab(tab):
                try:
                    tab.close()
                except Exception:
                    pass

    def _prepare_affiliate_tab(self):
        self._ensure_browser()
        if self.page and not self.page.is_closed():
            self.page.wait_for_timeout(800)
        affiliate_tabs = [
            tab for tab in self.context.pages
            if not tab.is_closed() and self._is_affiliate_custom_link_tab(tab)
        ]

        if affiliate_tabs:
            if self.page in affiliate_tabs and not self.page.is_closed():
                affiliate_tab = self.page
            else:
                affiliate_tab = affiliate_tabs[0]
            self.page = affiliate_tab
            self._close_extra_conversion_tabs(affiliate_tab)
            affiliate_tab.bring_to_front()
            try:
                affiliate_tab.wait_for_load_state("domcontentloaded", timeout=15_000)
            except PlaywrightTimeoutError:
                pass
            affiliate_tab.wait_for_timeout(1_000)
        else:
            if not self.page or self.page.is_closed():
                pages = [page for page in self.context.pages if not page.is_closed()]
                self.page = pages[0] if pages else self.context.new_page()
            self._goto(AFFILIATE_URL)
            self.page.wait_for_timeout(800)
            self._close_extra_conversion_tabs(self.page)

        self._raise_if_auth_required(self.page, "Shopee Affiliate")
        return self.page

    @staticmethod
    def _button_by_text(tab, pattern: str):
        return tab.locator("button:visible").filter(
            has_text=re.compile(pattern, re.IGNORECASE)
        ).first

    @staticmethod
    def _visible_button_labels(tab) -> str:
        try:
            labels = tab.locator("button:visible").evaluate_all(
                """
                buttons => buttons
                  .map(button => (button.innerText || button.textContent || '').trim())
                  .filter(Boolean)
                  .slice(0, 10)
                """
            )
            return ", ".join(labels) if labels else "[không có]"
        except Exception:
            return "[không đọc được]"

    def _click_button_by_text(self, tab, pattern: str, label: str):
        button = self._button_by_text(tab, pattern)
        try:
            button.wait_for(state="visible", timeout=30_000)
            button.click(timeout=30_000)
        except PlaywrightTimeoutError as error:
            visible_buttons = self._visible_button_labels(tab)
            raise RuntimeError(
                f"Không tìm thấy hoặc không bấm được nút '{label}' trên trang Affiliate "
                f"({tab.url}). Các nút đang hiện: {visible_buttons}"
            ) from error

    @staticmethod
    def _close_open_modal(tab):
        close = tab.locator(".ant-modal-close").last
        try:
            if close.count() and close.is_visible(timeout=1_000):
                close.click()
                tab.wait_for_timeout(300)
                return
        except Exception:
            pass
        try:
            if tab.locator(".ant-modal-content").count():
                tab.keyboard.press("Escape")
                tab.wait_for_timeout(300)
        except Exception:
            pass

    def open_browser(self) -> dict:
        with self.lock:
            self._ensure_browser("https://shopee.vn/")
            profile_label = (
                "profile local của app"
                if self.active_user_data_dir == self.fallback_user_data_dir
                else f"profile {self.profile_name} đang dùng trên máy"
            )
            return {
                "ok": True,
                "message": f"Đã mở Microsoft Edge với {profile_label}.",
            }

    def scan_voucher_offers(self, links: list[str]) -> list[dict]:
        with self.lock:
            self._ensure_browser("https://shopee.vn/")
            found = []
            link_tabs = []
            condition_tabs = []

            # Tạo đủ tab trước và phát lệnh điều hướng không đồng bộ. Các trang sẽ tải
            # song song thay vì tab này phải đợi xong mới tới tab kế tiếp.
            for url in links:
                tab = self.context.new_page()
                tab.evaluate("url => { window.location.href = url; }", url)
                link_tabs.append((url, tab))

            # Đây là một khoảng chờ chung: mọi tab vẫn tải song song trong thời gian này.
            self.page.wait_for_timeout(self.main_wait_ms)

            # Cuộn mọi tab cùng lúc để kích hoạt nội dung lazy-load của Shopee.
            for _, tab in link_tabs:
                try:
                    self._start_auto_scroll(tab)
                except Exception:
                    continue
            self.page.wait_for_timeout(self.scroll_wait_ms)
            for _, tab in link_tabs:
                try:
                    self._stop_auto_scroll(tab)
                except Exception:
                    continue
            self.page.wait_for_timeout(3_000)

            # Chỉ đọc DOM sau khi mọi trang chính đã tải và nội dung động đã render.
            for source_url, tab in link_tabs:
                try:
                    self._raise_if_auth_required(tab, "Shopee")
                    text = tab.locator("body").inner_text(timeout=20_000)
                    found.extend(parse_vouchers(text, source_url))
                except PlaywrightTimeoutError:
                    continue

            # Thu tất cả đường dẫn Điều kiện trên tất cả trang trước khi mở tab.
            condition_urls = []
            no_href_conditions = []
            for source_url, tab in link_tabs:
                conditions = tab.locator("a").filter(
                    has_text=re.compile(r"^\s*Điều kiện\s*$", re.IGNORECASE)
                )
                for index in range(conditions.count()):
                    condition = conditions.nth(index)
                    href = condition.get_attribute("href")
                    if (
                        href
                        and href.strip() not in {"#", "/#"}
                        and not href.lower().startswith("javascript:")
                    ):
                        condition_urls.append((source_url, urljoin(tab.url, href)))
                    else:
                        no_href_conditions.append((source_url, tab, condition))

            # Mỗi nút Điều kiện có href được mở thành một tab riêng và cùng tải song song.
            for source_url, condition_url in condition_urls:
                detail_tab = self.context.new_page()
                detail_tab.evaluate("url => { window.location.href = url; }", condition_url)
                condition_tabs.append((source_url, detail_tab))

            # Trường hợp Điều kiện dùng JavaScript để mở popup/tab thay vì có href.
            for source_url, owner_tab, condition in no_href_conditions:
                existing = set(self.context.pages)
                try:
                    condition.evaluate("element => { element.target = '_blank'; element.click(); }")
                    owner_tab.wait_for_timeout(700)
                    new_tabs = [page for page in self.context.pages if page not in existing]
                    for detail_tab in new_tabs:
                        condition_tabs.append((source_url, detail_tab))
                    if not new_tabs:
                        text = owner_tab.locator("body").inner_text(timeout=15_000)
                        found.extend(parse_vouchers(text, owner_tab.url))
                        owner_tab.keyboard.press("Escape")
                except PlaywrightTimeoutError:
                    continue

            # Các tab Điều kiện cũng tải song song và có khoảng chờ riêng, đủ dài
            # cho nội dung được Shopee render sau request ban đầu.
            if condition_tabs:
                self.page.wait_for_timeout(self.condition_wait_ms)

            # Tất cả tab Điều kiện đã được mở; giờ mới chờ và quét nội dung từng tab.
            for source_url, detail_tab in condition_tabs:
                try:
                    self._raise_if_auth_required(detail_tab, "Shopee")
                    detail_text = detail_tab.locator("body").inner_text(timeout=20_000)
                    found.extend(parse_vouchers(detail_text, detail_tab.url))
                except PlaywrightTimeoutError:
                    continue

            for _, detail_tab in condition_tabs:
                if not detail_tab.is_closed():
                    detail_tab.close()
            for _, tab in link_tabs:
                if not tab.is_closed():
                    tab.close()

            unique = {}
            for item in found:
                unique[(item["label"], item["source_url"])] = item
            return list(unique.values())

    def _convert_affiliate_links_unlocked(self, links: list[str]) -> list[dict]:
        page = self._prepare_affiliate_tab()
        output = []
        for start in range(0, len(links), 5):
            batch = links[start : start + 5]
            self._close_open_modal(page)
            textarea = page.locator("textarea.ant-input").first
            try:
                textarea.wait_for(state="visible", timeout=30_000)
            except PlaywrightTimeoutError:
                self._raise_if_auth_required(page, "Shopee Affiliate")
                raise
            textarea.fill("\n".join(batch))

            self._click_button_by_text(page, r"^\s*(Lấy link|Lay link|Get Link)\s*$", "Get Link")
            self._click_button_by_text(
                page,
                r"^\s*(Sao chép Link|Sao chep Link|Copy Link)\s*$",
                "Sao chép Link",
            )
            page.wait_for_timeout(500)

            clipboard = ""
            try:
                clipboard = page.evaluate("navigator.clipboard.readText()")
            except Exception:
                pass
            converted = re.findall(r"https?://[^\s]+", clipboard)
            if len(converted) < len(batch):
                modal = page.locator(".ant-modal-content").last
                modal_text = modal.inner_text() if modal.count() else ""
                converted = re.findall(r"https?://[^\s]+", modal_text)
            normalized_sources = {source.rstrip("/") for source in batch}
            converted_only = [
                value for value in converted if value.rstrip(".,;)/") not in normalized_sources
            ]
            if len(converted_only) >= len(batch):
                converted = converted_only

            for index, source in enumerate(batch):
                output.append({
                    "source_url": source,
                    "affiliate_url": converted[index].rstrip(".,;)") if index < len(converted) else "",
                })
            self._close_open_modal(page)
        return output

    def convert_affiliate_links(self, links: list[str]) -> list[dict]:
        with self.lock:
            for attempt in range(2):
                try:
                    return self._convert_affiliate_links_unlocked(links)
                except PlaywrightError as error:
                    if not self._is_browser_closed_error(error):
                        raise
                    self._close_browser_unlocked()
                    if attempt == 0:
                        continue
                    raise RuntimeError(
                        "Cua so Edge da bi dong trong luc tao link Affiliate. "
                        "Hay de cua so Edge mo va bam lai tac vu."
                    ) from error
            return []

    def close(self):
        with self.lock:
            if self.context:
                self.context.close()
                self.context = None
            if self._playwright:
                self._playwright.stop()
                self._playwright = None
