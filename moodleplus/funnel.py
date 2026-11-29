"""כתובת https קבועה מבחוץ דרך Tailscale Funnel: נפתחת כשהשרת עולה ונסגרת כשהוא יורד.

הכתובת שייכת למחשב (https://<machine>.<tailnet>.ts.net), ולכן היא זהה בכל הרצה על אותו מחשב,
ומספיק לרשום אותה ב-Google פעם אחת. מחשב אחר מקבל כתובת אחרת משלו.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

# ב-Mac, כשהאפליקציה הותקנה בלי ה-CLI, הוא נמצא בתוך האפליקציה ולא ב-PATH
MAC_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


class FunnelError(RuntimeError):
    """ה-Funnel לא נפתח. ההודעה אומרת למה ומה לעשות."""


def find_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return MAC_APP_CLI if Path(MAC_APP_CLI).exists() else None


class TailscaleFunnel:
    def __init__(self, cli: str, run=subprocess.run):
        self.cli = cli
        self.run = run
        self.opened = False

    def _call(self, *args: str, timeout: float = 20):
        try:
            return self.run([self.cli, *args], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise FunnelError(f"tailscale did not respond ({err})")

    def public_url(self) -> str:
        out = self._call("status", "--json")
        try:
            status = json.loads(out.stdout or "{}")
        except ValueError:
            status = {}
        if status.get("BackendState") != "Running":
            raise FunnelError("Tailscale is not connected. Open the Tailscale app and sign in.")
        name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
        if not name:
            raise FunnelError("Tailscale has no address for this computer. Turn on MagicDNS in the Tailscale admin console.")
        return f"https://{name}"

    def open(self, port: int) -> str:
        """מפנה את הכתובת הקבועה לשרת שרץ על הפורט, ומחזיר את הכתובת."""
        url = self.public_url()
        out = self._call("funnel", "--bg", "--yes", str(port))
        if out.returncode != 0:
            detail = (out.stderr or out.stdout or "").strip()
            raise FunnelError(f"Tailscale Funnel did not open:\n{detail}")
        self.opened = True
        return url

    def close(self) -> None:
        """בלי זה הכתובת הייתה ממשיכה להפנות לשרת שכבר לא רץ."""
        if not self.opened:
            return
        self.opened = False
        try:
            self._call("funnel", "--https=443", "off", timeout=10)
        except FunnelError:
            pass


def start_funnel(port: int, *, mock_auth: bool, enabled: bool = True, find=find_cli, factory=TailscaleFunnel):
    """מחזיר (funnel, url, note). כשה-Funnel לא נפתח, funnel ו-url הם None ו-note מסביר למה."""
    if not enabled:
        return None, None, "Tailscale Funnel is off (TAILSCALE_FUNNEL=0). The site works only on this computer."
    if mock_auth:
        # עם MOCK_AUTH כל מי שיש לו את הכתובת היה נכנס בתור כל משתמש, כולל מנהל
        return None, None, (
            "Tailscale Funnel was not opened because MOCK_AUTH=1: anyone on the internet could sign in as anyone.\n"
            "   Set MOCK_AUTH=0 and GOOGLE_CLIENT_ID in .env to open the site to other devices."
        )
    cli = find()
    if cli is None:
        return None, None, "Tailscale is not installed, so the site works only on this computer. See README."
    funnel = factory(cli)
    try:
        url = funnel.open(port)
    except FunnelError as err:
        return None, None, f"{err}\n   The site works only on this computer for now."
    return funnel, url, ""
