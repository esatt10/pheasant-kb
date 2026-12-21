from __future__ import annotations

TOOLS: dict[str, str] = {
    "capture_page": (
        "Save a web page into your default knowledge base (or the one named) as one document "
        "with its note and highlights. Send html, markdown or text. Re-saving the same URL "
        "updates the one document and keeps a version; the same request again returns the "
        "same receipt. Follow visibility with wait_for_visible before relying on it."
    ),
    "list_captures": (
        "Your captures, newest first. Filter by origin (capture, added), url (find whether a "
        "page is already saved) or knowledge base."
    ),
    "get_capture": "One of your captures: receipt, highlights and saved versions.",
    "add_page": (
        "Add a page you read (url and its markdown) to your default knowledge base, or the "
        "one named. Returns one receipt; it is cited as something you added."
    ),
}
