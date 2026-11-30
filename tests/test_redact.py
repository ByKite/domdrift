from domdrift import (
    check_contract,
    format_repair_bundle,
    infer_html_contract,
    redact_attrs,
    redact_text,
)


def tokens():
    return ["sk-" + "test" * 6, "ghp_" + "x" * 22, "AKIA" + "0" * 16,
            "xoxb-" + "example-000", "Bearer " + "a" * 16]


def test_pii_and_credentials_before_truncation():
    jwt = "eyJ" + "abc.def.ghi"
    assert redact_text("foo+tag@example.org\n\t" + jwt) == "[EMAIL] [JWT]"
    for token in tokens():
        assert redact_text(token, 8) == "[SECRET]"
    assert redact_text("Cookie: first=a; second=b\nNext") == "Cookie: [REDACTED] Next"
    assert redact_text(" some\n long \t words ", 9) == "some l..."


def test_url_query_and_attributes():
    keys = ["token", "api_key", "apikey", "key", "secret", "sig", "signature", "session",
            "sessionid", "auth", "code", "nonce", "csrf", "password", "passwd",
            "access_token", "refresh_token"]
    for attr in ("href", "src", "action"):
        for key in keys:
            url = f"https://example.org/x?a=1&{key}=private&show=yes"
            expected = url.replace("private", "[REDACTED]")
            assert redact_text(url) == expected
            assert redact_attrs("a", {attr: url}) == {attr: expected}
    assert redact_text("at data:image/png;base64,abcd") == "at data:[REDACTED]"
    for kind in ("password", "hidden"):
        attrs = redact_attrs("input", {"type": kind, "value": "private", "name": "csrf",
                                       "nonce": "private", "onclick": "code()", "style": "color:red"})
        assert attrs == {"type": kind, "value": "[REDACTED]", "name": "csrf", "nonce": "[REDACTED]"}


def test_no_secret_in_any_rendered_evidence():
    contract = infer_html_contract("<main><p class='old'>12</p></main>",
                                   {"reader@example.org": "main > .old"})
    marker = "private-canary"
    dirty = (f'<main><a href="/?api_key={marker}">reader@example.org</a>'
             f'<input type=hidden value="{marker}" name=csrf><img src="data:image/png,{marker}">'
             f'<div data-testid="{tokens()[0]}" class="{tokens()[2]}">{tokens()[1]}</div></main>')
    result = check_contract(contract, dirty)
    for fmt in ("json", "text"):
        report = format_repair_bundle(result, 2048, fmt)
        assert "[EMAIL]" in report
        for value in [marker, *tokens(), "reader@example.org", "data:image"]:
            assert value not in report


def test_attribute_value_in_broken_user_selector_is_redacted():
    marker = "private-canary"
    contract = infer_html_contract(f'<input value="{marker}">', {"input": f'[value="{marker}"]'})
    assert marker not in format_repair_bundle(check_contract(contract, "<div></div>"), fmt="json")


def test_sensitive_selector_and_multitoken_class():
    private = "opaque" * 4
    assert private not in redact_text(f'[data-api-key="{private}"]')
    contract = infer_html_contract("<p class=old>1</p>", {"price": ".old"})
    result = check_contract(contract, f'<p class="Bearer {private}">1</p>')
    assert private not in format_repair_bundle(result, fmt="json")
