import json

import pytest

from domdrift import (
    check_contract,
    format_repair_bundle,
    infer_contract,
    infer_html_contract,
    infer_json_contract,
)

OLD = '<main><ul class="product-grid">' + (
    '<li class="product-card css-1a2b3c md:p-2"><h2>Hat</h2>'
    '<a href="/hat">Details</a><span class="price-tag">$12</span></li>' * 12
) + "</ul></main>"
NEW = '<main><ul class="product-grid">' + (
    '<article data-testid="product-card"><h2>Hat</h2><a href="/hat">Details</a>'
    '<span class="sale-price">$10</span></article>' * 12
) + "</ul></main>"
PRICE = "main > ul.product-grid > li.product-card > span.price-tag"
API = {"data": {"items": [{"unit_price": 10, "name": "Cap"}, {"unit_price": 20, "name": None}]}}


def test_html_baseline_and_inference():
    contract = infer_contract(OLD, selects={"prices": PRICE}, auto_landmarks=True)
    rules = {r["selector"]: r for r in contract["rules"]}
    assert rules[PRICE]["min_count"] == 7
    assert rules[PRICE]["min_non_empty_ratio"] == 0.8
    assert {"main", "li.product-card", "li.product-card h2", "li.product-card a[href]",
            "li.product-card .price-tag"} <= rules.keys()
    assert rules["li.product-card a[href]"]["required_attr"] == "href"
    assert not any("css-" in selector or "md:" in selector for selector in rules)
    assert check_contract(contract, OLD).exit_code == 0
    with pytest.raises(ValueError, match="Baseline selector"):
        infer_html_contract(OLD, {"typo": ".does-not-exist"})


def test_redesign_diagnosis_is_scoped_and_ranked():
    contract = infer_html_contract(OLD, {"prices": PRICE})
    result = check_contract(contract, NEW + '<aside><p class="price-tag">Unrelated</p></aside>')
    assert (result.status, result.exit_code) == ("drift", 2)
    assert result.survivors == [{"selector": "main > ul.product-grid", "count": 1,
                                 "broken": "li.product-card"}]
    first = result.candidates[0]
    assert first == {"selector": 'main > ul.product-grid > [data-testid="product-card"] > .sale-price',
                     "count": 12}
    assert check_contract(infer_html_contract(NEW, {"price": first["selector"]}), NEW).exit_code == 0
    assert sum("x12" in line for line in result.skeleton) == 1
    assert sum(".sale-price" in line for line in result.skeleton) == 1


def test_grouped_selection_accepts_its_own_baseline():
    raw = '<h1>Index</h1><a href="/items">Items</a>'
    contract = infer_html_contract(raw, {"titles and links": "h1, a[href]"})
    assert contract["rules"][0]["required_attr"] is None
    assert check_contract(contract, raw).exit_code == 0


def test_inference_ignores_indentation_for_structural_rules():
    raw = '<main>\n  <div class="item">Hat</div>\n</main>'
    contract = infer_html_contract(raw)
    assert contract["rules"][0]["min_non_empty_ratio"] == 0


def test_semantic_attribute_field_still_checks_visible_text():
    selector = '[itemprop="price"]'
    contract = infer_html_contract('<span itemprop="price">12</span>', {"price": selector})
    assert check_contract(contract, '<span itemprop="price"></span>').exit_code == 2


def test_repeated_items_keep_semantic_classes_after_long_utility_list():
    classes = "css-fixture " * 16 + "product-card"
    raw = '<main>' + f'<div class="{classes}"><span class="inline price">12</span></div>' * 3 + '</main>'
    selectors = {r["selector"] for r in infer_html_contract(raw)["rules"]}
    assert "div.product-card .price" in selectors


def test_replacement_after_new_wrapper():
    raw = '<main><span class="price-tag">12</span></main>'
    contract = infer_html_contract(raw, {"price": "main > .price-tag"})
    new = '<main><section><span class="sale-price">10</span></section></main>'
    result = check_contract(contract, new)
    assert result.candidates[0] == {"selector": "main .sale-price", "count": 1}


def test_byte_ceiling_with_large_noisy_html_and_unicode():
    contract = infer_html_contract(OLD, {"价格📦" * 40: PRICE})
    noise = "<aside>" + '<p data-testid="debug">過期記錄</p>' * 5000 + "</aside>"
    assert len(noise.encode()) > 150_000
    result = check_contract(contract, NEW + noise * 2)
    for budget in (256, 257, 350, 511, 512, 1024, 2048):
        for fmt in ("json", "text"):
            bundle = format_repair_bundle(result, budget, fmt)
            assert len(bundle.encode()) <= budget
            if fmt == "json":
                assert json.loads(bundle)["exit_code"] == 2
            else:
                assert bundle.startswith("DRIFT_DETECTED\n")
    plain = check_contract(infer_html_contract(OLD, {"prices": PRICE}), NEW + noise * 2)
    assert "sale-price" in json.loads(format_repair_bundle(plain, 512, "json"))["candidates"][0]["selector"]
    report = json.loads(format_repair_bundle(result, 512, "json"))
    assert report["survivors"][0]["broken"] == "li.product-card"
    assert "sale-price" in report["candidates"][0]["selector"]


def test_soft_block_budget_with_noisy_page_title():
    result = check_contract(infer_html_contract(OLD), "<title>Access denied" + "." * 3000 + "</title>")
    for fmt in ("text", "json"):
        bundle = format_repair_bundle(result, 256, fmt)
        assert len(bundle.encode()) <= 256 and result.exit_code == 3


def test_attr_pattern_min_max_and_ratio():
    contract = {"version": 1, "format": "html", "rules": [
        {"name": "link", "selector": "a", "required_attr": "href", "pattern": "^/",
         "min_non_empty_ratio": 0.8, "max_count": 1},
    ]}
    assert check_contract(contract, "<a href='/p'>Link</a>").exit_code == 0
    reasons = [v["reason"] for v in check_contract(contract, "<a>first</a><a>second</a>").violations]
    assert reasons == ["matched 2, need <= 1", "missing attribute href", "non-empty ratio too low",
                       "pattern mismatch"]
    assert check_contract({"version": 1, "format": "html", "rules": [
        {"name": "heading", "selector": "h1"},
    ]}, "<h1></h1>").exit_code == 2


def test_json_inference_nulls_arrays_types_and_coverage():
    baseline = json.dumps(API)
    contract = infer_json_contract(baseline)
    rules = {r["path"]: r for r in contract["rules"]}
    assert rules["$"]["type"] == "object"
    assert rules["$.data.items"]["min_items"] == 2
    assert rules["$.data.items[*].name"]["allow_null"]
    assert check_contract(contract, baseline).exit_code == 0
    for items in ([], [{"unit_price": 1, "name": "x"}],
                  [{"unit_price": False, "name": "x"}] * 2,
                  [{"unit_price": 2, "name": None}, {"name": ""}]):
        assert check_contract(contract, json.dumps({"data": {"items": items}})).exit_code == 2
    assert check_contract(contract, "<title>Just a moment...</title>").exit_code == 3


@pytest.mark.parametrize(("snapshot", "survivor"), [
    ({"data": {"items": [{"price_cents": 10, "nonce": "private"}]}}, "$.data.items[*]"),
    ({"data": {"results": [{"price_cents": 10, "nonce": "private"}], "count": 1}}, "$.data"),
])
def test_json_path_recovery_across_renamed_hops(snapshot, survivor):
    contract = infer_json_contract(json.dumps(API), {"prices": "$.data.items[*].unit_price"})
    result = check_contract(contract, json.dumps(snapshot))
    assert result.survivors[0]["path"] == survivor
    assert result.candidates[0]["path"].endswith("[*].price_cents")
    assert result.exit_code == 2
    assert "private" not in format_repair_bundle(result, fmt="json")


def test_json_type_change_with_a_compatible_sibling():
    contract = infer_json_contract('{"price": 12}', {"price": "$.price"})
    result = check_contract(contract, '{"price": "USD", "price_cents": 1200}')
    assert result.exit_code == 2
    assert result.candidates[0]["path"] == "$.price_cents"


@pytest.mark.parametrize("value", [None, False, 0, "blank", {}, [], [None, 1, 1.2, True],
                                   [{"id": 0, "extra": 1}, {"id": 1}], [[{"id": 1}]]])
def test_inferred_json_always_accepts_baseline(value):
    raw = json.dumps(value)
    assert check_contract(infer_contract(raw), raw).status == "ok"


@pytest.mark.parametrize("rule", [
    {"name": "a", "selector": ""}, {"name": "a", "selector": "div", "pattern": "["},
    {"name": "a", "selector": "a", "min_count": False},
    {"name": "a", "selector": "a", "min_count": 3, "max_count": 2},
    {"name": "a", "selector": "a", "min_non_empty_ratio": 1.5},
])
def test_bad_contract_errors_before_soft_block(rule):
    with pytest.raises(ValueError):
        check_contract({"version": 1, "format": "html", "rules": [rule]}, "<title>Robot Check</title>")


@pytest.mark.parametrize("path", ["items[*]", "$..id", "$.items[0]", "$.*", "$."])
def test_invalid_jsonpath_fails_inference(path):
    with pytest.raises(ValueError):
        infer_json_contract("[]", {"bad": path})
