"""Optional phone alerts through ntfy (https://ntfy.sh, or your own server)."""

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from importlib import resources

log = logging.getLogger("pipower5-monitor")

GIVE_UP = 86400  # seconds
MAX_WAIT = 300
EVENTS = {"lost": "alertLost", "back": "alertBack", "low": "alertLow"}
STYLE = {  # ntfy priority and icon
    "alertLost": ("high", "electric_plug"),
    "alertBack": ("default", "white_check_mark"),
    "alertLow": ("urgent", "low_battery"),
    "alertTest": ("default", "bell"),
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirected POST arrives as a GET: nothing is published, and the token goes elsewhere."""

    def redirect_request(self, *args):
        return None  # reported as an HTTP error


def load_texts(language):
    source = (resources.files(__package__) / "static" / "i18n.js").read_text(encoding="utf-8")
    texts = json.loads(source.split("const TEXT =", 1)[1].strip().rstrip(";"))
    if language not in texts:
        raise ValueError("language must be one of: " + ", ".join(texts))
    return texts[language]


class Notifier:
    def __init__(self, url, token="", language="en", events="lost,back,low"):
        self.url = url
        self.token = token
        self.texts = load_texts(language)
        names = {name.strip() for name in events.split(",") if name.strip()}
        if not names <= set(EVENTS):
            raise ValueError("alerts must be a list of: " + ", ".join(EVENTS))
        self.enabled = {EVENTS[name] for name in names}
        self.opener = urllib.request.build_opener(NoRedirect)
        self.first_wait = 15
        self._pending = None
        self._changed = threading.Condition()

    def start(self):
        threading.Thread(target=self._run, name="notifier", daemon=True).start()

    # --- called by the sampler: these never wait for the network ---

    def power_lost(self, since, percent):
        self._queue("alertLost", time.strftime("%H:%M", time.localtime(since)), f"{percent}%")

    def power_back(self, end, seconds, percent):
        self._queue("alertBack", time.strftime("%H:%M", time.localtime(end)), self.duration(seconds), f"{percent}%")

    def battery_low(self, percent, shutdown_percent):
        self._queue("alertLow", f"{percent}%", f"{shutdown_percent}%")

    def _queue(self, key, *values):
        if key not in self.enabled:
            if key == "alertBack":  # an alert still waiting for the network is now out of date
                with self._changed:
                    self._pending = None
                    self._changed.notify()
            return
        with self._changed:
            # Only the latest news matters if the network was down in the meantime.
            self._pending = (key, self.message(key, *values), time.monotonic())
            self._changed.notify()

    # --- text ---

    def message(self, key, *values):
        text = self.texts[key]
        for value in values:
            text = text.replace("{}", value, 1)
        return text

    def duration(self, seconds):
        t = self.texts
        if seconds < 59.5:
            return f"{round(seconds)} {t['s']}"
        minutes = round(seconds / 60)
        if minutes < 60:
            return f"{minutes} {t['m']}"
        return f"{minutes // 60} {t['h']} {minutes % 60} {t['m']}"

    # --- sending ---

    def send(self, key, text):
        priority, tag = STYLE[key]
        headers = {"Title": "PiPower 5", "Priority": priority, "Tags": tag, "User-Agent": "pipower5-monitor"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(self.url, text.encode(), headers, method="POST")
        with self.opener.open(request, timeout=10):
            pass

    def _run(self):
        wait = self.first_wait
        while True:
            with self._changed:
                while self._pending is None:
                    self._changed.wait()
                    wait = self.first_wait
                item = self._pending
            done = True
            # The address is a secret: it must not end up in the log.
            try:
                self.send(*item[:2])
                log.info("alert sent")
            except urllib.error.HTTPError as err:
                err.close()
                done = 400 <= err.code < 500 and err.code not in (408, 429)
                log.warning("alert refused by the server: HTTP %d", err.code)
            except (OSError, http.client.HTTPException) as err:
                done = isinstance(err, http.client.InvalidURL)
                log.info("alert not sent%s: %s", "" if done else " yet", type(err).__name__)
            except Exception as err:
                log.error("alert not sent: %s", type(err).__name__)
            with self._changed:
                if self._pending is not item:
                    wait = self.first_wait
                elif done or time.monotonic() - item[2] > GIVE_UP:
                    self._pending = None
                else:
                    self._changed.wait(wait)
                    # News while waiting: start again with short pauses.
                    wait = min(MAX_WAIT, wait * 2) if self._pending is item else self.first_wait
