"""Daily LinkedIn drafts: one post per story published today, written to Notion.

Usage:
  python -m pipeline.social              # stories added today (site timezone)
  python -m pipeline.social --days 7     # backfill the last 7 days
  python -m pipeline.social --dry-run    # draft and print, write nothing

Needs ANTHROPIC_API_KEY and NOTION_TOKEN. Settings live under `social:` in config.yaml,
the writing style in social-style.md. Stories already drafted are tracked in
data/social.json so nothing is drafted twice.
"""
from __future__ import annotations

import argparse
import os
import re
from datetime import timedelta

import requests

from .util import DATA, ROOT, load_json, load_yaml, local_day, log, now_utc, parse_iso, save_json

STATE_PATH = DATA / "social.json"


def fail(msg: str):
    # "::error::" makes GitHub show the reason on the run's summary page.
    print("::error::" + msg.replace("\n", " "), flush=True)
    raise SystemExit(msg)
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

SYSTEM = """You write LinkedIn posts about OT and ICS security news for Kamden Schewitz, who curates OT Wire.
Follow the style guide exactly. You are given the story's headline, source, OT Wire summary and, when it could be fetched, the article text.

Hard rules:
- Use only facts stated in the article text or summary. Never invent numbers, names, titles or quotes.
- A quote must be copied word for word from the article text, attributed to the person the article attributes it to, with their title if the article gives it. If the article text is missing or has no usable quote, write the post without a quote.
- Do not paste URLs or hashtags into the post. Name companies and people in plain text.
- Plain text only: no markdown, no bullet characters, no emoji, no backslash escapes (write $600 million, not \\$600 million).
- Never write about the source material inside the post: no "the article does not say", "the summary", "the report available", "coverage so far", "details were not disclosed". If facts are thin, write a shorter post with what is known and explain the gaps in notes instead.
- Keep the post under 170 words.

Style guide:
"""

TOOL = {
    "name": "draft_post",
    "description": "Return the LinkedIn post draft.",
    "input_schema": {
        "type": "object",
        "properties": {
            "post": {"type": "string", "description": "The full post text, paragraphs separated by blank lines."},
            "tags": {"type": "array", "items": {"type": "string"},
                     "description": "Companies, agencies and people named in the post that Kamden could @-tag on LinkedIn."},
            "notes": {"type": "string", "description": "Anything Kamden should check before posting, or empty."},
        },
        "required": ["post", "tags", "notes"],
    },
}


# ---------------------------------------------------------------- article text

def fetch_article(url: str, limit: int = 15000) -> str:
    """Best-effort plain text of the article, used only as drafting context."""
    try:
        from bs4 import BeautifulSoup
        r = requests.get(url, timeout=20, headers={"User-Agent": UA, "Accept-Language": "en-US,en"})
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return ""
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
            tag.decompose()
        root = soup.find("article") or soup.find("main") or soup.body or soup
        paras = [p.get_text(" ", strip=True) for p in root.find_all(["p", "li", "blockquote"])]
        text = "\n".join(p for p in paras if len(p) > 40)
        return text[:limit]
    except Exception as ex:  # noqa: BLE001
        log(f"  ! could not fetch article: {type(ex).__name__}")
        return ""


def _norm(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def unverified_quotes(post: str, article: str) -> list[str]:
    """Quoted passages in the post that do not appear in the article text."""
    quotes = re.findall(r"[\"“]([^\"”\n]{12,})[\"”]", post)
    art = _norm(article)
    return [q for q in quotes if _norm(q).rstrip(".,") not in art]


# ---------------------------------------------------------------- Claude

class Writer:
    def __init__(self, cfg: dict, mock: bool = False):
        self.cfg, self.mock = cfg, mock
        self.style = (ROOT / cfg.get("style_file", "social-style.md")).read_text(encoding="utf-8")
        if not mock:
            import anthropic
            headers = {}
            if os.environ.get("ANTHROPIC_WORKSPACE_ID"):
                headers["anthropic-workspace-id"] = os.environ["ANTHROPIC_WORKSPACE_ID"]
            self.client = anthropic.Anthropic(max_retries=4, default_headers=headers)

    def draft(self, story: dict, article: str) -> dict:
        if self.mock:
            return {"post": f"{story['source']} reports: {story['title']}.\n\n{story['summary']}",
                    "tags": [story["source"]], "notes": ""}
        msg = (f"Headline: {story['title']}\nSource: {story['source']}\nCategory: {story['category']}\n"
               f"Sector: {story.get('sector', '')}\nOT Wire summary: {story['summary']}\n\n"
               + (f"Article text:\n{article}" if article else "Article text: (not available)"))
        resp = self.client.messages.create(
            model=self.cfg.get("model", "claude-sonnet-5-5"),
            max_tokens=1500,
            system=SYSTEM + self.style,
            tools=[TOOL],
            # This model rejects a forced tool_choice, so ask for the tool and fall back to text.
            tool_choice={"type": "auto"},
            messages=[{"role": "user", "content": msg + "\n\nReturn the draft by calling draft_post."}],
        )
        for block in resp.content:
            if block.type == "tool_use":
                return block.input
        text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
        if len(text) > 200:
            return {"post": text, "tags": [], "notes": "Returned as plain text; check formatting."}
        raise ValueError("no draft returned")


# ---------------------------------------------------------------- Notion

def _rich(text: str) -> list[dict]:
    # Notion caps each text object at 2000 characters.
    return [{"type": "text", "text": {"content": text[i:i + 1900]}} for i in range(0, len(text), 1900)] or []


def notion_create(cfg: dict, story: dict, day: str, draft: dict, notes: str) -> str:
    token = os.environ.get("NOTION_TOKEN")
    if not token:
        fail("NOTION_TOKEN is not set. Add it under Settings > Secrets and variables > Actions.")
    props = {
        "Headline": {"title": _rich(story["title"][:200])},
        "Date": {"date": {"start": day}},
        "Status": {"select": {"name": "Draft"}},
        "Category": {"select": {"name": story["category"]}},
        "Post": {"rich_text": _rich(draft["post"])},
        "Source": {"rich_text": _rich(story["source"])},
        "Story URL": {"url": story["url"]},
        "Notes": {"rich_text": _rich(notes)},
        "Story ID": {"rich_text": _rich(story["id"])},
    }
    if story.get("sector"):
        props["Sector"] = {"select": {"name": story["sector"]}}
    body = {
        "parent": {"type": "data_source_id", "data_source_id": cfg["notion_data_source_id"]},
        "properties": props,
        # The post is also written into the page body for easy reading and copying.
        "children": [{"object": "block", "type": "paragraph", "paragraph": {"rich_text": _rich(p)}}
                     for p in draft["post"].split("\n\n") if p.strip()],
    }
    r = requests.post("https://api.notion.com/v1/pages", json=body, timeout=30, headers={
        "Authorization": f"Bearer {token}",
        "Notion-Version": cfg.get("notion_version", "2025-09-03"),
        "Content-Type": "application/json",
    })
    if r.status_code >= 400:
        raise RuntimeError(f"Notion {r.status_code}: {r.text[:300]}")
    return r.json()["id"]


# ---------------------------------------------------------------- main

def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1, help="draft stories added in the last N days (1 = today)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--mock", action="store_true", help="no API calls (testing)")
    args = ap.parse_args(argv)

    cfg_all = load_yaml("config.yaml")
    cfg = cfg_all.get("social", {})
    tz = cfg_all["site"].get("timezone", "UTC")
    now = now_utc()
    days = {local_day(now - timedelta(days=i), tz) for i in range(max(1, args.days))}

    state = load_json(STATE_PATH, {})
    stories = load_json(DATA / "stories.json", [])
    todo = [s for s in stories
            if local_day(parse_iso(s["added_at"]), tz) in days and s["id"] not in state]
    todo.sort(key=lambda s: s["added_at"])
    todo = todo[: cfg.get("max_per_run", 30)]
    log(f"{len(todo)} stories to draft ({', '.join(sorted(days))})")
    if not todo:
        return

    writer = Writer(cfg, mock=args.mock)
    done, errors = 0, []
    for s in todo:
        day = local_day(parse_iso(s["added_at"]), tz)
        article = fetch_article(s["url"])
        try:
            draft = writer.draft(s, article)
        except Exception as ex:  # noqa: BLE001
            log(f"  ! draft failed for {s['id']}: {type(ex).__name__}: {ex}")
            errors.append(f"draft: {type(ex).__name__}: {ex}")
            continue
        draft["post"] = draft["post"].replace("\\$", "$").replace("\\*", "*").strip()
        notes = []
        if not article:
            notes.append("Article could not be read, so the post is based on the headline and summary only. Check facts.")
        bad = unverified_quotes(draft["post"], article)
        if bad:
            notes.append("Quote not found word for word in the article, verify or remove: " + "; ".join(f'"{q}"' for q in bad))
        if draft.get("tags"):
            notes.append("Tag: " + ", ".join(draft["tags"]))
        if draft.get("notes"):
            notes.append(draft["notes"])
        note_text = "\n".join(notes)
        if args.dry_run:
            print(f"\n=== {s['title']}\n{draft['post']}\n--- {note_text}")
            continue
        try:
            page = notion_create(cfg, s, day, draft, note_text)
        except Exception as ex:  # noqa: BLE001
            log(f"  ! Notion write failed for {s['id']}: {ex}")
            errors.append(f"notion: {ex}")
            if "401" in str(ex) or "403" in str(ex) or "404" in str(ex):
                fail(f"Notion rejected the request ({ex}). Check NOTION_TOKEN and that the "
                     "'OT Social Posts' page is connected to the integration.")
            continue
        state[s["id"]] = {"page": page, "drafted_at": now.isoformat(timespec="seconds")}
        done += 1
        log(f"  + {s['title'][:80]}")
        save_json(STATE_PATH, state)  # save as we go so a failure never drafts twice
    log(f"Drafted {done} posts")
    if errors and done:
        print(f"::warning::{len(errors)} stories were not drafted (they retry next run). First error: "
              + errors[0].replace("\n", " "), flush=True)
    if errors and not done and not args.dry_run:
        # Nothing got through: fail the run so GitHub reports it instead of passing quietly.
        fail("No posts were drafted. First error: " + errors[0])


if __name__ == "__main__":
    main()
