"""Download today's Zhihu hot list and save it as a benchmark corpus file.

Writes entries in the same layout as ``data/corpus/news.txt``: a ``链接：``
line with the question URL, then the question title and the top answer's
body text.

The hot list comes from a third-party aggregation API (no login needed).
The full answer bodies are rendered by a real Chromium (Playwright) with a
small stealth init script. Zhihu gates its detail pages behind a JS
challenge (``__zse_ck`` / ``x-zse-96``) and a login wall for plain HTTP
clients, so a browser is the reliable way to read the answer text.

On Linux without an X server the script re-executes itself under
``xvfb-run`` automatically (headed Chromium is much less likely to be
flagged than headless Chromium). If Playwright or Xvfb is unavailable, or a
page cannot be rendered, the script falls back to the hot-list excerpt, so
it always produces a usable corpus.

Usage (from repository root):

  python scripts/download_zhihu_hotlist.py
  python scripts/download_zhihu_hotlist.py --limit 30 --delay 1.5
  python scripts/download_zhihu_hotlist.py --excerpt-only
  xvfb-run -a python scripts/download_zhihu_hotlist.py   # explicit Xvfb

Requires: pip install playwright && playwright install chromium
          Linux without a desktop: apt install xvfb
"""

import argparse
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

DEFAULT_API = "https://uapis.cn/api/v1/misc/hotboard?type=zhihu"
ROOT = Path(__file__).resolve().parent.parent

_TAG_RE = re.compile(r"<[^>]+>")
_QID_RE = re.compile(r"/question/(\d+)")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# Small stealth shim: Zhihu checks navigator.webdriver and a few other
# automation fingerprints before serving the answer DOM.
_STEALTH_JS = r"""
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
Object.defineProperty(navigator, 'pdfViewerEnabled', { get: () => true });
window.chrome = { runtime: {} };
"""

# Expand "显示全部" / "展开" buttons so the answer body is not truncated.
_EXPAND_JS = r"""() => {
  let n = 0;
  document.querySelectorAll('.ContentItem-expandButton, .RichContent-inner button').forEach((b) => {
    const t = (b.innerText || '').trim();
    if (t.includes('显示全部') || t.includes('展开')) {
      b.click();
      n++;
    }
  });
  return n;
}"""

# Prefer a real answer over the question description / feed cards.
_EXTRACT_JS = r"""() => {
  const selectors = [
    '.AnswerItem .RichContent-inner',
    '.List-item .RichContent-inner',
    '.RichContent-inner',
    '.RichText'
  ];
  for (const selector of selectors) {
    for (const el of document.querySelectorAll(selector)) {
      const text = (el.innerText || '').trim();
      if (text.length > 20) return text;
    }
  }
  return '';
}"""

_UI_LINES = {
    "显示全部", "收起", "分享", "收藏", "喜欢", "添加评论", "回复",
    "举报", "发布", "编辑", "关注", "取消关注", "赞同", "反对",
}
_UI_PREFIX_RE = re.compile(r"^(发布于|编辑于|更新于|赞同\s*\d|评论\s*\d|IP 属地)")


def _ssl_context():
    ctx = __import__("ssl").create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = __import__("ssl").CERT_NONE
    return ctx


def _opener(proxy: str = ""):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    handlers.append(urllib.request.HTTPSHandler(context=_ssl_context()))
    return urllib.request.build_opener(*handlers)


def _fetch_json(url: str, proxy: str = "", timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _opener(proxy).open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _clean(text: str) -> str:
    """Collapse a short title/excerpt to one line."""
    text = html.unescape(_TAG_RE.sub("", text or ""))
    return re.sub(r"\s+", " ", text).strip()


def _clean_body(text: str) -> str:
    """Keep paragraph breaks in answer bodies, drop Zhihu UI lines."""
    text = html.unescape(text or "")
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        line = re.sub(r"\s*(显示全部|收起)$", "", line).strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if line in _UI_LINES or _UI_PREFIX_RE.match(line):
            continue
        lines.append(line)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def download(limit: int = 30, api: str = DEFAULT_API, proxy: str = "") -> list:
    payload = _fetch_json(api, proxy=proxy)
    rows = payload.get("list", [])
    if not isinstance(rows, list):
        raise RuntimeError("unexpected payload from API: missing 'list'")
    return rows[:limit]


def _ensure_display() -> bool:
    """Re-exec under xvfb-run when running without an X server.

    Headless Chromium is detected by Zhihu and gets a login wall; headed
    Chromium inside Xvfb renders the normal question page. Returns False if
    no X server and no xvfb-run are available.
    """
    if os.environ.get("DISPLAY") or os.environ.get("_ZHIHU_XVFB_WRAPPED"):
        return True
    xvfb_run = shutil.which("xvfb-run")
    if not xvfb_run:
        return False
    os.environ["_ZHIHU_XVFB_WRAPPED"] = "1"
    try:
        os.execv(xvfb_run, [xvfb_run, "-a", sys.executable, os.path.abspath(__file__), *sys.argv[1:]])
    except OSError as e:
        os.environ.pop("_ZHIHU_XVFB_WRAPPED", None)
        print(f"warning: failed to start xvfb-run: {e}", file=sys.stderr)
        return False
    return True  # unreachable


class _ZhihuBrowser:
    """Stealth Chromium session used to render question pages and read answers."""

    def __init__(self, proxy: str = "", headless: bool = False):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright()
        self._playwright = self._pw.start()
        launch_kwargs = {
            "headless": headless,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if proxy:
            launch_kwargs["proxy"] = {"server": proxy}
        self._browser = self._playwright.chromium.launch(**launch_kwargs)
        self._context = self._browser.new_context(
            user_agent=UA,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            viewport={"width": 1600, "height": 900},
        )
        self._context.add_init_script(_STEALTH_JS)

    def fetch_top_answer(self, qid: str, timeout: int = 45) -> str:
        page = self._context.new_page()
        try:
            for attempt in range(2):
                try:
                    page.goto(
                        f"https://www.zhihu.com/question/{qid}",
                        timeout=timeout * 1000,
                        wait_until="domcontentloaded",
                    )
                    page.wait_for_selector(".RichContent-inner", timeout=25_000)
                    break
                except Exception as e:
                    if attempt == 1:
                        print(f"  [skip] {qid}: {e}", file=sys.stderr)
                        return ""
                    # A challenge page sometimes resolves after a short wait.
                    page.wait_for_timeout(1500)
            try:
                if page.evaluate(_EXPAND_JS):
                    page.wait_for_timeout(400)
            except Exception:
                pass
            return _clean_body(page.evaluate(_EXTRACT_JS))
        finally:
            page.close()

    def close(self) -> None:
        try:
            self._context.close()
        finally:
            self._playwright.stop()


def write_corpus(rows: list, out: Path, browser: "_ZhihuBrowser | None" = None, delay: float = 1.5) -> int:
    lines = []
    fetched = 0
    total = len(rows)
    for i, item in enumerate(rows):
        url = item.get("url", "")
        title = _clean(item.get("title", ""))
        desc = _clean((item.get("extra") or {}).get("desc", ""))
        lines.append(f"链接：{url}")
        if title:
            lines.append(title)

        body = ""
        if browser:
            m = _QID_RE.search(url)
            if m:
                body = browser.fetch_top_answer(m.group(1))
        if body:
            fetched += 1
            lines.append(body)
            print(f"  [{i + 1}/{total}] 正文 {len(body)} 字")
        elif desc:
            lines.append(desc)
            print(f"  [{i + 1}/{total}] 仅热榜摘要")
        else:
            print(f"  [{i + 1}/{total}] 无正文")

        if i < total - 1 and delay:
            time.sleep(delay)
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"fetched full bodies for {fetched}/{total} items (others use hot-list excerpt)")
    return len(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Download today's Zhihu hot list as a corpus file")
    parser.add_argument("--limit", type=int, default=30, help="how many hot-list items to fetch (default: 30)")
    parser.add_argument("--out", type=Path, default=None, help="output .txt path (default: data/corpus/zhihu_hotlist_YYYY-MM-DD.txt)")
    parser.add_argument("--api", default=DEFAULT_API, help="hot-list API URL (default: %(default)s)")
    parser.add_argument("--proxy", default=None, help="proxy for all requests, e.g. http://127.0.0.1:7890 (or set ALL_PROXY)")
    parser.add_argument("--delay", type=float, default=1.5, help="extra seconds to wait between questions (default: 1.5)")
    parser.add_argument("--timeout", type=int, default=45, help="page load timeout in seconds (default: 45)")
    parser.add_argument("--headless", action="store_true", help="run Chromium headless (may hit Zhihu's login wall)")
    parser.add_argument("--excerpt-only", action="store_true", help="skip the browser and only use hot-list title/excerpt")
    args = parser.parse_args(argv)

    proxy = args.proxy or os.environ.get("ALL_PROXY") or os.environ.get("HTTPS_PROXY") or ""
    if args.out is None:
        args.out = ROOT / "data" / "corpus" / f"zhihu_hotlist_{date.today().isoformat()}.txt"

    if not args.excerpt_only and not args.headless:
        if not _ensure_display():
            print("warning: no DISPLAY and xvfb-run not found; trying headless Chromium "
                  "(may hit Zhihu's login wall)", file=sys.stderr)
            args.headless = True

    rows = download(limit=args.limit, api=args.api, proxy=proxy)
    if not rows:
        print("no items returned by API", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)

    browser = None
    if not args.excerpt_only:
        try:
            browser = _ZhihuBrowser(proxy=proxy, headless=args.headless)
        except ImportError:
            print("warning: playwright is not installed "
                  "(pip install playwright && playwright install chromium); "
                  "hot-list excerpt only", file=sys.stderr)
        except Exception as e:
            print(f"warning: cannot start Chromium ({e}); hot-list excerpt only", file=sys.stderr)

    try:
        n_lines = write_corpus(rows, args.out, browser=browser, delay=args.delay)
    finally:
        if browser:
            browser.close()
    print(f"wrote {len(rows)} hot-list items ({n_lines} lines) -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
