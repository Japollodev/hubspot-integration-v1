"""Step 6: PDF summary of an import result.

`build_summary` (summary.py) decides the content from the same `UploadResponse` the page shows;
`render_summary` (render.py) lays it out. The PDF is built on request and never stored.
"""

from app.services.pdf.render import render_summary
from app.services.pdf.summary import Summary, build_summary

__all__ = ["Summary", "build_summary", "render_summary"]
