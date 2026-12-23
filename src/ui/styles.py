"""Global design system — a single, polished, professional look for the app.

This module is purely cosmetic.  It exposes:

  * ``COLORS``      — design tokens reused by the custom-HTML cards and the
                      Altair chart palettes, so chrome and data stay in sync.
  * ``PIE_PALETTE`` — a harmonious categorical palette for the Coverage charts.
  * ``inject()``    — one call, at the very top of ``app.main()``, that injects
                      the global CSS.  Idempotent and additive: it only sets
                      colours, type, spacing, radius and shadow — it never hides
                      content, never repositions elements, and never touches
                      icon fonts.  Functionality is unaffected.

Design language
───────────────
  * Typeface: Inter (graceful fallback to the system sans stack).
  * Brand: a confident indigo-blue (#2E5BFF) for chrome / focus / accents.
  * Neutrals: a cool slate ramp for crisp text and soft, low-contrast borders.
  * Surfaces: white cards on a faint canvas, 14px radius, soft layered shadows.
  * Data: blue / amber / slate for device series; a 12-step categorical palette
    for area breakdowns — distinct from the brand so encodings never read as UI.
"""
from __future__ import annotations

import streamlit as st

from .. import features

# ── design tokens ─────────────────────────────────────────────────────────────
COLORS: dict[str, str] = {
    # brand
    "brand":        "#2E5BFF",
    "brand_strong": "#1E40FF",
    "brand_soft":   "#EAEEFF",
    # neutrals (cool slate ramp)
    "ink":      "#0F172A",   # strongest text / headings
    "text":     "#334155",   # body text
    "muted":    "#64748B",   # secondary text / captions
    "faint":    "#94A3B8",   # tertiary / hints
    "border":   "#E6EAF1",   # hairline borders
    "border_2": "#D7DEEA",   # stronger borders
    "surface":  "#FFFFFF",   # card background
    "canvas":   "#F7F9FC",   # page background tint
    "grid":     "#EEF2F8",   # chart gridlines
    # device series (chart encodings)
    "mobile":      "#3B82F6",
    "desktop":     "#F59E0B",
    "unspecified": "#94A3B8",
    # semantic
    "success": "#16A34A",
    "warning": "#F59E0B",
    "danger":  "#DC2626",
    # soft card tints
    "java_bg":       "#FEF6E7",   # amber (Java / Selenium)
    "testim_bg":     "#EAEEFF",   # indigo (TestIM)
    "playwright_bg": "#E7F6EE",   # green (TypeScript / Playwright)
}

# The semantic colours as TEXT.  They were chosen for bars and dots; written on
# white, the amber percentage is 2.1:1 and the green one 3.3:1 against the 4.5:1
# that small text needs — and those percentages are the figures this page is
# opened for.  Same hues, dark enough to read; the bars keep the vivid ones.
_INK = {COLORS["success"]: "#15803D",      # 5.0:1 on white
        COLORS["warning"]: "#B45309",      # 5.0:1
        COLORS["danger"]:  "#B91C1C"}      # 6.5:1


def health_ink(color: str) -> str:
    """The text version of a health colour; any other colour is returned as is."""
    return _INK.get(color, color)


# Categorical palette for area/section breakdowns (pie + bars).  Vivid yet
# harmonious and distinct from the indigo brand.  Ordered so CONSECUTIVE entries
# differ in both hue and luminance — pie/bar slices are coloured by rank order,
# so neighbours stay distinguishable (the pie also draws a surface-coloured
# stroke between slices for extra separation).
PIE_PALETTE: list[str] = [
    "#2E5BFF", "#F59E0B", "#16A34A", "#8B5CF6", "#06B6D4", "#EC4899",
    "#64748B", "#EF4444", "#14B8A6", "#6366F1", "#F97316", "#84CC16",
]


# ── global CSS ────────────────────────────────────────────────────────────────
def _dexter_css() -> str:
    """The chat panel's two buttons, sent to the page only with the assistant."""
    c = COLORS
    return f"""/* Chat input submit arrow — Dexter red (matches the FAB), the panel's primary
   action. */
[class*="st-key-ai_chat_form_"] [data-testid="stFormSubmitButton"] button {{
    background: linear-gradient(135deg, #FF6B6B 0%, #E63E3E 100%) !important;
    border: none !important;
    color: #fff !important;
    border-radius: 12px !important;
    font-weight: 700 !important;
    box-shadow: 0 2px 8px rgba(255, 75, 75, 0.30) !important;
    transition: filter .15s ease, box-shadow .15s ease !important;
}}
[class*="st-key-ai_chat_form_"] [data-testid="stFormSubmitButton"] button:hover {{
    filter: brightness(1.06) !important;
    box-shadow: 0 4px 14px rgba(255, 75, 75, 0.42) !important;
    color: #fff !important;
}}
[class*="st-key-ai_chat_form_"] [data-testid="stFormSubmitButton"] button p {{ color: #fff !important; }}

/* "Delete chat" — a quiet text link (not a chunky button), destructive-red on
   hover.  Sits in the chat header, right-aligned. */
[class*="st-key-ai_delete_chat"] button {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: {c['muted']} !important;
    font-size: 12.5px !important;
    font-weight: 600 !important;
    min-height: 0 !important;
    padding: 2px 4px !important;
    justify-content: flex-end !important;
    transition: color .15s ease !important;
}}
[class*="st-key-ai_delete_chat"] button:hover {{
    background: transparent !important;
    color: {c['danger']} !important;
    transform: none !important;
}}
[class*="st-key-ai_delete_chat"] button:active {{ background: transparent !important; }}
[class*="st-key-ai_delete_chat"] button p {{ color: inherit !important; }}
"""


def _css() -> str:
    c = COLORS
    return f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

/* One curve for everything that enters or answers a gesture: it starts fast, so
   the page reacts the moment it is touched.  Nothing here lasts 300 ms, and
   nothing moves for a reader who asked their system for less motion. */
:root {{ --ease-out: cubic-bezier(0.23, 1, 0.32, 1); }}

/* ── Typeface ──────────────────────────────────────────────────────────────
   Applied to safe text-bearing selectors only — never bare <span>/<i>, so
   Streamlit's Material icon glyphs keep their own font. */
html, body, .stApp {{
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
}}
[data-testid="stMarkdownContainer"], [data-testid="stMarkdownContainer"] *:not(code):not(pre),
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] *:not(code):not(pre),
[data-testid="stMetricValue"], [data-testid="stMetricLabel"],
[data-testid="stWidgetLabel"] *, .stButton button p, .stButton button div,
[data-testid="stTab"] [data-testid="stMarkdownContainer"],
h1, h2, h3, h4, h5, h6 {{
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif !important;
}}

/* ── Canvas & layout ──────────────────────────────────────────────────────── */
.stApp {{ background: {c['canvas']}; }}
[data-testid="stHeader"] {{ background: transparent; }}
/* Room for the scrollbar whether it is there or not: without it the whole page moved
   a few pixels sideways between a scope that scrolls and one that does not. */
[data-testid="stMain"] {{ scrollbar-gutter: stable; }}
/* The top padding is Streamlit's own header band (3.75rem): the Cloud toolbar
   (Share, ⋮) sits in it, so nothing of ours is drawn under it however narrow the
   window gets.  The page used to start 74px down only because three invisible
   elements each took a gap (below). */
.block-container {{
    max-width: 1440px;
    padding-top: 3.75rem;
    padding-bottom: 4rem;
}}

/* Elements that draw nothing still take a slot in Streamlit's flex column — and
   the 16px gap that goes with it.  Each one's gap is cancelled with an equal
   negative margin: the style sheet (and Dexter's, with its fixed button, while
   it is on) above the header, the utility bar where it is pinned over the tab row
   and so has no height of its own, and the click listener at the top of the table
   (16px above its first control). */
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] >
    [data-testid="stElementContainer"]:has([data-testid="stMarkdown"] style),
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] >
    [data-testid="stLayoutWrapper"]:has(> .st-key-ai_assistant_fab),
.st-key-bu_clicks {{
    margin-bottom: -1rem !important;
}}

/* ── Headings ─────────────────────────────────────────────────────────────── */
h1, h2, h3, h4, h5, h6 {{
    color: {c['ink']};
    letter-spacing: -0.018em;
    font-weight: 700;
}}
h1 {{ font-weight: 800; letter-spacing: -0.03em; }}

/* Body text + captions */
[data-testid="stMarkdownContainer"] p, [data-testid="stMarkdownContainer"] li {{
    color: {c['text']};
}}
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] * {{
    color: {c['muted']} !important;
}}
/* Streamlit fades captions to 60%: on top of the muted grey that is 2.3:1, a
   sentence nobody could read under every table and tile. */
[data-testid="stCaptionContainer"] {{ opacity: 1 !important; }}

/* ── Tabs — clean underline navigation ────────────────────────────────────── */
/* Streamlit 1.59 tabs: `[data-testid="stTab"]` in a `[role="tablist"]`, the
   active one with aria-selected and a `.react-aria-SelectionIndicator` child.
   (These rules targeted the old baseweb tabs until 2026-10-02, and had silently
   stopped applying.)  The label lives in a markdown <p>, which sets its own
   colour, so the colour is set on it. */
[role="tablist"] {{ gap: 2px; }}
[data-testid="stTab"] {{
    border-radius: 9px 9px 0 0;
    padding-left: 14px;
    padding-right: 14px;
    transition: background .15s ease;
}}
[data-testid="stTab"] [data-testid="stMarkdownContainer"] p {{
    color: {c['muted']};
    font-weight: 600;
    /* Emoji sit taller than the text they follow; without room of their own the
       line box crops them and the label reads as cut off. */
    line-height: 1.5;
    transition: color .15s ease;
}}
[data-testid="stTab"]:hover {{ background: {c['brand_soft']}; }}
[data-testid="stTab"]:hover [data-testid="stMarkdownContainer"] p {{ color: {c['ink']}; }}
[data-testid="stTab"][aria-selected="true"] [data-testid="stMarkdownContainer"] p {{
    color: {c['brand']};
}}
[data-testid="stTab"] .react-aria-SelectionIndicator {{
    background-color: {c['brand']} !important;
}}

/* ── Buttons ──────────────────────────────────────────────────────────────── */
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] button {{
    border-radius: 10px;
    font-weight: 600;
    border: 1px solid {c['border_2']};
    background: {c['surface']};
    color: {c['ink']};
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    transition: border-color .15s ease, box-shadow .15s ease, background .15s ease,
                transform .16s var(--ease-out);
}}
.stButton > button:hover, .stDownloadButton > button:hover, [data-testid="stFormSubmitButton"] button:hover {{
    border-color: {c['brand']};
    color: {c['brand']};
    box-shadow: 0 3px 10px rgba(46, 91, 255, 0.14);
    transform: translateY(-1px);
}}
.stButton > button:active, .stDownloadButton > button:active,
[data-testid="stFormSubmitButton"] button:active {{
    transform: scale(0.97);
}}
/* Primary-kind buttons keep the brand fill — a form's primary submit included:
   the rule above gives every form submit a white surface, and it used to win
   over `type="primary"`, leaving a form's one call to action looking like a
   secondary button. */
.stButton > button[kind="primary"],
[data-testid="stFormSubmitButton"] button[kind="primaryFormSubmit"] {{
    background: {c['brand']};
    border-color: {c['brand']};
    color: #fff;
}}
.stButton > button[kind="primary"]:hover,
[data-testid="stFormSubmitButton"] button[kind="primaryFormSubmit"]:hover {{
    background: {c['brand_strong']};
    border-color: {c['brand_strong']};
    color: #fff;
}}
/* The label is a <p>, which the global paragraph colour reaches first: slate
   text on the brand fill.  Same fix the chat submit arrow needed. */
.stButton > button[kind="primary"] p,
[data-testid="stFormSubmitButton"] button[kind="primaryFormSubmit"] p {{
    color: #fff !important;
}}
/* Tertiary buttons read as quiet text actions ("Clear result"), not as boxes. */
.stButton > button[kind="tertiary"],
.stButton > button[kind="tertiary"]:hover {{
    background: transparent;
    border-color: transparent;
    box-shadow: none;
    transform: none;
}}
.stButton > button[kind="tertiary"] p {{ color: {c['muted']} !important; }}
.stButton > button[kind="tertiary"]:hover p {{ color: {c['brand']} !important; }}

{_dexter_css() if features.AI_ASSISTANT else ''}/* ── Top bar: brand (logo, title) · scope control ────────────────────────────
   One row of chrome above the tabs.  Wraps on a narrow window instead of
   overflowing. */
.st-key-topbar, .st-key-topbar_controls {{
    flex-wrap: wrap !important;
    row-gap: 8px !important;
}}
.st-key-topbar {{ padding: 2px 0 6px; }}
.st-key-topbar [data-testid="stElementContainer"] {{ margin: 0 !important; }}
.st-key-topbar [data-testid="stSelectbox"] {{ margin: 0 !important; }}

/* ── Secondary export button (right-aligned under the summary table) ────────
   A quiet action: small, muted, brand-tinted only on hover. */
/* Summary-table CSV export — a text label sitting on the legend row, not a
   button: it is a secondary action and a filled control dominated the row. */
.st-key-summary_export button {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
    min-height: 0 !important;
    height: auto !important;
}}
.st-key-summary_export button p {{
    font-size: 12px !important;
    font-weight: 500 !important;
    color: {c['muted']} !important;
    margin: 0 !important;
}}
.st-key-summary_export button:hover {{
    transform: none !important;
    box-shadow: none !important;
}}
.st-key-summary_export button:hover p {{
    color: {c['brand']} !important;
    text-decoration: underline !important;
}}

/* The table's colour key: real dots in the real colours, not emoji. */
.rag {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    margin-right: 16px;
    font-size: 12px;
    color: {c['muted']};
    white-space: nowrap;
}}
.rag:last-child {{ margin-right: 0; }}
.rag b {{ font-weight: 600; color: {c['text']}; margin-right: 2px; }}
.rag i {{ width: 8px; height: 8px; border-radius: 50%; margin-left: 5px; }}

/* ── Utility-bar disclosures (methodology · data quality) ───────────────────
   Popover triggers rendered as plain text links: no border, no background,
   underline on hover.  They used to be full-width expanders competing with the
   numbers for attention. */
.st-key-freshness [data-testid="stPopover"] button {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
    min-height: 0 !important;
    height: auto !important;
    color: {c['muted']} !important;
    white-space: nowrap !important;
}}
/* Centre the label inside the trigger box: Streamlit's button line-height
   (1.6 × 16px) is taller than our 11px label, which parked the text ~2px below
   the row's centre line. */
.st-key-freshness [data-testid="stPopover"] button,
.st-key-summary_export button {{
    display: flex !important;
    align-items: center !important;
    line-height: 1 !important;
}}
.st-key-freshness [data-testid="stPopover"] button p {{
    font-size: 12px !important;
    color: {c['muted']} !important;
    font-weight: 500 !important;
    margin: 0 !important;
}}
.st-key-freshness [data-testid="stPopover"] button:hover p {{
    color: {c['brand']} !important;
    text-decoration: underline !important;
}}
/* The Overview trigger is a button (it opens a dialog), dressed exactly like
   the two popover links next to it. */
.st-key-freshness [class*="st-key-overview_open"] {{ width: auto !important; }}
.st-key-freshness [class*="st-key-overview_open"] button {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
    min-height: 0 !important;
    height: auto !important;
    display: flex !important;
    align-items: center !important;
    line-height: 1 !important;
}}
.st-key-freshness [class*="st-key-overview_open"] button p {{
    font-size: 12px !important;
    color: {c['muted']} !important;
    font-weight: 500 !important;
    margin: 0 !important;
    line-height: 20px !important;
    white-space: nowrap !important;
}}
.st-key-freshness [class*="st-key-overview_open"] button:hover,
.st-key-freshness [class*="st-key-overview_open"] button:focus:not(:focus-visible),
.st-key-freshness [class*="st-key-overview_open"] button:active {{
    transform: none !important;
    box-shadow: none !important;
    outline: none !important;
    background: transparent !important;
}}
.st-key-freshness [class*="st-key-overview_open"] button:hover p {{
    color: {c['brand']} !important;
    text-decoration: underline !important;
}}
/* Hide Streamlit's caret so the trigger reads as text, not as a control — with the box
   around it, or the last word stops short of the edge the table is aligned to. */
.st-key-freshness [data-testid="stPopover"] button > div > div:has(> * > [data-testid="stIconMaterial"]),
.st-key-freshness [data-testid="stPopover"] button svg,
.st-key-freshness [data-testid="stPopover"] button [data-testid="stIconMaterial"] {{
    display: none !important;
}}
.st-key-freshness [data-testid="stPopover"] button > div {{ margin-right: 0 !important; }}
/* ONE optical line for the two utility rows (tab-bar bar + summary legend).
   Streamlit centres each item's BOX, but a popover trigger, a markdown label
   and a bare glyph button have different line boxes, so their text landed on
   three different heights.  Giving every text carrier the same line box lines
   the glyphs up (measured spread: 8px → <1px). */
.st-key-freshness [data-testid="stMarkdownContainer"] p,
.st-key-freshness [data-testid="stPopover"] button p,
.st-key-freshness [class*="st-key-refresh_mini"] button,
.st-key-freshness [class*="st-key-refresh_mini"] button p,
.st-key-summary_export [data-testid="stMarkdownContainer"] p,
.st-key-summary_export button p {{
    line-height: 20px !important;
}}
/* The panels themselves: roomy, readable cards (the chat popover styling is
   scoped to the chat form, so it never reaches these). */
[data-testid="stPopoverBody"]:has(.dq-panel),
[data-testid="stPopoverBody"]:has(.methodology-panel) {{
    min-width: min(560px, 92vw);     /* a bare 560px ran off a phone's screen */
    max-width: min(760px, 94vw);
    max-height: min(640px, 78vh);
    overflow-y: auto;
}}
[data-testid="stPopoverBody"] table {{ font-size: 12.5px; }}

/* ── The utility bar ─────────────────────────────────────────────────────────
   The date of the data and its ↻ on the left, the ways into the numbers on the
   right.  With one section on the page it is a line of its own under the title,
   closed by a hairline; with a tab bar (`tabs_zone`) it is pinned to the right of
   the tabs, level with them.  Layout comes from st.container(horizontal=True) —
   do NOT re-declare flex here: overriding Streamlit's own flex is what once
   knocked the labels out of alignment. */
.fresh-at {{ font-size: 12px; color: {c['muted']}; white-space: nowrap; }}
.fresh-at b {{ color: {c['text']}; font-weight: 600; }}
/* New numbers on their way: a dot that breathes, and the words beside the date. */
.fresh-note {{ font-size: 12px; color: {c['muted']}; }}
.fresh-note::before {{
    content: "";
    display: inline-block;
    width: 6px;
    height: 6px;
    margin: 0 7px 1px 2px;
    border-radius: 50%;
    background: {c['brand']};
}}
/* Once they are there: words to click, as tall as the date beside them. */
.st-key-show_new_numbers button {{
    min-height: 0 !important;
    height: auto !important;
    padding: 0 2px !important;
    border: none !important;
    background: transparent !important;
    box-shadow: none !important;
    color: {c['brand']} !important;
}}
.st-key-show_new_numbers button p {{
    font-size: 12px !important;
    color: {c['brand']} !important;
    font-weight: 600 !important;
    line-height: 20px !important;
}}
.st-key-show_new_numbers button:hover p {{ text-decoration: underline; }}
.st-key-freshness {{
    padding: 2px 0 8px;
    border-bottom: 1px solid {c['border']};
    row-gap: 4px !important;
}}
.st-key-freshness_links {{ column-gap: 22px !important; row-gap: 4px !important; }}
@media (max-width: 640px) {{ .st-key-freshness_links {{ column-gap: 14px !important; }} }}
.st-key-tabs_zone {{ position: relative !important; }}
.st-key-tabs_zone .st-key-freshness {{
    position: absolute !important;
    top: 10px !important;          /* level with the tab labels, 1px low */
    right: 0 !important;
    width: auto !important;
    padding: 0;
    border: 0;
    z-index: 20 !important;
}}
/* Pinned, the bar has no height, so its wrapper's gap is cancelled (see the
   canvas rules); in the narrow layout below it is in the flow and keeps it. */
@media (min-width: 1251px) {{
    .st-key-tabs_zone > [data-testid="stLayoutWrapper"]:has(> .st-key-freshness) {{
        margin-bottom: -1rem !important;
    }}
}}
/* Narrow viewports: the tab bar wins the row — drop the utility bar below it
   instead of letting the two overlap. */
@media (max-width: 1250px) {{
    .st-key-tabs_zone .st-key-freshness {{
        position: static !important;
        width: 100% !important;
        margin: 4px 0 6px !important;
    }}
}}
/* The mini ↻ is the last item of the bar, in normal flow (the bar is a flex
   row now, so no absolute anchoring is needed). */
.st-key-freshness [class*="st-key-refresh_mini"] {{
    width: auto !important;
    margin: 0 0 0 -8px !important;   /* tighten against the date */
    line-height: 1 !important;
}}
/* Bare ↻ glyph — no circle, border or background (the previous circle rendered
   oval because Streamlit's default button min-height beat our height).  Always
   visible (it used to appear only on hover, so nobody knew it was there); a
   quarter turn on hover says what it does. */
[class*="st-key-refresh_mini"] button {{
    width: auto !important;
    min-width: 0 !important;
    height: auto !important;
    min-height: 0 !important;
    padding: 1px 2px !important;
    border: none !important;
    border-radius: 6px !important;
    background: transparent !important;
    color: {c['muted']} !important;
    font-size: 15px !important;
    line-height: 1 !important;
    box-shadow: none !important;
    outline: none !important;
    transition: transform .2s var(--ease-out), color .15s ease !important;
}}
[class*="st-key-refresh_mini"] button:focus:not(:focus-visible),
[class*="st-key-refresh_mini"] button:active {{
    box-shadow: none !important;
    outline: none !important;
    background: transparent !important;
}}
/* Whoever goes through the page with the keyboard sees where they are: these controls
   are bare text, and had no sign of it at all. */
.st-key-freshness button:focus-visible, .st-key-summary_export button:focus-visible {{
    outline: 2px solid {c['brand']} !important;
    outline-offset: 3px;
    border-radius: 4px !important;
}}
.st-key-freshness [class*="st-key-refresh_mini"] button:hover {{
    color: {c['brand']} !important;
    background: transparent !important;
    transform: rotate(90deg);
}}
[class*="st-key-refresh_mini"] button p {{ color: inherit !important; font-size: inherit !important; }}

/* ── Metric cards ─────────────────────────────────────────────────────────── */
[data-testid="stMetric"] {{
    background: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 14px;
    padding: 16px 18px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 1px 3px rgba(15, 23, 42, 0.05);
}}
/* The one with the distance from the target is taller: the row keeps one height. */
.st-key-coverage_anim [data-testid="stMetric"] {{ min-height: 131px; }}
/* No hover on a card that does nothing: lifting is how a tile says it can be
   clicked (see "Clickable stat tiles"), and Martech's and Coverage's cannot. */
[data-testid="stMetricValue"], [data-testid="stMetricValue"] * {{ color: {c['ink']}; font-weight: 750; }}
[data-testid="stMetricLabel"], [data-testid="stMetricLabel"] * {{
    color: {c['muted']};
    font-weight: 600;
    letter-spacing: 0.01em;
}}
[data-testid="stMetricDelta"] {{ font-weight: 600; }}

/* ── Expanders ────────────────────────────────────────────────────────────── */
[data-testid="stExpander"] {{
    border: 1px solid {c['border']};
    border-radius: 12px;
    background: {c['surface']};
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
}}
[data-testid="stExpander"] summary {{
    font-weight: 600;
    color: {c['text']};
    border-radius: 12px;
}}
[data-testid="stExpander"] summary:hover {{ color: {c['brand']}; }}

/* ── Dataframes & tables ──────────────────────────────────────────────────── */
[data-testid="stDataFrame"], [data-testid="stTable"] {{
    border: 1px solid {c['border']};
    border-radius: 12px;
    overflow: hidden;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 1px 3px rgba(15, 23, 42, 0.04);
}}

/* ── Inputs (select / multiselect / text / number / slider) ───────────────── */
[data-baseweb="select"] > div, [data-baseweb="input"], [data-baseweb="base-input"],
.stTextInput input, .stNumberInput input, .stDateInput input {{
    border-radius: 10px !important;
    border-color: {c['border_2']} !important;
}}
[data-baseweb="select"]:focus-within > div,
.stTextInput div:focus-within, .stNumberInput div:focus-within {{
    border-color: {c['brand']} !important;
    box-shadow: 0 0 0 3px {c['brand_soft']} !important;
}}
/* Multiselect chips */
[data-baseweb="tag"] {{
    background: {c['brand_soft']} !important;
    color: {c['brand_strong']} !important;
    border-radius: 8px !important;
    font-weight: 600;
}}
[data-baseweb="tag"] span[role="presentation"] svg {{ fill: {c['brand_strong']}; }}

/* ── Dropdown menus (selectbox / multiselect option panels) ───────────────── */
/* Scoped to the menu/listbox inside a baseweb popover, so it never touches the
   AI-assistant popover (which contains no menu/listbox). */
[data-baseweb="popover"] [data-baseweb="menu"],
[data-baseweb="popover"] ul[role="listbox"] {{
    background: {c['surface']} !important;
    border: 1px solid {c['border']} !important;
    border-radius: 10px !important;
    box-shadow: 0 8px 28px rgba(15, 23, 42, 0.14) !important;
    padding: 4px !important;
}}
[data-baseweb="popover"] li[role="option"] {{
    border-radius: 7px !important;
    color: {c['text']} !important;
}}
[data-baseweb="popover"] li[role="option"]:hover,
[data-baseweb="popover"] li[aria-selected="true"] {{
    background: {c['brand_soft']} !important;
    color: {c['brand_strong']} !important;
}}

/* ── Spinner — transparent so it blends into the canvas (no white block) ───── */
[data-testid="stSpinner"] {{ background: transparent !important; }}
[data-testid="stSpinner"] > div {{ background: transparent !important; }}

/* ── Checkbox accents ─────────────────────────────────────────────────────── */
[data-testid="stCheckbox"] label span:first-child {{
    border-color: {c['border_2']};
}}

/* ── Dividers ─────────────────────────────────────────────────────────────── */
hr, [data-testid="stDivider"] {{ border-color: {c['border']} !important; }}

/* ── Alerts (info / success / warning / error) — softer, rounded ──────────── */
[data-testid="stAlert"], [data-testid="stAlertContainer"] {{
    border-radius: 12px;
    border: 1px solid {c['border']};
}}

/* ── Code / inline code ───────────────────────────────────────────────────── */
code {{
    background: {c['brand_soft']};
    color: {c['brand_strong']};
    border-radius: 6px;
    padding: 1px 6px;
    font-size: 0.86em;
}}

/* ── Links ────────────────────────────────────────────────────────────────── */
a, a:visited {{ color: {c['brand']}; text-decoration: none; }}
a:hover {{ color: {c['brand_strong']}; text-decoration: underline; }}

/* ── Scrollbars (webkit) ──────────────────────────────────────────────────── */
::-webkit-scrollbar {{ width: 10px; height: 10px; }}
::-webkit-scrollbar-track {{ background: transparent; }}
::-webkit-scrollbar-thumb {{
    background: #CBD5E1;
    border-radius: 8px;
    border: 2px solid {c['canvas']};
}}
::-webkit-scrollbar-thumb:hover {{ background: {c['faint']}; }}

/* ── Warm-up status box: livelier loading (texts stay) ────────────────────────
   1. An indeterminate gradient bar sweeps along the top edge (Linear/GitHub
      style) while the box exists.
   2. Each step line slides+fades in as it appears.
   Scoped to `.st-key-warmup_status`, which only exists during the first load. */
.st-key-warmup_status {{
    position: relative;
    overflow: hidden;
    border-radius: 12px;
}}
.st-key-warmup_status::before {{
    content: "";
    position: absolute;
    top: 0; left: 0; right: 0;
    height: 3px;
    z-index: 5;
    border-radius: 3px 3px 0 0;
    background: linear-gradient(90deg,
        transparent 0%, {c['brand']} 30%, #FF4B4B 55%, transparent 80%);
    background-size: 220% 100%;
    animation: warmupSweep 1.5s linear infinite;
    pointer-events: none;
}}
@keyframes warmupSweep {{
    from {{ background-position: 220% 0; }}
    to   {{ background-position: -220% 0; }}
}}
.st-key-warmup_status [data-testid="stMarkdownContainer"] {{
    animation: warmupStepIn 0.45s cubic-bezier(0.22, 0.61, 0.36, 1) both;
}}
@keyframes warmupStepIn {{
    from {{ opacity: 0; transform: translateX(-10px); }}
    to   {{ opacity: 1; transform: translateX(0); }}
}}

/* ── Backlog "All Business Units" summary table (premium, custom HTML) ────────
   Same data as the native dataframe (kept in an expander) but presentation-grade
   for managers: RAG coverage bar, tidy number typography, hover rows. */
.bl-summary {{
    overflow-x: auto;
    margin-bottom: 10px;        /* what is written under it does not touch it */
    border: 1px solid {c['border']};
    border-radius: 14px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    background: {c['surface']};
}}
.bl-summary table {{
    width: 100%;
    margin: 0;                  /* Streamlit's 1rem was a white strip under the last row */
    border-collapse: collapse;
    font-size: 13px;
    font-variant-numeric: tabular-nums;
}}
.bl-summary th {{
    text-align: right;
    padding: 9px 8px;
    font-size: 10.5px;
    font-weight: 700;
    color: {c['muted']};
    text-transform: uppercase;
    letter-spacing: 0.03em;
    border: solid {c['border']};
    border-width: 0 0 1px;      /* Streamlit boxes every cell of a markdown table */
    /* Two-word headers wrap instead of forcing their column wide: "PARTIALLY
       AUTOMATED" on one line was the single biggest reason the table needed a
       horizontal scrollbar.  Bottom-aligned so one-line and two-line headers
       sit on the same baseline as the numbers below them. */
    white-space: normal;
    line-height: 1.25;
    vertical-align: bottom;
    background: {c['canvas']};
    position: sticky;
    top: 0;
}}
.bl-summary td {{
    text-align: right;
    /* 8px a side, not 10: at a 1280px window the twelve columns overflowed by
       ~30px and the scrollbar hid the Coverage column — the one read first. */
    padding: 11px 8px;
    color: {c['text']};
    border: solid {c['grid']};
    border-width: 0 0 1px;
    white-space: nowrap;   /* numbers must never wrap */
}}
/* Breathing room against the rounded border, without paying for it on all
   thirteen columns. */
.bl-summary th:first-child, .bl-summary td:first-child {{ padding-left: 15px; }}
.bl-summary th:last-child,  .bl-summary td:last-child  {{ padding-right: 15px; }}
/* Coverage starts on the left, right after a column of numbers aligned to the right. */
.bl-summary th.l:not(:first-child), .bl-summary td.l:not(:first-child) {{ padding-left: 22px; }}
.bl-summary tbody tr:last-child td {{ border-bottom: none; }}
/* Where the table is wider than the window (a phone, a half-width window) it
   scrolls sideways, and the Business Unit stays: the coverage is the last column,
   and a percentage with no name beside it belongs to nobody. */
.bl-summary th:first-child, .bl-summary td:first-child {{
    position: sticky;
    left: 0;
    z-index: 1;
}}
.bl-summary td:first-child {{ background: {c['surface']}; }}
@media (max-width: 1100px) {{
    .bl-summary th:first-child, .bl-summary td:first-child {{
        box-shadow: 1px 0 0 {c['border']};
    }}
}}
@media (max-width: 640px) {{
    .bl-summary td .bu-link {{ white-space: normal; }}
    .bl-summary th:first-child, .bl-summary td:first-child {{ min-width: 104px; max-width: 124px; }}
}}
.bl-summary tbody tr {{ transition: background .12s ease; }}
.bl-summary tbody tr:hover td {{ background: {c['canvas']}; }}
/* The BU the global filter is on — just its name underlined.  A tinted row
   with an accent bar shouted louder than the data it was pointing at. */
.bl-summary tbody tr.sel .bu {{
    text-decoration: underline;
    text-decoration-color: {c['brand']};
    text-underline-offset: 3px;
    text-decoration-thickness: 2px;
}}
.bl-summary th.l, .bl-summary td.l {{ text-align: left; }}
.bl-summary .bu {{ font-weight: 700; color: {c['ink']}; }}
/* Rows that open a Business Unit's window (the Backlog and Martech tables).  The
   name stays the bold ink of every other name in the table — it was brand blue,
   which made twelve links of a column of labels — and the chevron after it, which
   steps right on hover, is what says it opens something.  The whole row is the
   click target, and the BU opened last keeps its underline. */
.bl-summary.bl-clickable tbody tr {{ cursor: pointer; }}
.bl-summary.bl-clickable tbody tr:hover td {{ background: {c['brand_soft']}; }}
.bl-summary .bu-link {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    margin: 0;
    padding: 0;
    border: 0;
    background: none;
    font: inherit;
    font-weight: 700;
    color: {c['ink']};
    text-align: left;
    cursor: pointer;
}}
.bl-summary .bu-link:focus-visible {{
    outline: 2px solid {c['brand']};
    outline-offset: 3px;
    border-radius: 4px;
}}
.bl-summary .bu-go {{
    font-weight: 600;
    opacity: .55;
    transition: transform .16s var(--ease-out), opacity .15s ease;
}}
.bl-summary tr:hover .bu-go, .bl-summary .bu-link:focus-visible .bu-go {{
    opacity: 1;
    transform: translateX(3px);
}}
.bl-summary tbody tr.sel .bu-name {{
    text-decoration: underline;
    text-decoration-color: {c['brand']};
    text-underline-offset: 3px;
    text-decoration-thickness: 2px;
}}
/* The scope as one, under its Business Units: set apart, and opening nothing. */
.bl-summary tbody tr.total td {{ background: {c['canvas']}; border-top: 1px solid {c['border_2']}; }}
.bl-summary.bl-clickable tbody tr.total {{ cursor: default; }}
.bl-summary.bl-clickable tbody tr.total:hover td {{ background: {c['canvas']}; }}
.bl-summary .strong {{ font-weight: 700; color: {c['ink']}; }}
.bl-summary .mut {{ color: {c['muted']}; }}
/* Backlog health, table-weight: the card's pill without its tinted background,
   which would compete with the coverage bars on every row. */
.bl-summary .bl-pct {{
    display: block;
    font-size: 10.5px;
    font-weight: 700;
    line-height: 1.2;
    margin-top: 1px;
    cursor: help;
}}
.bl-summary .scope-pill {{
    display: inline-block;
    font-size: 11px;
    color: {c['muted']};
    background: {c['canvas']};
    border: 1px solid {c['border']};
    border-radius: 6px;
    padding: 1px 8px;
}}
.bl-summary .cov-wrap {{
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 104px;   /* still wider than "incl. Partially 100.0%" below it */
}}
.cov-track {{
    flex: 1;
    height: 7px;
    border-radius: 4px;
    background: {c['grid']};
    overflow: hidden;
}}
.cov-fill {{ height: 100%; border-radius: 4px; }}
/* Backlog · To be Updated · Partially, stacked in one cell.  A two-column grid
   so the labels align left and the figures right, which is what keeps three
   numbers in a row readable instead of a pile. */
.bl-summary .stack {{
    display: inline-grid;
    /* Fixed tracks: verdict · label · figure.  Sized to the widest each will
       ever hold ("100.0%", "TO BE UPDATED", "1,419") so no row can resize a
       column and pull the block sideways. */
    grid-template-columns: 38px 78px 42px;
    gap: 0 6px;
    line-height: 1.15;
}}
.bl-summary .stack u {{
    text-decoration: none;
    text-align: right;
    align-self: center;
}}
/* `.bl-pct` is a block in the Backlog cell; inline here, so it sits beside the
   word it qualifies instead of opening a line of its own. */
.bl-summary .stack .bl-pct {{
    display: inline;
    font-size: 9.5px;
}}
.bl-summary .stack i {{
    font-style: normal;
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    color: {c['muted']};
    text-align: left;
    align-self: center;
    white-space: nowrap;
}}
.bl-summary .stack b {{
    font-weight: 600;
    font-size: 12px;
    color: {c['text']};
    text-align: right;
    font-variant-numeric: tabular-nums;
}}
/* Automated: the total, then a line per framework under it (icon · figure).  The
   same quiet figure as the Outstanding block, so the total stays the loudest thing
   in the cell; the icon column is fixed so the figures line up on every row. */
.bl-summary .auto-total {{ display: block; }}
.bl-summary .fwstack {{
    display: inline-grid;
    grid-template-columns: 22px 42px;
    gap: 1px 4px;
    margin-top: 3px;
    line-height: 1.15;
}}
.bl-summary .fwstack i {{
    font-style: normal;
    font-size: 13px;
    text-align: center;
    align-self: center;
}}
.bl-summary .fwstack b {{
    font-weight: 600;
    font-size: 12px;
    color: {c['text']};
    text-align: right;
    font-variant-numeric: tabular-nums;
}}
/* The legend under "Automated": names for the icons, wrapped rather than allowed
   to widen the column. */
.bl-summary .fw-legend {{
    margin-left: auto;
    white-space: nowrap;
    line-height: 1.35;
}}
@media (max-width: 1240px) {{                 /* the column has no room for one line */
    .bl-summary .fw-legend {{ max-width: 132px; white-space: normal; }}
}}
/* Coverage with the partial gaps out of the baseline — a second, quieter line
   under the bar, right-aligned with the percentage above it.  Same treatment as
   `.bl-pct` in the Backlog cell: present for whoever looks for it, never loud
   enough to be mistaken for the headline number. */
.bl-summary .cov-ex {{
    display: block;
    margin-top: 1px;
    font-size: 10.5px;
    line-height: 1.2;
    color: {c['muted']};
    text-align: right;
    cursor: help;
}}
.bl-summary .cov-val {{ font-weight: 700; font-size: 12.5px; min-width: 46px; text-align: right; }}
/* Automation save: the unit under the header, and the effort it is part of
   under the figure — both quieter than the number, like `.cov-ex`, but with no
   tooltip behind them, so no help cursor either. */
.bl-summary .th-sub {{
    display: block;
    margin-top: 2px;
    font-size: 10px;
    font-weight: 500;
    letter-spacing: 0;
    text-transform: none;
}}
/* Automation save, split by device: label · figure, one line each. */
.bl-summary .save-split {{
    display: inline-grid;
    grid-template-columns: auto auto;
    gap: 0 8px;
    align-items: baseline;
}}
.bl-summary .save-split i {{
    font-style: normal;
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    color: {c['muted']};
    text-align: left;
}}
.bl-summary .save-split b {{
    font-weight: 700;
    color: {c['ink']};
    text-align: right;
    font-variant-numeric: tabular-nums;
}}
.bl-summary .sub {{
    display: block;
    margin-top: 1px;
    font-size: 10.5px;
    line-height: 1.2;
    font-weight: 500;
    color: {c['muted']};
}}

/* ── A Business Unit's coverage and Automation save ──────────────────────────
   Two panels side by side: one figure each, large, and the ones that qualify it
   under it, by their full names. */
.panels {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 380px), 1fr));
    gap: 16px;
    margin: 2px 0 18px;
}}
.panel {{
    background: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 14px;
    padding: 16px 18px 14px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 1px 3px rgba(15, 23, 42, 0.05);
}}
.panel h4 {{
    margin: 0 !important;
    padding: 0 !important;
    font-size: 13.5px !important;
    font-weight: 600 !important;
    letter-spacing: 0.01em;
    color: {c['muted']} !important;
}}
.panel h4 small {{ margin-left: 8px; font-size: 12px; font-weight: 500; color: {c['muted']}; }}
.panel .panel-figure {{
    display: flex;
    align-items: baseline;
    gap: 10px;
    margin: 6px 0 0 !important;
    font-size: 13px;
    color: {c['muted']};
}}
.panel .panel-figure b {{
    font-size: 34px;
    font-weight: 750;
    line-height: 1.15;
    letter-spacing: -0.02em;
    color: {c['ink']};
    font-variant-numeric: tabular-nums;
}}
.panel-bar {{ position: relative; margin: 10px 0 2px; }}
.panel-bar i {{              /* the target, a tick across the bar */
    position: absolute;
    top: -3px;
    width: 2px;
    height: 13px;
    margin-left: -1px;
    border-radius: 1px;
    background: {c['ink']};
}}
.panel dl {{ margin: 12px 0 0; padding: 0; }}
.panel dl div {{
    display: flex;
    justify-content: space-between;
    gap: 16px;
    padding: 5px 0;
    border-top: 1px solid {c['grid']};
    font-size: 13px;
}}
.panel dt {{ margin: 0; font-weight: 500; color: {c['text']}; }}
.panel dd {{
    margin: 0;
    font-weight: 700;
    color: {c['ink']};
    font-variant-numeric: tabular-nums;
}}
.panel-empty p {{ margin: 8px 0 0 !important; font-size: 13px; color: {c['muted']}; }}
/* The verdict beside a card's figure (the Backlog's share of the total), and the
   quiet one that is only a share (a framework's of the automated rows). */
.pill {{
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    line-height: 1;
    white-space: nowrap;
}}
.pill-quiet {{ background: {c['grid']}; color: {c['text']}; }}

/* ── Coverage chart panels — a fixed-height head so both charts start on the
   same line, whatever width the captions wrap at. ──────────────────────────── */
.cov-panel-head {{
    display: block;
    height: 56px;
    margin: 6px 0 2px;
}}
.cov-panel-title {{
    display: block;
    font-weight: 700;
    font-size: 15px;
    color: {c['ink']};
    border-left: 3px solid {c['brand']};
    padding-left: 10px;
    line-height: 1.35;
}}
.cov-panel-sub {{
    display: block;
    font-size: 12px;
    color: {c['muted']};
    padding-left: 13px;
    margin-top: 3px;
    line-height: 1.4;
}}

/* ── Pick-one controls ──────────────────────────────────────────────────────
   Scope, run, coverage view, granularity and release kind are all the same
   radio (see ui/choice.py): one look for one gesture.  The options sit on one
   line and wrap as a whole under it on a narrow window — a label never breaks
   in two.  The chosen option reads in the ink colour and the others a step
   lighter, so the row can be scanned without looking for the dot; the colour
   changes, the weight does not, so no click moves its neighbours. */
[data-testid="stRadioGroup"] {{
    flex-wrap: wrap;
    gap: 0 22px;
    /* Streamlit gives the group 40px for a 20px line: 10px of nothing above and
       below every row, which left each control floating away from what it sits
       next to.  The options carry the room instead — 4px above and below each —
       so the click target is 28px high and the rows sit where they are put. */
    min-height: 0;
}}
[data-testid="stRadioOption"] {{ padding: 4px 2px 4px 0; }}
[data-testid="stRadioOption"] p {{
    font-size: 13.5px;
    line-height: 1.5 !important;
    white-space: nowrap;
    color: {c['muted']};
    transition: color .12s ease;
}}
[data-testid="stRadioOption"]:hover p,
[data-testid="stRadioOption"][data-selected="true"] p {{ color: {c['ink']}; }}

/* Granularity — a quiet, secondary control beside the view radio. */
.st-key-cov_gran_row [data-testid="stRadioOption"] p {{ font-size: 12.5px; }}

/* Overview BU filter — a quiet text-link trigger above the numbers, never a
   competitor to them. */
.st-key-ov_filter {{ margin: 0 0 6px; }}
.st-key-ov_filter [data-testid="stPopover"] button {{
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
    min-height: 0 !important;
}}
.st-key-ov_filter [data-testid="stPopover"] button p {{
    font-size: 12.5px !important;
    color: {c['muted']} !important;
    font-weight: 500 !important;
}}
.st-key-ov_filter [data-testid="stPopover"] button:hover p {{
    color: {c['brand']} !important;
    text-decoration: underline !important;
}}
[data-testid="stPopoverBody"]:has([class*="st-key-ov_"]) {{
    min-width: 320px;
    max-height: min(560px, 70vh);
    overflow-y: auto;
}}

/* ── Clickable stat tiles ───────────────────────────────────────────────────
   Streamlit cannot bind a callback to custom HTML, so each tile holds its
   download button stretched invisibly across it: the card IS the click target
   and no second control appears.  The button keeps its label for screen
   readers and its tooltip on hover. */
[class*="st-key-tile_"] {{
    position: relative !important;
}}
/* Streamlit wraps every widget in a `position: relative` element container, so
   an absolutely-positioned button resolves its offsets against THAT (a 16x0
   box) instead of the tile.  Stretch the element container itself and the
   button fills the card. */
[class*="st-key-tile_"] [data-testid="stElementContainer"]:has([data-testid="stDownloadButton"]) {{
    position: absolute !important;
    top: 0 !important;
    left: 0 !important;
    width: 100% !important;
    height: 100% !important;
    margin: 0 !important;
    z-index: 3;
}}
[class*="st-key-tile_"] [data-testid="stDownloadButton"] {{
    width: 100% !important;
    height: 100% !important;
    margin: 0 !important;
}}
[class*="st-key-tile_"] [data-testid="stDownloadButton"] button {{
    width: 100% !important;
    height: 100% !important;
    min-height: 0 !important;
    padding: 0 !important;
    opacity: 0 !important;
    cursor: pointer !important;
    border: none !important;
    background: transparent !important;
    box-shadow: none !important;
    transform: none !important;
}}
/* Two tiles a row on a phone, not one: eight of them were three screens of
   scrolling before the coverage. */
@media (max-width: 640px) {{
    [data-testid="stColumn"]:has([class*="st-key-tile_"]) {{
        min-width: calc(50% - 0.5rem) !important;
        flex: 1 1 calc(50% - 0.5rem) !important;
    }}
}}
/* Hover: lift the card so the tile reads as actionable. */
[class*="st-key-tile_"]:hover .stat-card {{
    border-color: {c['brand']} !important;
    box-shadow: 0 4px 14px rgba(46, 91, 255, 0.16) !important;
    transform: translateY(-1px);
}}
[class*="st-key-tile_"] .stat-card {{
    transition: border-color .15s ease, box-shadow .15s ease,
                transform .16s var(--ease-out);
}}
[class*="st-key-tile_"]:active .stat-card {{ transform: scale(0.985); }}
/* Keyboard focus must stay visible even though the button is transparent. */
[class*="st-key-tile_"] [data-testid="stDownloadButton"] button:focus-visible {{
    opacity: 1 !important;
    outline: 2px solid {c['brand']} !important;
    outline-offset: -2px;
    background: rgba(46, 91, 255, 0.06) !important;
    color: transparent !important;
}}

/* ── Trim Streamlit's default footer (purely decorative) ──────────────────── */
footer {{ visibility: hidden; height: 0; }}

/* ── Gentle entrance animation (all data tabs) ────────────────────────────────
   TIME-based fade on every block of a tab's body (`*_anim` containers) — it
   always completes, by construction, and before the eye has settled.

   OPACITY ONLY — deliberately no `transform`.  A transform on an ancestor
   makes `position: fixed` descendants resolve against that ancestor instead of
   the viewport, which BROKE the dataframe/chart fullscreen overlay every time
   a fragment rerun restarted the animation.  Opacity creates only a stacking
   context (harmless for fixed positioning), so fullscreen works everywhere.

   Deliberately NOT scroll-driven either: `animation-timeline: view()` proved
   unreliable with Streamlit's dynamic DOM (blocks frozen mid-animation). */
@media (prefers-reduced-motion: no-preference) {{
  @keyframes blockIn {{
    from {{ opacity: 0; }}
    to   {{ opacity: 1; }}
  }}
  [class*="st-key-"][class*="_anim"] [data-testid="stElementContainer"] {{
    animation: blockIn 0.2s var(--ease-out) both;
  }}
  /* The bars draw themselves once when a table or a panel appears, which is also
     what says "these are other numbers" when the run changes.  `scaleX`, never
     `width`: no layout, and the figure beside it is there from the first frame. */
  @keyframes barIn {{ from {{ transform: scaleX(0); }} }}
  .cov-fill {{ transform-origin: left; animation: barIn 0.28s var(--ease-out); }}
  /* A Business Unit's window comes forward instead of blinking in.  No `both`: the
     transform must not outlive the entrance (see above). */
  /* No scale: a grid measures itself while the window opens, and kept the size of the
     smaller one, 15px short of the edge. */
  @keyframes windowIn {{ from {{ opacity: 0; transform: translateY(8px); }} }}
  [data-testid="stDialog"] [role="dialog"] {{ animation: windowIn 0.22s var(--ease-out); }}
}}
/* Asked for less motion: colours still answer the pointer, nothing moves. */
@media (prefers-reduced-motion: reduce) {{
  .stButton > button, .stDownloadButton > button,
  [data-testid="stFormSubmitButton"] button, [class*="st-key-refresh_mini"] button,
  [class*="st-key-tile_"] .stat-card, .bl-summary .bu-go {{
    transform: none !important;
  }}
  .st-key-warmup_status::before,
  .st-key-warmup_status [data-testid="stMarkdownContainer"] {{ animation: none; }}
}}
</style>
"""


# ── health thresholds (RAG) ───────────────────────────────────────────────────
# Shared by the Backlog All-BU table and the Coverage headlines,
# so a colour always means the same thing everywhere.
COVERAGE_TARGET = 80.0   # 🟢 at/above target
COVERAGE_WARN   = 60.0   # 🟡 at/above, 🔴 below
BACKLOG_OK_PCT     = 3.0  # 🟢 backlog ≤ 3% of baseline rows (same rule as the card badge)
BACKLOG_WARN_PCT   = 6.0  # 🟡 ≤ 6%, 🔴 above


def coverage_health(pct: float) -> tuple[str, str]:
    """(emoji, colour) for a coverage % against the group targets."""
    if pct >= COVERAGE_TARGET:
        return "🟢", COLORS["success"]
    if pct >= COVERAGE_WARN:
        return "🟡", COLORS["warning"]
    return "🔴", COLORS["danger"]


def backlog_health(pct: float) -> tuple[str, str]:
    """(emoji, colour) for backlog as % of baseline rows."""
    if pct <= BACKLOG_OK_PCT:
        return "🟢", COLORS["success"]
    if pct <= BACKLOG_WARN_PCT:
        return "🟡", COLORS["warning"]
    return "🔴", COLORS["danger"]


def section_title(text: str, *, top: int = 6) -> None:
    """The ONE section heading used across every tab.

    Sections used to mix a branded left-accent heading with plain `#### markdown`
    ones, so the same level of hierarchy looked different from tab to tab.  This
    is the single implementation — import and call it instead of `st.markdown`.
    """
    import streamlit as _st
    _st.markdown(
        f'<div style="font-weight:700;font-size:15px;color:{COLORS["ink"]};'
        f'border-left:3px solid {COLORS["brand"]};padding-left:10px;'
        f'margin:{top}px 0 10px">{text}</div>',
        unsafe_allow_html=True,
    )


def inject(extra: str = "") -> None:
    """Inject the global design-system CSS, plus `extra` CSS, in ONE element:
    each st.markdown adds a gap to the top of the page.  Call once at the top
    of main()."""
    st.markdown(_css() + extra, unsafe_allow_html=True)


def stat_card(col, label: str, n: int | str, u: int | None = None, *,
              badge_html: str = "") -> None:
    """The ONE metric card of the dashboard — Backlog and Leakage share it.

    Identical markup everywhere means identical height, which is what keeps a
    row of cards (and any captions under them) aligned.  *u* adds the
    unique-cases caption; pass None where that number would be misleading (a
    figure that is not a count of cases, such as the Leakage tab's incidents).
    *n* is a count, or an already formatted figure such as a ratio ("12.6%").
    """
    import streamlit as _st  # noqa: F401
    col.markdown(
        f"<div class='stat-card' style='background:{COLORS['surface']};"
        f"border:1px solid {COLORS['border']};border-radius:14px;padding:16px 18px;"
        f"box-shadow:0 1px 2px rgba(15,23,42,0.04),0 1px 3px rgba(15,23,42,0.05)'>"
        f"<div style='color:{COLORS['muted']};font-weight:600;font-size:13.5px;"
        f"letter-spacing:0.01em;white-space:nowrap'>{label}</div>"
        f"<div style='display:flex;align-items:center;gap:9px;margin-top:6px'>"
        f"<span style='color:{COLORS['ink']};font-weight:750;font-size:34px;"
        f"line-height:1.15'>{n if isinstance(n, str) else f'{n:,}'}</span>"
        f"{badge_html}</div></div>",
        unsafe_allow_html=True,
    )
    if u is not None:
        col.caption(f"{u:,} {'case' if u == 1 else 'cases'}")
