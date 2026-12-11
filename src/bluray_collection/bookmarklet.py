"""A bookmarklet: one click on your blu-ray.com collection page sends its CSV export here.

It runs in your own browser tab on blu-ray.com and makes the same request as clicking the
"Export as CSV" link yourself, once per click. That link does not download a file; it shows
the CSV on a page, and the API reads the CSV out of it.
"""

from __future__ import annotations

import html
import json
from urllib.parse import quote

# No // comments in here: the script is squeezed onto one line, which a // would cut short.
# The category comes from the page's own "Export" link, so there is no prompt. The site answers
# the export request with a page that prints the CSV; the API picks the CSV out of it.
_SCRIPT = """(async () => {
  const api = %(api)s, key = %(key)s;
  const here = new URL(location.href);
  if (!/(^|\\.)blu-ray\\.com$/.test(here.hostname) || !here.pathname.includes("/community/collection.php")) {
    alert("Open your collection on blu-ray.com first, then click this bookmark.");
    return;
  }
  const user = here.searchParams.get("u");
  if (!user) { alert("Open your collection from your profile, so the address has u=..., then try again."); return; }
  try {
    let category = here.searchParams.get("categoryid");
    if (!category) {
      const home = await fetch("/community/collection.php?u=" + encodeURIComponent(user), {credentials: "include"});
      const link = new DOMParser().parseFromString(await home.text(), "text/html")
        .querySelector('a[href*="action=export"]');
      category = link && new URL(link.getAttribute("href"), location.href).searchParams.get("categoryid");
    }
    if (!category) { alert("Could not find your Export link on blu-ray.com. Are you signed in?"); return; }
    const exported = await fetch("/community/collection.php?u=" + encodeURIComponent(user) +
      "&categoryid=" + encodeURIComponent(category) + "&action=exportcsv", {credentials: "include"});
    const body = await exported.arrayBuffer();
    const headers = {"Content-Type": "text/plain"};
    if (key) headers["X-API-Key"] = key;
    const sent = await fetch(api + "/import/bluray-com?category=" + encodeURIComponent(category),
      {method: "POST", headers, body});
    const text = await sent.text();
    let reply;
    try { reply = JSON.parse(text); } catch (e) { reply = {detail: text}; }
    const detail = reply.detail || "";
    alert(sent.ok ? "Imported. Your collection now has " + reply.total + " movies."
                  : "Import failed (" + sent.status + "): " + (typeof detail === "string" ? detail : detail.message));
  } catch (error) {
    alert("Could not reach your collection API at " + api + " (" + error + "). Is it running? " +
      "If it is, your browser blocked the request: see the README, or use the Downloads folder instead.");
  }
})();"""


def bookmarklet_url(api_base: str, api_key: str | None) -> str:
    script = _SCRIPT % {"api": json.dumps(api_base.rstrip("/")), "key": json.dumps(api_key or "")}
    return "javascript:" + quote(" ".join(script.split()), safe="")


def install_page(api_base: str, api_key: str | None) -> str:
    href = html.escape(bookmarklet_url(api_base, api_key), quote=True)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>blu-ray.com import bookmarklet</title>
<style>
  body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 40rem; margin: 3rem auto; padding: 0 1rem; color: #222; }}
  a.bookmarklet {{ display: inline-block; padding: .6rem 1rem; border-radius: .4rem; background: #1a5fb4;
                  color: #fff; text-decoration: none; font-weight: 600; cursor: grab; }}
  code {{ background: #f2f2f2; padding: 0 .25rem; border-radius: .2rem; }}
</style></head>
<body>
<h1>Import from blu-ray.com in one click</h1>
<ol>
  <li>Drag this button to your bookmarks bar:
      <p><a class="bookmarklet" href="{href}">Send to my collection API</a></p></li>
  <li>Sign in to blu-ray.com and open your collection.</li>
  <li>Click the bookmark. It downloads that category's CSV export in this browser and sends it to
      <code>{html.escape(api_base)}</code>. Repeat on each category you collect.</li>
</ol>
<p>Your browser may ask whether blu-ray.com may connect to devices on your local network: allow it.
If nothing works, export the CSV as usual and let the API pick it up from your Downloads folder.</p>
</body></html>"""
