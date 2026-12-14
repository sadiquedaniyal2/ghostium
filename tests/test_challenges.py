from ghostium.challenges import Challenge, Snapshot, classify


def snap(url="https://x.com/", title="", frames=(), markers=(), text=""):
    return Snapshot(url, title, tuple(frames), tuple(markers), text)


def test_clean_page():
    assert classify(snap(title="Home", text="welcome to our shop")) is None


def test_cloudflare_interstitial_and_turnstile():
    assert classify(snap(title="Just a moment...", markers=["cf-chl"])) == Challenge.CLOUDFLARE_INTERSTITIAL
    assert classify(snap(title="Just a moment...", frames=["https://challenges.cloudflare.com/cdn-cgi/..."])) == Challenge.TURNSTILE
    assert classify(snap(title="Login", markers=["cf-turnstile"])) == Challenge.TURNSTILE


def test_captcha_vendors():
    assert classify(snap(frames=["https://www.google.com/recaptcha/api2/anchor?k=1"])) == Challenge.RECAPTCHA
    assert classify(snap(frames=["https://newassets.hcaptcha.com/captcha/v1/x"])) == Challenge.HCAPTCHA
    assert classify(snap(frames=["https://geo.captcha-delivery.com/captcha/?x"])) == Challenge.DATADOME
    assert classify(snap(markers=["px-captcha"], text="press & hold")) == Challenge.PERIMETERX


def test_more_vendors():
    assert classify(snap(frames=["https://client-api.arkoselabs.com/fc/gc/?token=1"])) == Challenge.ARKOSE
    assert classify(snap(markers=["geetest"])) == Challenge.GEETEST
    assert classify(snap(markers=["aws-waf"])) == Challenge.AWS_WAF
    assert classify(snap(markers=["friendly"])) == Challenge.FRIENDLY_CAPTCHA
    assert classify(snap(markers=["image-captcha"])) == Challenge.IMAGE_CAPTCHA


def test_must_do_puzzle_visibility():
    from ghostium.challenges import Snapshot, puzzle_visible

    anchor = "https://www.google.com/recaptcha/api2/anchor?k=1"
    bframe = "https://www.google.com/recaptcha/api2/bframe?k=1"
    idle = Snapshot("u", "t", (anchor, bframe), (), "", (anchor,))           # checkbox only
    shown = Snapshot("u", "t", (anchor, bframe), (), "", (anchor, bframe))   # image puzzle open
    assert not puzzle_visible(idle) and puzzle_visible(shown)
    h = "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=challenge&id=1"
    assert puzzle_visible(Snapshot("u", "t", (h,), (), "", (h,)))


def test_must_act_decisions():
    from ghostium.challenges import Snapshot, must_act

    anchor = "https://www.google.com/recaptcha/api2/anchor?k=1&size=normal"
    rc = lambda markers: Snapshot("u", "t", (anchor,), tuple(markers), "", (anchor,))  # noqa: E731
    assert must_act(rc(["g-recaptcha", "rc-checkbox"])) == Challenge.RECAPTCHA     # unchecked checkbox: must do
    assert must_act(rc(["g-recaptcha", "rc-checkbox", "solved"])) is None           # already ticked
    invisible = "https://www.google.com/recaptcha/api2/anchor?k=1&size=invisible"
    assert must_act(Snapshot("u", "t", (invisible,), ("g-recaptcha",), "", ())) is None  # v3/invisible badge
    hc = "https://newassets.hcaptcha.com/captcha/v1/x/static/hcaptcha.html#frame=checkbox&id=1"
    assert must_act(Snapshot("u", "t", (hc,), ("h-captcha", "hc-checkbox"), "", (hc,))) == Challenge.HCAPTCHA
    ts = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/turnstile"
    assert must_act(Snapshot("u", "Login", (ts,), ("cf-turnstile", "ts-widget", "solved"), "", (ts,))) is None
    assert must_act(Snapshot("u", "Login", (ts,), ("cf-turnstile", "ts-widget"), "", (ts,))) == Challenge.TURNSTILE
    assert must_act(Snapshot("u", "Just a moment...", (), ("cf-chl",), "", ())) == Challenge.CLOUDFLARE_INTERSTITIAL


def test_akamai_and_generic():
    assert classify(snap(title="Access Denied", text="you don't have permission. reference #18.abc")) == Challenge.AKAMAI
    assert classify(snap(title="Oops", text="please verify you are human to continue")) == Challenge.GENERIC_BLOCK
