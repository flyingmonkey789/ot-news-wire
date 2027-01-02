"""Weekly recap pages: docs/recap/<friday>/index.html plus docs/recap/index.html (latest).

A recap covers one Friday-to-Thursday week (site timezone) and shows:
  - the top three stories of the week (highest editor score)
  - every other story, grouped by category
  - a small chart of each category's share of the week's stories
  - links to past recaps

Pages are static HTML built from data/stories.json. They are written once per week
and kept, because stories.json only holds the most recent stories; the "Past recaps"
list in every existing page is refreshed each time a new recap is added.

The page reuses the homepage's styles and its "How it works" / "Take it with you"
dialogs, read from docs/index.html at build time.

Usage:
  python -m pipeline.recap            # build the most recent finished week, if missing
  python -m pipeline.recap --backfill # also build every earlier week still in stories.json
  python -m pipeline.recap --rebuild  # rebuild weeks even if their page exists
"""
from __future__ import annotations

import argparse
import html
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .util import CATEGORIES, DATA, DOCS, load_json, load_yaml, log, now_utc, parse_iso

RECAP = DOCS / "recap"
MIN_STORIES = 10                 # skip weeks thinner than this
ORDER = ["Incidents", "Advisory", "Research", "Technology", "Policy"]   # homepage order
COLORS = {"Incidents": "var(--tag-incident)", "Advisory": "var(--tag-advisory)",
          "Research": "var(--tag-research)", "Technology": "var(--tag-tech)",
          "Policy": "var(--tag-policy)"}
PAST_START, PAST_END = "<!--past-->", "<!--/past-->"
PULSE = ('<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#1D1D1F" '
         'stroke-width="2.6" stroke-linecap="square" aria-hidden="true"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg>')

e = lambda s: html.escape(str(s or ""), quote=True)


# ---------------- weeks ----------------

def week_start(d: date) -> date:
    """Friday on or before d."""
    return d - timedelta(days=(d.weekday() - 4) % 7)


def label_long(start: date) -> str:
    end = start + timedelta(days=6)
    if start.year != end.year:
        return f"{start:%B} {start.day}, {start.year} – {end:%B} {end.day}, {end.year}"
    if start.month != end.month:
        return f"{start:%B} {start.day} – {end:%B} {end.day}, {end.year}"
    return f"{start:%B} {start.day}–{end.day}, {end.year}"


def label_short(start: date) -> str:
    end = start + timedelta(days=6)
    if start.month != end.month:
        return f"{start:%b} {start.day} – {end:%b} {end.day}, {end.year}"
    return f"{start:%b} {start.day} – {end.day}, {end.year}"


def stories_by_week(stories: list[dict], tz: ZoneInfo) -> dict[date, list[dict]]:
    weeks: dict[date, list[dict]] = {}
    for s in stories:
        d = parse_iso(s["published"]).astimezone(tz).date()
        weeks.setdefault(week_start(d), []).append(s)
    return weeks


# ---------------- page parts ----------------

def _img(s: dict, cls: str = "im") -> str:
    pic = (f'<img src="{e(s["image"])}" alt="" loading="lazy" decoding="async" '
           f'referrerpolicy="no-referrer" onerror="this.remove()">') if s.get("image") else ""
    return (f'<span class="{cls}" style="--fb:{COLORS.get(s["category"], "#fff")}">'
            f'<span class="pl">{PULSE}<i>{e(s["source"])}</i></span>{pic}</span>')


def _day(s: dict, tz: ZoneInfo) -> str:
    d = parse_iso(s["published"]).astimezone(tz)
    return f"{d:%b} {d.day}"


def _sector(s: dict) -> str:
    sec = s.get("sector") or ""
    return "" if not sec or sec == "Cross-sector" else f"<span>{e(sec)}</span>"


def top_card(n: int, s: dict, tz: ZoneInfo) -> str:
    return (f'<li><a class="st rc-top" href="{e(s["url"])}" target="_blank" rel="noopener">{_img(s)}'
            f'<span class="rc-n">{n:02d}</span>'
            f'<span class="tag" style="background:{COLORS.get(s["category"], "#fff")}">{e(s["category"])}</span>'
            f'<span class="t">{e(s["title"])}</span><span class="s">{e(s.get("summary"))}</span>'
            f'<span class="m"><time datetime="{e(s["published"])}">{_day(s, tz)}</time>'
            f'<span>{e(s["source"])}</span>{_sector(s)}</span></a></li>')


def list_row(s: dict, tz: ZoneInfo) -> str:
    return (f'<li><a class="rc-row" href="{e(s["url"])}" target="_blank" rel="noopener">'
            f'<span class="rc-t">{e(s["title"])}</span><span class="rc-s">{e(s.get("summary"))}</span>'
            f'<span class="rc-m"><time datetime="{e(s["published"])}">{_day(s, tz)}</time>'
            f'<span>{e(s["source"])}</span>{_sector(s)}</span></a></li>')


def share_chart(stories: list[dict]) -> str:
    total = len(stories) or 1
    rows = sorted(((c, sum(1 for s in stories if s["category"] == c)) for c in ORDER),
                  key=lambda r: -r[1])
    top = max((n for _, n in rows), default=0) or 1          # bars scale to the largest category
    lis = "".join(
        f'<li><span>{e(c)}</span><span class="wk-bar"><i style="width:{n / top * 100:.0f}%;'
        f'background:{COLORS[c]}"></i></span><b>{round(n / total * 100)}%</b></li>'
        for c, n in rows)
    return lis


def past_list(starts: list[date], current: date | None) -> str:
    items = []
    for st in sorted(starts, reverse=True):
        cur = ' aria-current="page"' if st == current else ""
        items.append(f'<li><a href="/recap/{st.isoformat()}/"{cur}>{label_short(st)}</a></li>')
    return f'{PAST_START}<ul class="rc-past">{"".join(items)}</ul>{PAST_END}'


# ---------------- template ----------------

RECAP_CSS = """<style>
  /* ================= WEEKLY RECAP ================= */
  .rc-wrap { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 48px; align-items: start; }
  .rc-crumbs { margin: 0; font-size: 14px; color: var(--muted); }
  .rc-crumbs a { color: var(--muted); text-decoration: none; }
  .rc-crumbs a:hover { color: var(--black); }
  .rc-h1 { margin: 10px 0 0; font-size: 38px; font-weight: 700; letter-spacing: -.035em; line-height: 1.1; color: var(--ink); }
  .rc-dek { margin: 12px 0 0; font-size: 17px; line-height: 1.5; color: var(--ink-2); max-width: 640px; }
  .rc-meta { display: flex; flex-wrap: wrap; gap: 6px 16px; margin: 14px 0 0; font-size: 14px; color: var(--muted); }
  .rc-meta b { color: var(--ink); font-weight: 700; }
  .rc-sec { margin-top: 44px; }
  .rc-sec > h2 { display: flex; align-items: center; gap: 10px; margin: 0 0 16px; font-size: 22px; font-weight: 700; letter-spacing: -.02em; color: var(--ink); }
  .rc-sec > h2::before { content: ""; width: 12px; height: 12px; border-radius: 3px; background: var(--c, var(--yellow)); border: 1.5px solid var(--black); }
  .rc-sec > h2 span { font-size: 14px; font-weight: 500; color: var(--muted); letter-spacing: 0; }

  .rc-top3 { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 28px; }
  .rc-top { position: relative; }
  .rc-n { position: absolute; top: 12px; left: 12px; z-index: 2; min-width: 34px; height: 28px; padding: 0 8px; display: inline-flex; align-items: center; justify-content: center; background: var(--yellow); color: var(--black); border: 1.5px solid var(--black); border-radius: 5px; font-size: 13px; font-weight: 700; }
  .rc-top .t { font-size: 18px; }
  .rc-top .s { -webkit-line-clamp: 3; }

  .rc-list { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--line); }
  .rc-list li { border-bottom: 1px solid var(--line); }
  .rc-row { display: flex; flex-direction: column; gap: 5px; padding: 16px 0; text-decoration: none; color: inherit; }
  .rc-t { font-size: 17px; line-height: 1.35; font-weight: 600; letter-spacing: -.01em; color: var(--ink); transition: color .15s; }
  .rc-row:hover .rc-t { color: var(--link); }
  .rc-s { font-size: 15px; line-height: 1.5; color: var(--ink-3); }
  .rc-m { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 2px; font-size: 13px; color: var(--muted); }
  .rc-m time, .st .m time { font-weight: 700; color: var(--ink); }

  .rc-rail { position: sticky; top: 24px; display: flex; flex-direction: column; gap: 20px; }
  .rc-rail .wk { flex: none; }
  .rc-rail .wk-list li { grid-template-columns: 84px minmax(0, 1fr) 36px; }
  .rc-past { list-style: none; margin: 0; padding: 0; }
  .rc-past li + li { border-top: 1px solid var(--line); }
  .rc-past a { display: block; padding: 9px 0; font-size: 14px; color: var(--ink); text-decoration: none; }
  .rc-past a:hover { color: var(--link); }
  .rc-past a[aria-current="page"] { font-weight: 700; }
  .rc-past a[aria-current="page"]::after { content: "  ·  this week"; font-weight: 400; color: var(--muted); }

  .fp-name a { color: inherit; text-decoration: none; }
  .rc-foot { max-width: 1176px; width: calc(100% - 64px); margin: 72px auto 0; padding: 24px 0 56px; border-top: 2px solid var(--black); display: flex; flex-wrap: wrap; gap: 16px 32px; justify-content: space-between; align-items: center; font-size: 14px; color: var(--muted); }
  .rc-foot a { color: var(--ink-2); }

  @media (max-width: 1080px) {
    .rc-wrap { grid-template-columns: minmax(0, 1fr); gap: 0; }
    .rc-rail { position: static; margin-top: 48px; }
    .rc-top3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  @media (max-width: 720px) {
    .rc-h1 { font-size: 28px; }
    .rc-top3 { grid-template-columns: minmax(0, 1fr); }
    .rc-foot { width: calc(100% - 40px); }
  }
</style>
"""

MODAL_JS = """<script>
{
  const $ = (id) => document.getElementById(id);
  [["openHow", "howModal", "closeHow"], ["openFollow", "followModal", "closeFollow"]].forEach(([o, m, c]) => {
    const d = $(m); if (!d || !$(o)) return;
    $(o).onclick = () => d.showModal(); $(c).onclick = () => d.close();
    d.addEventListener("click", (ev) => { if (ev.target === d) d.close(); });
  });
  const cf = $("copyFeed");
  if (cf) cf.onclick = async () => { try { await navigator.clipboard.writeText($("feedUrl").textContent); cf.textContent = "Copied"; } catch { cf.textContent = "Copy failed"; } setTimeout(() => (cf.textContent = "Copy"), 1800); };
}
</script>
"""


def _homepage_parts() -> tuple[str, str]:
    """Styles and dialogs from the live homepage, so the recap matches it."""
    src = (DOCS / "index.html").read_text(encoding="utf-8")
    head = src[: src.index("</head>")]
    styles = "\n".join(re.findall(r"<style>.*?</style>", head, re.S))
    dialogs = "\n".join(re.findall(r'<dialog id="(?:followModal|howModal)".*?</dialog>', src, re.S))
    return styles, dialogs


def build_page(start: date, stories: list[dict], all_starts: list[date], tz: ZoneInfo,
               site_url: str, canonical_start: date) -> str:
    # top three: highest editor score; among equal scores, stories with an image, then the newest
    ranked = sorted(stories, key=lambda s: (-(s.get("score") or 0), not s.get("image"),
                                            -parse_iso(s["published"]).timestamp()))
    top = ranked[:3]
    rest = [s for s in stories if s not in top]
    rest.sort(key=lambda s: (-(s.get("score") or 0), -parse_iso(s["published"]).timestamp()))

    long_l = label_long(start)
    title = f"OT Security Weekly Recap: {long_l} | OT News Wire"
    desc = (f"The most important OT security stories of {long_l}: the top three, then every story "
            f"grouped by incidents, advisories, research, technology and policy.")
    url = f"{site_url}recap/{canonical_start.isoformat()}/"
    styles, dialogs = _homepage_parts()

    sections = []
    for c in ORDER:
        items = [s for s in rest if s["category"] == c]
        if not items:
            continue
        sections.append(
            f'<section class="rc-sec" id="cat-{c.lower()}" style="--c:{COLORS[c]}">'
            f'<h2>{e(c)} <span>{len(items)}</span></h2>'
            f'<ul class="rc-list">{"".join(list_row(s, tz) for s in items)}</ul></section>')

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}">
<link rel="canonical" href="{e(url)}">
<meta name="theme-color" content="#F5F5F7">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect x='2' y='2' width='28' height='28' fill='%23FFD60A' stroke='%230A0A0A' stroke-width='3'/%3E%3Cpath d='M6 16h5l3-8 4 16 3-8h5' fill='none' stroke='%230A0A0A' stroke-width='3' stroke-linecap='square'/%3E%3C/svg%3E">
<link rel="apple-touch-icon" href="{site_url}apple-touch-icon.png">
<link rel="alternate" type="application/rss+xml" title="OT Security News" href="{site_url}feed.xml">
<meta property="og:type" content="article">
<meta property="og:site_name" content="OT Wire">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{e(url)}">
<meta property="og:image" content="{site_url}og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{e(title)}">
<meta name="twitter:description" content="{e(desc)}">
<meta name="twitter:image" content="{site_url}og.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=JetBrains+Mono:wght@500;700&display=swap">
{styles}
{RECAP_CSS}</head>
<body>
<div class="fp">
  <header class="fp-top">
    <div class="fp-id">
      <p class="fp-name"><a href="/"><mark class="hilite">OT/ICS</mark> Security News</a></p>
      <p class="byline">Maintained by <a href="https://www.linkedin.com/in/kschewitz/" target="_blank" rel="noopener">Kamden Schewitz</a></p>
    </div>
    <div class="fp-btns">
      <button type="button" class="mini-btn how-btn" id="openHow" aria-haspopup="dialog">How it works</button>
      <button type="button" class="mini-btn how-btn" id="openFollow" aria-haspopup="dialog">Take it with you</button>
      <a class="mini-btn how-btn recap-btn" href="/recap/" aria-current="page">Recap</a>
    </div>
  </header>
  <div class="fp-rule" role="presentation"></div>

  <div class="rc-wrap">
    <main id="top">
      <p class="rc-crumbs"><a href="/">Home</a> / <a href="/recap/">Recap</a></p>
      <h1 class="rc-h1">OT Security Weekly Recap</h1>
      <p class="rc-dek">The week's most important OT security stories, in one place.</p>
      <p class="rc-meta"><b>{e(long_l)}</b><span>{len(stories)} stories</span></p>

      <section class="rc-sec" aria-labelledby="topH">
        <h2 id="topH">Top three this week</h2>
        <ol class="rc-top3">{"".join(top_card(i + 1, s, tz) for i, s in enumerate(top))}</ol>
      </section>

      {"".join(sections)}
    </main>

    <aside class="rc-rail">
      <div class="wk" aria-labelledby="wkH">
        <h2 class="wk-h" id="wkH">This week by category</h2>
        <ul class="wk-list">{share_chart(stories)}</ul>
        <p class="wk-note">Share of {len(stories)} stories, {e(label_short(start))}</p>
      </div>
      <div class="wk" aria-labelledby="pastH">
        <h2 class="wk-h" id="pastH">Past recaps</h2>
        {past_list(all_starts, start)}
      </div>
    </aside>
  </div>
</div>
{dialogs}
<footer class="rc-foot">
  <span>A free public resource. Every headline links to its original publisher.</span>
  <span><a href="/">Back to the live feed</a></span>
</footer>
{MODAL_JS}</body>
</html>
"""


# ---------------- build ----------------

def existing_starts() -> list[date]:
    out = []
    if RECAP.exists():
        for p in RECAP.iterdir():
            if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name) and (p / "index.html").exists():
                out.append(date.fromisoformat(p.name))
    return sorted(out)


def refresh_past_lists(starts: list[date]) -> None:
    for st in starts:
        p = RECAP / st.isoformat() / "index.html"
        s = p.read_text(encoding="utf-8")
        if PAST_START in s:
            s = re.sub(re.escape(PAST_START) + ".*?" + re.escape(PAST_END), past_list(starts, st), s, flags=re.S)
            p.write_text(s, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true", help="build every finished week still in stories.json")
    ap.add_argument("--rebuild", action="store_true", help="rebuild weeks whose page already exists")
    args = ap.parse_args()

    cfg = load_yaml("config.yaml")
    tz = ZoneInfo(cfg["site"].get("timezone", "UTC"))
    site_url = cfg["site"].get("url", "/").rstrip("/") + "/"
    stories = [s for s in load_json(DATA / "stories.json", []) if s.get("category") in CATEGORIES]
    weeks = stories_by_week(stories, tz)

    today = now_utc().astimezone(tz).date()
    latest_done = week_start(today) - timedelta(days=7)      # last week that has fully ended
    have = set(existing_starts())
    wanted = sorted(w for w, items in weeks.items() if w <= latest_done and len(items) >= MIN_STORIES)
    if not args.backfill:
        wanted = [w for w in wanted if w == latest_done]
    todo = [w for w in wanted if args.rebuild or w not in have]

    starts = sorted(have | set(todo))
    for w in todo:
        out = RECAP / w.isoformat() / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(build_page(w, weeks[w], starts, tz, site_url, w), encoding="utf-8")
        log(f"recap: wrote {out.relative_to(DOCS)} ({len(weeks[w])} stories)")
    if not starts:
        log("recap: nothing to build yet")
        return
    refresh_past_lists(starts)

    # /recap/ always shows the newest recap (canonical points at its dated URL)
    newest = starts[-1]
    page = (RECAP / newest.isoformat() / "index.html").read_text(encoding="utf-8")
    (RECAP / "index.html").write_text(page, encoding="utf-8")
    log(f"recap: /recap/ now shows {newest.isoformat()}")


if __name__ == "__main__":
    main()
