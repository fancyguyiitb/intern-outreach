"""Visible-browser automation: open a posting, fill its form from a plan, submit, confirm."""
from __future__ import annotations

import html
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from . import config
from .brain import choose_option

EXTRACT_JS = (Path(__file__).parent / "extract.js").read_text(encoding="utf-8")
CLOSED_RE = re.compile(r"job not found|no longer (accepting|available|open)|position (has been|is) (filled|closed)|this job (has|is) (closed|expired)|job (is )?(closed|expired)|page not found|couldn.t find (that|this) job|posting (has been )?(removed|closed)", re.I)
SUCCESS_RE = re.compile(r"thank(s| you) for (applying|your application|submitting)|application (has been |was )?(successfully )?(submitted|received|sent)|we.ve received your application|your application (is|has been) (in|submitted|received)|successfully (applied|submitted)|application complete", re.I)
SUBMIT_RE = re.compile(r"^\s*(submit( application| your application)?|send application|apply|apply now|submit and apply)\s*$", re.I)


def ats_of(url: str) -> str:
    for k in ("ashbyhq", "greenhouse", "lever", "workable"):
        if k in url:
            return k
    return "other"


class Browser:
    def __init__(self, headless: bool = False):
        config.BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
        config.ARTIFACTS.mkdir(parents=True, exist_ok=True)
        self.pw = sync_playwright().start()
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(config.BROWSER_PROFILE), headless=headless, slow_mo=config.SLOW_MO_MS,
            viewport={"width": 1300, "height": 900}, accept_downloads=False,
        )
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self._pdf_browser = None
        self._combo_cache: dict = {}

    def close(self):
        try:
            self.ctx.close()
            if self._pdf_browser:
                self._pdf_browser.close()
            self.pw.stop()
        except Exception:
            pass

    # ------------------------------------------------------------------ navigation
    def _settle(self, timeout: int = 8000):
        try:
            self.page.wait_for_load_state("networkidle", timeout=timeout)
        except Exception:
            pass

    def _dismiss_cookies(self):
        for name in ("Accept all", "Accept All", "Accept all cookies", "Accept", "I agree", "Allow all", "Got it"):
            try:
                b = self.page.get_by_role("button", name=name, exact=True)
                if b.count() and b.first.is_visible():
                    b.first.click(timeout=1500)
                    return
            except Exception:
                pass

    def open_job(self, url: str) -> dict:
        """Load the posting, read its description, then bring up the application form."""
        p = self.page
        p.goto(url, wait_until="domcontentloaded", timeout=45000)
        self._settle()
        self._dismiss_cookies()
        body = p.inner_text("body")[:20000]
        if CLOSED_RE.search(body[:3000]) and not p.query_selector("input[type=email], input[type=file]"):
            return {"closed": True, "description": body[:2000]}
        description = body
        ats = ats_of(p.url)
        path = urlparse(p.url).path.rstrip("/")  # not the full URL: apply.workable.com contains "/apply"
        if ats == "ashbyhq" and not path.endswith("/application"):
            p.goto(p.url.split("?")[0].rstrip("/") + "/application", wait_until="domcontentloaded")
        elif ats == "lever" and not path.endswith("/apply"):
            p.goto(p.url.split("?")[0].rstrip("/") + "/apply", wait_until="domcontentloaded")
        elif ats == "workable" and not path.endswith("/apply"):
            if not self._click_text(r"apply for this job|^apply$|apply now"):
                p.goto(p.url.split("?")[0].rstrip("/") + "/apply/", wait_until="domcontentloaded")
        elif ats == "greenhouse":
            self._click_text(r"^apply( for this job| now)?$")
        self._settle()
        self._dismiss_cookies()
        try:
            p.wait_for_selector("input[type=email], input[name*=email i], input[type=file], textarea", timeout=25000)
        except Exception:
            body = p.inner_text("body")[:3000]
            return {"closed": bool(CLOSED_RE.search(body)), "no_form": True, "description": description}
        return {"closed": False, "description": description}

    def _click_text(self, pattern: str) -> bool:
        rx = re.compile(pattern, re.I)
        for role in ("button", "link"):
            try:
                loc = self.page.get_by_role(role, name=rx)
                for i in range(min(loc.count(), 4)):
                    if loc.nth(i).is_visible():
                        loc.nth(i).click(timeout=4000)
                        self._settle(5000)
                        return True
            except Exception:
                continue
        return False

    # ------------------------------------------------------------------ fields
    def fields(self) -> list[dict]:
        fs = self.page.evaluate(EXTRACT_JS)
        for f in fs:
            if f["kind"] == "combobox" and not f["options"]:
                key = (self.page.url, f["id"])
                if key not in self._combo_cache:
                    self._combo_cache[key] = self._combo_options(f["id"])
                f["options"] = self._combo_cache[key]
        return fs

    OPTION_SEL = "[role=option]:visible, [id*='-option-']:visible, [class*='select__option']:visible"

    def _menu_texts(self) -> list[str]:
        opts = self.page.locator(self.OPTION_SEL)
        out = []
        for i in range(min(opts.count(), 300)):
            try:
                out.append(opts.nth(i).inner_text(timeout=500).strip())
            except Exception:
                out.append("")
        return out

    def _close_menu(self):
        try:
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(150)
        except Exception:
            pass

    def _combo_options(self, fid) -> list[str]:
        """Open a dropdown without typing and read its options; [] for search-as-you-type widgets."""
        try:
            el = self._el(fid)
            el.scroll_into_view_if_needed(timeout=2000)
            el.click(timeout=2000)
            self.page.wait_for_timeout(450)
            texts = [t for t in self._menu_texts() if t]
        except Exception:
            texts = []
        self._close_menu()
        if not texts or any(re.search(r"no options|type to search|start typing|no results|loading", t, re.I) for t in texts[:2]):
            return []
        return list(dict.fromkeys(texts))

    def _el(self, fid):
        return self.page.locator(f'[data-ap="{fid}"]').first

    def _opt(self, gid, idx):
        return self.page.locator(f'[data-ap-group="{gid}"][data-ap-opt="{idx}"]').first

    def fill(self, item: dict, files: dict) -> bool:
        f, ans = item["field"], item["answer"]
        kind = f["kind"]
        try:
            if kind == "file":
                path = files.get(ans)
                if not path:
                    return False
                self._el(f["id"]).set_input_files(str(path))
                self.page.wait_for_timeout(1500)
                # boards that parse the resume (Lever, Workable) autofill fields when done: wait for that
                for _ in range(15):
                    if not re.search(r"analy[sz]ing (your )?resume|parsing|uploading", self.page.inner_text("body")[:20000], re.I):
                        break
                    self.page.wait_for_timeout(1000)
            elif kind in ("text", "textarea"):
                el = self._el(f["id"])
                el.scroll_into_view_if_needed(timeout=3000)
                if el.evaluate("e => e.isContentEditable"):
                    el.click()
                    self.page.keyboard.type(str(ans), delay=5)
                else:
                    el.fill(str(ans))
            elif kind == "select":
                opt = choose_option(ans, f["options"]) or ans
                self._el(f["id"]).select_option(label=opt)
            elif kind == "combobox":
                return self._combobox(f, str(ans))
            elif kind in ("radio", "buttons"):
                idx = f["options"].index(ans) if ans in f["options"] else f["options"].index(choose_option(ans, f["options"]))
                el = self._opt(f["id"], idx)
                el.scroll_into_view_if_needed(timeout=3000)
                if kind == "radio":
                    try:
                        el.check(force=True, timeout=3000)
                    except Exception:
                        el.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e).click()")
                else:
                    el.click(timeout=3000)
            elif kind == "checkbox":
                el = self._el(f["id"])
                want = str(ans).lower() in ("checked", "yes", "true", "1")
                try:
                    el.set_checked(want, force=True, timeout=3000)
                except Exception:
                    if el.is_checked() != want:
                        el.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e).click()")
            elif kind == "checkbox_group":
                for a in (ans if isinstance(ans, list) else [ans]):
                    if a in f["options"]:
                        self._opt(f["id"], f["options"].index(a)).set_checked(True, force=True, timeout=3000)
            return True
        except Exception as e:
            item["error"] = str(e).splitlines()[0][:120]
            return False

    def _combobox(self, f: dict, ans: str) -> bool:
        el = self._el(f["id"])
        el.scroll_into_view_if_needed(timeout=3000)
        # long option lists are usually search-as-you-type (schools, cities): only the first page is
        # loaded, so a miss there is not final; short lists are complete, so a miss is a real miss
        target = choose_option(ans, f["options"]) if f["options"] else None
        if f["options"] and target is None and len(f["options"]) < 40:
            raise ValueError(f"no option matches {ans!r}")
        try:
            el.click(timeout=3000)
            if el.evaluate("e => e.readOnly"):  # pick-only dropdown (Workable): no typing
                self.page.wait_for_timeout(500)
            else:
                el.fill("")
                el.type((target or ans)[:40], delay=25)
                self.page.wait_for_timeout(1200)
            texts = self._menu_texts()
            live = [t for t in texts if t and not re.search(r"no (options|results)|loading", t, re.I)]
            pick = target if target in texts else choose_option(target or ans, live)
            if pick is None and len(live) == 1:
                pick = live[0]  # a single search hit for what we typed (e.g. a city)
            if pick is None:
                raise ValueError(f"no option matches {ans!r}")
            self.page.locator(self.OPTION_SEL).nth(texts.index(pick)).click(timeout=3000)
            self.page.wait_for_timeout(300)
            return True
        except Exception:
            self._close_menu()
            try:
                if not el.evaluate("e => e.readOnly"):
                    el.fill("")
            except Exception:
                pass
            raise

    # ------------------------------------------------------------------ submit
    def captcha_present(self) -> bool:
        for fr in self.page.frames:
            u = fr.url or ""
            if re.search(r"hcaptcha\.com/captcha|recaptcha/api2/(anchor|bframe)|challenges\.cloudflare\.com", u):
                try:
                    el = fr.frame_element()
                    box = el.bounding_box()
                    if box and box["width"] > 30 and box["height"] > 30 and el.is_visible():
                        return True
                except Exception:
                    continue
        return False

    def submit_button(self):
        p = self.page
        for loc in (p.get_by_role("button", name=SUBMIT_RE), p.locator("button[type=submit], input[type=submit]")):
            for i in range(loc.count() - 1, -1, -1):
                if loc.nth(i).is_visible():
                    return loc.nth(i)
        return None

    def submit(self) -> tuple[str, str]:
        """Click submit and decide what happened: applied | invalid | captcha | unknown."""
        p = self.page
        before_url, before = p.url, p.inner_text("body")
        btn = self.submit_button()
        if btn is None:
            return "unknown", "no submit button found"
        btn.scroll_into_view_if_needed()
        btn.click(timeout=5000)
        deadline = time.time() + 20
        while time.time() < deadline:
            p.wait_for_timeout(1000)
            try:
                text = p.inner_text("body")
            except Exception:
                continue
            new = text.replace(before, "") if text.startswith(before[:200]) else text
            if SUCCESS_RE.search(new) or re.search(r"confirmation|thank|success|submitted", p.url, re.I) and p.url != before_url:
                return "applied", p.url
            if self.captcha_present():
                return "captcha", "captcha challenge shown"
        errs = p.evaluate("""() => [...document.querySelectorAll('[aria-invalid=true], [class*=error i]')]
            .filter(e => e.offsetParent && (e.innerText || e.getAttribute('aria-label') || '').trim())
            .map(e => (e.innerText || e.getAttribute('aria-label')).trim().slice(0, 100)).slice(0, 6)""")
        if errs:
            return "invalid", "; ".join(errs)
        return "unknown", "no confirmation detected"

    def screenshot(self, name: str) -> Path:
        path = config.ARTIFACTS / f"{name}.png"
        try:
            self.page.screenshot(path=str(path), full_page=True)
        except Exception:
            pass
        return path

    def text_to_pdf(self, text: str, path: Path) -> Path:
        if self._pdf_browser is None:
            self._pdf_browser = self.pw.chromium.launch(headless=True)
        pg = self._pdf_browser.new_page()
        body = "".join(f"<p>{html.escape(par)}</p>" for par in text.split("\n") if par.strip())
        pg.set_content(f"<html><body style='font-family:Georgia,serif;font-size:12pt;line-height:1.5;margin:60px'>{body}</body></html>")
        pg.pdf(path=str(path), format="A4")
        pg.close()
        return path
