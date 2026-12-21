"""What the dashboard does not show for now, one switch each.

Both were switched off on 2026-12-21, "per ora", and are kept whole rather than
deleted: the modules, their tests and their secrets are all still here.  Setting a
switch back to True brings the feature back complete — the controls on the page,
its paragraphs in "How numbers are calculated", its styles and its background work.

While a switch is off, the modules behind it are not even imported by the page, so
they cost nothing and call nothing: no Gemini request, no Jira search for incidents.
(The Extended Production Sanity run still asks Jira for the titles of the bugs its
cases cite.  That is the Backlog's, not Leakage's.)
"""
from __future__ import annotations

# Dexter: the floating chat button, and the coverage snapshot built for it after
# every load (`ui/chat_assistant`, `gemini_client`).
AI_ASSISTANT = False

# Leakage: the "Leakage · All BUs" tab, and Leakage and Trend in a Business Unit's
# window (`ui/leakage_tab`, `leakage*`) with the AI analysis they start.
LEAKAGE = False
