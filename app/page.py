"""The simple HTML page that the app makes for an article it annotated."""
import html

PAGE = """<!doctype html>
<html lang="zh-Hant-TW">
<head><meta charset="utf-8"><title>{title}</title>
<style>
@font-face {{ font-family:"BpmfZihiKaiStd"; src:url("/fonts/BpmfReaderKai.woff2") format("woff2"); }}
body {{ font-family:"BpmfZihiKaiStd", "Noto Sans TC", sans-serif; }}
figure {{ margin:1em 0; }}
figcaption, footer {{ font-size:.8em; }}
</style></head>
<body>
<h1>{heading}</h1>
{body}
</body>
</html>
"""


def render(title, heading, body):
    """Title and heading are text, the heading with reading codes; the body is HTML."""
    return PAGE.format(title=html.escape(title), heading=html.escape(heading), body=body)
