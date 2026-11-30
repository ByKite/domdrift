import pytest

from domdrift import SelectorSyntaxError, parse_html, query_selector_all
from domdrift.dom import VOID


def test_void_tags_do_not_own_following_siblings():
    root = parse_html("<main>" + "".join(f"<{tag}><b/>" for tag in VOID) + "</main>")
    assert len(query_selector_all(root, "main > b")) == len(VOID)
    assert all(not node.children for node in root.children[0].children)


def test_scoped_implicit_closing_and_stray_tags():
    root = parse_html("<ul><li>outer<ul><li>inner<li>second</ul>tail<li>end</ul></stray>"
                      "<p>one<em>x<p>two<table><tr><th>A<td>B<tr><td>C</table><footer/>")
    assert [n.text_content() for n in query_selector_all(root, "ul > li")] == [
        "outer inner second tail", "inner", "second", "end",
    ]
    assert [n.text_content() for n in query_selector_all(root, "p")] == ["one x", "two"]
    assert [n.text_content() for n in query_selector_all(root, "table > tr")] == ["A B", "C"]
    assert len(query_selector_all(root, "th + td")) == 1
    assert root.children[-1].tag == "footer"


def test_visible_text_in_document_order():
    root = parse_html("<p>A <i>B</i> C<script>X</script><svg>X</svg><noscript>X</noscript>"
                      "<style>X</style><template><b>X</b></template> D</p>")
    assert root.text_content() == "A B C D"


PAGE = """<main id="catalog"><ul>
  <li id="a" class="item active" lang="en-GB" data-name="Blue, sky"><b> First, Product </b>
  <li id="b" class="item" lang="en"><b>Second</b>
  <li id="c" class="item retired"><span>Third</span>
  <li id="d" class="item"><b>Fourth</b>
</ul></main>"""


@pytest.mark.parametrize(("selector", "ids"), [
    ("main#catalog > ul li.item.active", "a"),
    ("[lang]", "ab"), ("[lang=en]", "b"), ("[lang^='en-']", "a"),
    ('[data-name$="sky"]', "a"), ('[data-name*="ue, s"]', "a"), ("[class~=item]", "abcd"),
    ("[lang|=en]", "ab"), (".item + .retired", "c"), ("#a ~ li", "bcd"),
    ("li:first-child", "a"), ("li:last-child", "d"), ("li:nth-child(odd)", "ac"),
    ("li:nth-child(even)", "bd"), ("li:nth-child(2)", "b"), ("li:nth-child(2n + 1)", "ac"),
    ("li:nth-child(-n + 2)", "ab"), ("li:nth-child(n-1)", "abcd"), ("li:nth-child(0n+4)", "d"),
    ("li:not(li.retired)", "abd"), ("li:has(> b:contains('FIRST, product'))", "a"),
    ("li:has(span)", "c"), ("li:has(+ li.retired)", "b"), ("li:has(~ .retired)", "ab"),
    ('#d, [data-name="Blue, sky"], li:contains("first, product")', "ad"),
    ("li:has(+ li > span)", "b"), ("*[lang]:not([lang='en'])", "a"),
])
def test_selectors(selector, ids):
    assert "".join(n.id for n in query_selector_all(parse_html(PAGE), selector)) == ids


@pytest.mark.parametrize("expr", ["", " ", "main >", "> div", "div,", "div,,p", "[a==y]",
                                   "[q='x]", "p:nonsense", ":not(div > b)", ":has(>)", "a+~b",
                                   ":nth-child(3.2)", ":nth-child(n4)", "#", ":contains(unquoted)"])
def test_invalid_selector_even_on_empty_document(expr):
    with pytest.raises(SelectorSyntaxError):
        query_selector_all(parse_html(""), expr)
