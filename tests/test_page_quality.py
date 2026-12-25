"""Small fictional page fragments. No browser, model, file import or network traffic."""

import unittest
from unittest.mock import patch

from jarvis.page_quality import MAX_BYTES, check

_GOOD = """<!doctype html><html lang="en"><head>
<title>Rainfall</title>
<meta name="viewport" content="width=device-width">
<meta name="description" content="A demonstration">
</head><body>
<h1><span>Rainfall</span></h1><h2>Summary</h2>
<img alt="" src="garden.svg">
<label for="area">Area</label><select id="area"><option>One</option></select>
<a href="#counts">See results</a><section id="counts"><h3>Totals</h3></section>
</body></html>"""
_CLEAR = dict(
    missing_alt=0,
    missing_labels=0,
    broken_links=0,
    duplicate_ids=0,
    missing_title=0,
    missing_lang=0,
    missing_h1=0,
    missing_viewport=0,
    missing_description=0,
    heading_skips=0,
    unclosed_tags=0,
)


class PageChecks(unittest.TestCase):
    def test_good_page_aggregates_only(self):
        result = check(_GOOD)
        self.assertEqual(result, _CLEAR)
        self.assertTrue(all(type(n) is int for n in result.values()))

    def test_empty_metadata_and_heading(self):
        result = check(
            '<html lang=" "><title>&nbsp;</title><meta name="VIEWPORT">'
            '<meta name="description" content=" "><h1>  </h1></html>'
        )
        self.assertEqual(
            result,
            dict(
                _CLEAR,
                missing_lang=1,
                missing_title=1,
                missing_viewport=1,
                missing_description=1,
                missing_h1=1,
            ),
        )

    def test_heading_jumps_only_count_upward_increases_above_one_level(self):
        page = "<h1>One</h1><h3>Deep</h3><h2>Up</h2><h5>Far</h5><h5>Same</h5>"
        self.assertEqual(check(page)["heading_skips"], 2)
        self.assertEqual(check("<h3>Introduction</h3>")["missing_h1"], 1)
        self.assertEqual(check('<h1><img alt="Introduction"></h1>')["missing_h1"], 0)

    def test_inert_or_hidden_markup_never_supplies_content(self):
        for tag in ("script", "style", "noscript", "template", "iframe", "svg"):
            with self.subTest(tag=tag):
                inner = "<title>Not the page title</title><img><input><h1>Not main</h1>"
                result = check(f"<{tag}>{inner}</{tag}><div hidden>{inner}</div>")
                self.assertEqual(result["missing_title"], 1)
                self.assertEqual(result["missing_h1"], 1)
                self.assertEqual(result["missing_alt"], 0)
                self.assertEqual(result["missing_labels"], 0)

    def test_no_resources_opened_and_no_input_echoed(self):
        markup = """<base href="https://fictional.invalid/">
        <script src="https://fictional.invalid/script.js">console.log('private draft');</script>
        <img src="file:///fictional"><a href="https://fictional.invalid/#out">Contact</a>
        <iframe src="https://fictional.invalid/"></iframe><div>private draft</div>"""
        with (
            patch("builtins.open", side_effect=AssertionError),
            patch("socket.socket", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            result = check(markup)
        self.assertEqual(result["missing_alt"], 1)
        self.assertEqual(result["broken_links"], 0)
        self.assertEqual(set(result), set(_CLEAR))
        self.assertNotIn("fictional", str(result))
        self.assertNotIn("private draft", str(result))

    def test_labels_before_after_wrapped_aria_and_mismatched(self):
        labelled = """
        <input id="after"><label for="after"><span>Name</span></label>
        <label><input type="checkbox"> Remember</label>
        <label> Nested <span><input type="checkbox"></span></label>
        <textarea aria-label="Description"></textarea>
        <select aria-labelledby="missing area"></select><span id="area">Area</span>
        <button><strong>Submit</strong></button><button><img alt="Save"></button>
        <input type="image" alt="Next"><input type="button" value="Previous">
        <input type="hidden"><input type="submit"><input type="reset">
        """
        self.assertEqual(check(labelled)["missing_labels"], 0)
        for markup in (
            '<label for="other"><input></label>',
            '<input placeholder="Not a label">',
            '<input aria-labelledby="unknown">',
            '<button aria-label=" "></button>',
            '<label for="empty"></label><input id="empty">',
            "<label><select><option>First</option></select></label>",
            "<label><textarea>Prefilled</textarea></label>",
            "<label><input></label>",
        ):
            with self.subTest(markup=markup):
                self.assertEqual(check(markup)["missing_labels"], 1)

    def test_duplicates_and_fragment_destinations(self):
        page = """
        <a href="#hash">local</a><a href="#Name">case sensitive</a>
        <area href="#hash"><a href="#legacy">old name</a><a name="legacy"></a>
        <a href="#caf%C3%A9">encoded</a><div id="café"></div>
        <a href="#going">later</a><div id="going"></div>
        <div id="name"></div><p id="name"></p><b id="name"></b>
        <a href="#"></a><a href="#top"></a><a href="#/route"></a>
        <a href="#!panel"></a><a href="other#part"></a><a href="#:~:text=item"></a>
        """
        result = check(page)
        self.assertEqual(result["broken_links"], 3)
        self.assertEqual(result["duplicate_ids"], 2)

    def test_structural_tags_only(self):
        html = "<main><section><div><p>Hello</section><ul><li>Tea<li>Coffee</ul>"
        self.assertEqual(check(html)["unclosed_tags"], 2)
        self.assertEqual(check("<html><head><title>Text</title><body><p>Hi")["unclosed_tags"], 0)

    def test_limits_and_no_input_in_errors(self):
        self.assertEqual(check("<p>" + "x" * (MAX_BYTES - 3))["missing_h1"], 1)
        for bad in (
            None,
            42,
            b"<p>",
            "",
            "private text",
            "<p>private\x00",
            "<p>private\ud800",
            "<p>private" + "x" * MAX_BYTES,
            "<p>private" + "é" * (MAX_BYTES // 2),
            "<div>" * 150,
            "<img>" * 40_000,
            "<a " + "x " * 800 + ">",
        ):
            with self.assertRaises(ValueError) as error:
                check(bad)
            self.assertNotIn("private", str(error.exception))
