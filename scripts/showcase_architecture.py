"""Render the public architecture diagram with text, paths and shapes only."""

from html import escape
from xml.etree import ElementTree

# Use the same visual vocabulary as the application, with paths in a 24-unit box.
ICONS = {
    "inbox": "M2 13 6 4h12l4 9v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM2 13h6l1.5 3h5l1.5-3h6",
    "index": "M3 4h4v16H3zM10 4v16m4-15 4-1 4 15-4 1z",
    "chat": "M21 11.5a9 9 0 0 1-12.8 8.2L3 21l1.3-5.3A9 9 0 1 1 21 11.5ZM8 10h8M8 14h5",
    "memory": "M12 2L3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6",
    "training": "M2 9 12 4l10 5-10 5ZM6 11v6q6 5 12 0v-6m4-2v7",
    "agents": "M8 7h8M5 10v5m14-5v5M2 4h6v6H2zM16 4h6v6h-6zM2 15h6v5H2zM16 15h6v5h-6zM8 17h8",
    "worker": "M2 4h15v12H2zM9 16v4M4 20h10M18 9h5v11h-5z",
}
BLUE = "#91baff"
MINT = "#68e0c4"
PURPLE = "#c4a8ff"


def panel(x, y, width, icon, title, first, second, color, fill):
    return f"""<g transform="translate({x} {y})">
 <rect width="{width}" height="158" rx="18" fill="{fill}" stroke="{color}" stroke-opacity=".28"/>
 <rect x="24" y="21" width="42" height="42" rx="12" fill="{color}" fill-opacity=".12"/>
 <path transform="translate(33 30)" stroke="{color}" stroke-width="1.85" fill="none"
       stroke-linejoin="round" stroke-linecap="round" d="{ICONS[icon]}"/>
 <text x="80" y="51" font-size="25" font-weight="700" fill="#f5f8ff">{escape(title)}</text>
 <text x="26" y="98">{escape(first)}</text>
 <text x="26" y="128">{escape(second)}</text>
</g>"""


def diagram():
    local = [
        panel(
            92,
            244,
            406,
            "inbox",
            "JarvisInbox",
            "Add archives and documents.",
            "SHA-256 detects repeated files.",
            BLUE,
            "#15223d",
        ),
        panel(
            565,
            244,
            406,
            "index",
            "Local library",
            "Search the SQLite index by text.",
            "Check the sender and source.",
            BLUE,
            "#15223d",
        ),
        panel(
            1038,
            244,
            406,
            "chat",
            "Local chat",
            "Ask about relevant excerpts.",
            "Inspect the answer’s citations.",
            BLUE,
            "#15223d",
        ),
        panel(
            92,
            484,
            650,
            "memory",
            "Reviewed memory",
            "Check the quote and approve the suggested fact.",
            "Future chats can recall it without training a model.",
            PURPLE,
            "#211f3b",
        ),
        panel(
            794,
            484,
            650,
            "training",
            "Optional training",
            "Review examples and hold out entire conversations.",
            "Test the adapter before deciding whether to use it.",
            PURPLE,
            "#211f3b",
        ),
        panel(
            92,
            781,
            650,
            "agents",
            "Separate agent task",
            "Choose a recipient and review the task before sending.",
            "Review mode also shares the laptop’s draft.",
            MINT,
            "#0e2930",
        ),
        panel(
            794,
            781,
            650,
            "worker",
            "Paired PC or phone",
            "The worker returns its answer to the laptop.",
            "Workspace actions require local approval.",
            MINT,
            "#0e2930",
        ),
    ]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1536" height="1024"
 viewBox="0 0 1536 1024" role="img" aria-labelledby="title desc">
<title id="title">How JARVIS Local uses your files</title>
<desc id="desc">Archives feed a local searchable library. Chat uses relevant excerpts.
Memory approval and training are separate decisions. Optional agents receive a separate
task and, in review mode, a draft. Your inbox is not automatically sent to them.</desc>
<defs>
 <linearGradient id="night" x1="0" y1="1" x2="1" y2="0">
  <stop stop-color="#0c1e2c"/><stop offset=".52" stop-color="#0a1020"/>
  <stop offset="1" stop-color="#1e2850"/>
 </linearGradient>
 <pattern id="dots" width="24" height="24" patternUnits="userSpaceOnUse">
  <circle cx="5" cy="5" r="1.3" fill="#aac8ff" opacity=".25"/>
 </pattern>
</defs>
<rect width="1536" height="1024" rx="26" fill="url(#night)"/>
<rect x="1100" y="22" width="385" height="104" fill="url(#dots)"/>
<g font-family="Lato, Arial, sans-serif" font-size="20" fill="#cad8ef">
 <text x="56" y="55" fill="{MINT}" font-size="15" font-weight="700" letter-spacing="3">JARVIS LOCAL  /  ARCHITECTURE</text>
 <text x="54" y="114" fill="#f4f7ff" font-size="49" font-weight="700" letter-spacing="-1.3">How JARVIS uses your files</text>
 <rect x="54" y="154" width="1428" height="526" rx="26" fill="#0b1324" stroke="#344969"/>
 <rect x="54" y="705" width="1428" height="274" rx="26" fill="#0b1925" stroke="#306565" stroke-dasharray="8 6"/>
 <g font-size="16" font-weight="700" letter-spacing="2.5">
  <text x="94" y="207" fill="{BLUE}">ON YOUR COMPUTER</text>
  <text x="94" y="750" fill="{MINT}">OPTIONAL  /  OTHER DEVICES</text>
 </g>
 <g font-size="18" text-anchor="end">
  <text x="1440" y="207">Text search works without a model.</text>
  <text x="1440" y="750">The inbox stays on your computer.</text>
 </g>
 <g fill="none" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">
  <path d="M512 323h39m-10-10 10 10-10 10M985 323h39m-10-10 10 10-10 10" stroke="{BLUE}"/>
  <path d="M768 402v37H431q-14 0-14 14v18m-9-9 9 9 9-9M768 439h337q14 0 14 14v18m-9-9 9 9 9-9" stroke="{PURPLE}"/>
  <path d="M752 851h32m-8-8 8 8-8 8M784 872h-32m8-8-8 8 8 8" stroke="{MINT}"/>
 </g>
 <circle cx="768" cy="439" r="5" fill="{PURPLE}"/>
 {chr(10).join(local)}
</g>
</svg>
"""


def render_architecture(browser, output):
    svg = diagram()
    ElementTree.fromstring(svg)
    (output / "architecture.svg").write_text(svg, encoding="utf-8")
    page = browser.new_page(viewport={"width": 1536, "height": 1024}, java_script_enabled=False)
    try:
        page.set_content('<!doctype html><body style="margin:0;background:#091225">' + svg)
        page.screenshot(path=output / "architecture.png")
    finally:
        page.close()
