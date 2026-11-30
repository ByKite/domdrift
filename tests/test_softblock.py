import pytest

from domdrift import check_contract, diff_snapshots, infer_html_contract, parse_html
from domdrift.softblock import detect_soft_block

CONTRACT = infer_html_contract("<main><h1>Store</h1></main>")


@pytest.mark.parametrize(("page", "vendor"), [
    ("<title>Just a moment...</title>", "Cloudflare"),
    ("<title>Attention Required! | Cloudflare</title>", "Cloudflare"),
    ('<form id="challenge-form">Please wait</form>', "Cloudflare"),
    ('<script src="/cdn-cgi/challenge-platform/run"></script>', "Cloudflare"),
    ('<div class="cf-turnstile"></div>', "Cloudflare"),
    ('<div id="cf-browser-verification">Wait</div>', "Cloudflare"),
    ('<iframe src="https://geo.captcha-delivery.com/"></iframe>', "DataDome"),
    ("<script>var dd_cid;</script>", "DataDome"),
    ('<div id="px-captcha"></div>', "PerimeterX"),
    ('<script src="/_Incapsula_Resource"></script>', "Imperva"),
    ("<h1>Access Denied</h1>Reference #38.004", "Akamai"),
    ("<title>429 Too Many Requests</title>", "generic"),
    ("<p>Rate limit exceeded. Retry later.</p>", "generic"),
    ("<title>Robot Check</title>", "generic"),
    ('<div class="h-captcha"></div><script src="/hcaptcha.js"></script>', "hCaptcha"),
    ('<div class="h-captcha"></div>', "hCaptcha"),
    ('<div class="g-recaptcha">Verify you are human</div>', "reCAPTCHA"),
    ("<main>Sign in to continue</main>", "generic"),
    ("<main>Subscribe to read this article</main>", "generic"),
    ('<div id="__next"></div><script src="main.js"></script>', "CSR"),
])
def test_block_precedes_drift(page, vendor):
    result = check_contract(CONTRACT, page)
    assert (result.exit_code, result.status, result.soft_block.vendor) == (3, "soft_block", vendor)
    assert result.candidates == []
    assert check_contract(CONTRACT, page, no_soft_block=True).exit_code == 2


def test_passive_widget_and_insights_on_real_content():
    base = "<main><h1>Store</h1>" + "<article><a>Item</a></article>" * 15 + "</main>"
    scripts = ('<footer><div class="grecaptcha-badge"></div>'
               '<script src="/recaptcha/api.js"></script>'
               '<script src="https://static.cloudflareinsights.com/beacon.min.js"></script></footer>')
    assert check_contract(infer_html_contract(base), base + scripts).exit_code == 0


@pytest.mark.parametrize("base", [
    "<main><h1>Opening hours</h1><p>Mon-Fri 9 to 5</p></main>",
    '<form><label>Email <input name="email"></label><button>Subscribe</button></form>',
])
def test_passive_captcha_on_short_content(base):
    footer = '<footer><span class="grecaptcha-badge"></span><script src="/recaptcha.js"></script></footer>'
    assert check_contract(infer_html_contract(base), base + footer).exit_code == 0


def test_explicit_cloudflare_title_with_long_help_text():
    page = "<title>Just a moment...</title><main>" + "Checking your browser. " * 30 + "</main>"
    assert check_contract(CONTRACT, page).exit_code == 3


def test_mount_alone_is_insufficient():
    for page in ('<div id="root"></div>', '<div id="app">Home</div><script></script>',
                 '<div id="app"></div><template><script src="/captcha.js"></script></template>',
                 '<div id="app"></div><script type="application/ld+json">{"brand":"DataDome"}</script>',
                 '<div id="root"></div><script src="app.js"></script><aside>' + "Details " * 12 + "</aside>"):
        assert detect_soft_block(page, parse_html(page)) is None


def test_json_receives_html_gate():
    page = "<title>Just a moment...</title>"
    assert diff_snapshots("not even a valid baseline", page, fmt="json").exit_code == 3
