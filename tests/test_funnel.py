import json
import subprocess

from moodleplus.funnel import FunnelError, TailscaleFunnel, start_funnel

RUNNING = json.dumps({"BackendState": "Running", "Self": {"DNSName": "my-pc.tail123.ts.net."}})


class FakeTailscale:
    """מחליף את subprocess.run: זוכר את הפקודות ומחזיר תשובות מוכנות."""

    def __init__(self, status=RUNNING, funnel_code=0, funnel_err=""):
        self.status, self.funnel_code, self.funnel_err = status, funnel_code, funnel_err
        self.calls = []

    def __call__(self, cmd, **_kw):
        self.calls.append(cmd[1:])
        if cmd[1] == "status":
            return subprocess.CompletedProcess(cmd, 0, self.status, "")
        return subprocess.CompletedProcess(cmd, self.funnel_code, "", self.funnel_err)


def test_open_points_the_machine_address_at_the_port():
    fake = FakeTailscale()
    funnel = TailscaleFunnel("tailscale", run=fake)
    assert funnel.open(5001) == "https://my-pc.tail123.ts.net"
    assert ["funnel", "--bg", "--yes", "5001"] in fake.calls


def test_close_turns_the_funnel_off_once():
    fake = FakeTailscale()
    funnel = TailscaleFunnel("tailscale", run=fake)
    funnel.open(5001)
    funnel.close()
    funnel.close()
    assert fake.calls.count(["funnel", "--https=443", "off"]) == 1


def test_close_without_open_does_nothing():
    fake = FakeTailscale()
    TailscaleFunnel("tailscale", run=fake).close()
    assert fake.calls == []


def test_not_signed_in_is_explained():
    fake = FakeTailscale(status=json.dumps({"BackendState": "NeedsLogin"}))
    funnel = TailscaleFunnel("tailscale", run=fake)
    try:
        funnel.open(5001)
    except FunnelError as err:
        assert "sign in" in str(err)
    else:
        raise AssertionError("expected FunnelError")
    assert not any(c[0] == "funnel" for c in fake.calls)


def test_funnel_refused_shows_tailscale_message():
    fake = FakeTailscale(funnel_code=1, funnel_err="Funnel not available; add the funnel attribute")
    funnel = TailscaleFunnel("tailscale", run=fake)
    try:
        funnel.open(5001)
    except FunnelError as err:
        assert "funnel attribute" in str(err)
    else:
        raise AssertionError("expected FunnelError")
    assert funnel.opened is False


def test_mock_auth_keeps_the_site_off_the_internet():
    fake = FakeTailscale()
    funnel, url, note = start_funnel(5001, mock_auth=True, find=lambda: "tailscale",
                                     factory=lambda cli: TailscaleFunnel(cli, run=fake))
    assert funnel is None and url is None and "MOCK_AUTH" in note
    assert fake.calls == []


def test_without_tailscale_the_site_stays_local():
    funnel, url, note = start_funnel(5001, mock_auth=False, find=lambda: None)
    assert funnel is None and "not installed" in note


def test_disabled_by_setting():
    funnel, url, note = start_funnel(5001, mock_auth=False, enabled=False, find=lambda: "tailscale")
    assert funnel is None and "TAILSCALE_FUNNEL=0" in note


def test_opens_with_google_sign_in():
    fake = FakeTailscale()
    funnel, url, note = start_funnel(5001, mock_auth=False, find=lambda: "tailscale",
                                     factory=lambda cli: TailscaleFunnel(cli, run=fake))
    assert url == "https://my-pc.tail123.ts.net" and note == ""
