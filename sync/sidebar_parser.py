#!/usr/bin/env python3
"""Parser and exporters for Arc Browser's StorableSidebar.json.

Handles Arc's real nested container format:
- sidebar.containers[*].topAppsContainerIDs (alternating [profile_dict, item_id])
- sidebar.containers[*].spaces (alternating [space_id, space_dict])
- sidebar.containers[*].items (alternating [item_id, item_dict])
  including tabs, nested folders (`list`), `splitView`, and `easel` items.

Exports to:
- Normalized JSON
- Netscape HTML Bookmarks (Chrome/Safari/Firefox/Zen compatible)
- Markdown
- Standalone single-Space shareable HTML page
"""

from __future__ import annotations

import argparse
import datetime as _dt
import html
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# Apple CFAbsoluteTime epoch is 2001-01-01T00:00:00Z
APPLE_EPOCH_OFFSET = 978307200
DEFAULT_SIDEBAR_PATH = Path.home() / "Library" / "Application Support" / "Arc" / "StorableSidebar.json"


def _apple_ts_to_unix(ts: Any) -> Optional[int]:
    if isinstance(ts, (int, float)) and ts > 0:
        return int(ts + APPLE_EPOCH_OFFSET)
    return None


def _apple_ts_to_iso(ts: Any) -> Optional[str]:
    unix_ts = _apple_ts_to_unix(ts)
    if unix_ts is None:
        return None
    return _dt.datetime.fromtimestamp(unix_ts, tz=_dt.timezone.utc).isoformat()


def _parse_alternating_pairs(seq: Any) -> List[Tuple[Any, Any]]:
    """Decode Arc's alternating [key, val, key, val, ...] lists cleanly."""
    if isinstance(seq, dict):
        return list(seq.items())
    if not isinstance(seq, list):
        return []
    pairs: List[Tuple[Any, Any]] = []
    i = 0
    n = len(seq)
    while i < n:
        elem = seq[i]
        if i + 1 < n and not isinstance(elem, dict) and isinstance(seq[i + 1], (dict, str)):
            pairs.append((elem, seq[i + 1]))
            i += 2
        elif i + 1 < n and isinstance(elem, dict) and isinstance(seq[i + 1], str):
            pairs.append((elem, seq[i + 1]))
            i += 2
        elif isinstance(elem, dict) and "id" in elem:
            pairs.append((elem["id"], elem))
            i += 1
        else:
            i += 1
    return pairs


def _extract_icon(custom_info: Any) -> Optional[str]:
    if not isinstance(custom_info, dict):
        return None
    icon_type = custom_info.get("iconType")
    if not isinstance(icon_type, dict):
        return None
    for key in ("emoji_v2", "emoji", "icon"):
        val = icon_type.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def _extract_profile(profile_obj: Any) -> str:
    if not isinstance(profile_obj, dict):
        return "default"
    if profile_obj.get("default"):
        return "default"
    custom = profile_obj.get("custom")
    if isinstance(custom, dict):
        inner = custom.get("_0")
        if isinstance(inner, dict):
            return str(inner.get("directoryBasename") or "custom")
    for k in profile_obj.keys():
        return str(k)
    return "default"


def _extract_space_container_ids(space: Dict[str, Any]) -> Dict[str, str]:
    """Return {'pinned': item_id, 'unpinned': item_id} from containerIDs / newContainerIDs."""
    mapping: Dict[str, str] = {}
    cids = space.get("containerIDs")
    if isinstance(cids, list):
        for k, v in _parse_alternating_pairs(cids):
            if isinstance(k, str) and isinstance(v, str):
                mapping[k] = v
    new_cids = space.get("newContainerIDs")
    if isinstance(new_cids, list):
        for k, v in _parse_alternating_pairs(new_cids):
            if isinstance(k, dict) and isinstance(v, str):
                for kind in ("pinned", "unpinned"):
                    if kind in k and kind not in mapping:
                        mapping[kind] = v
    return mapping


def _build_node(
    item_id: str,
    items_by_id: Dict[str, Dict[str, Any]],
    children_by_parent: Dict[str, List[str]],
    visited: Set[str],
) -> Optional[Dict[str, Any]]:
    if item_id in visited:
        return None
    item = items_by_id.get(item_id)
    if not isinstance(item, dict):
        return None
    visited.add(item_id)

    data = item.get("data") or {}
    created_unix = _apple_ts_to_unix(item.get("createdAt"))
    created_iso = _apple_ts_to_iso(item.get("createdAt"))

    # Merge explicit childrenIds order with any parentID-referenced children
    ordered_children: List[str] = []
    seen_child: Set[str] = set()
    for cid in item.get("childrenIds") or []:
        if isinstance(cid, str) and cid not in seen_child:
            ordered_children.append(cid)
            seen_child.add(cid)
    for cid in children_by_parent.get(item_id, []):
        if cid not in seen_child:
            ordered_children.append(cid)
            seen_child.add(cid)

    if "tab" in data and isinstance(data["tab"], dict):
        tab = data["tab"]
        url = str(tab.get("savedURL") or "").strip()
        title = str(item.get("title") or tab.get("savedTitle") or url or "Untitled")
        return {
            "id": item_id,
            "type": "tab",
            "title": title,
            "url": url,
            "createdAt": created_iso,
            "createdUnix": created_unix,
            "lastActiveAt": _apple_ts_to_iso(tab.get("timeLastActiveAt")),
        }

    if "list" in data and isinstance(data["list"], dict):
        lst = data["list"]
        children = []
        for cid in ordered_children:
            child = _build_node(cid, items_by_id, children_by_parent, visited)
            if child is not None:
                children.append(child)
        title = str(item.get("title") or "Untitled Folder")
        return {
            "id": item_id,
            "type": "folder",
            "title": title,
            "icon": _extract_icon(lst.get("customInfo")),
            "isLiveFolder": bool(lst.get("automaticLiveFolderData")),
            "createdAt": created_iso,
            "createdUnix": created_unix,
            "children": children,
        }

    if "splitView" in data and isinstance(data["splitView"], dict):
        children = []
        for cid in ordered_children:
            child = _build_node(cid, items_by_id, children_by_parent, visited)
            if child is not None:
                children.append(child)
        title = str(item.get("title") or "Split View")
        return {
            "id": item_id,
            "type": "splitView",
            "title": title,
            "createdAt": created_iso,
            "createdUnix": created_unix,
            "children": children,
        }

    if "easel" in data and isinstance(data["easel"], dict):
        easel = data["easel"]
        easel_id = str(easel.get("easelID") or "")
        title = str(item.get("title") or easel.get("title") or "Arc Easel")
        url = f"https://arc.net/e/{easel_id}" if easel_id else ""
        return {
            "id": item_id,
            "type": "easel",
            "title": title,
            "url": url,
            "easelId": easel_id,
            "createdAt": created_iso,
            "createdUnix": created_unix,
        }

    if "itemContainer" in data:
        # Nested container (rare); unwrap children
        children = []
        for cid in ordered_children:
            child = _build_node(cid, items_by_id, children_by_parent, visited)
            if child is not None:
                children.append(child)
        return {
            "id": item_id,
            "type": "folder",
            "title": str(item.get("title") or "Container"),
            "createdAt": created_iso,
            "createdUnix": created_unix,
            "children": children,
        }

    return None


def _count_tree(nodes: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
    """Return (tab_count, folder_count) recursively."""
    tabs = 0
    folders = 0
    for node in nodes:
        ntype = node.get("type")
        if ntype in ("tab", "easel"):
            tabs += 1
        elif ntype in ("folder", "splitView"):
            if ntype == "folder":
                folders += 1
            ct, cf = _count_tree(node.get("children") or [])
            tabs += ct
            folders += cf
    return tabs, folders


def parse_sidebar(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Parse raw StorableSidebar.json dict into a clean normalized structure."""
    sidebar = raw.get("sidebar")
    if not isinstance(sidebar, dict):
        raise ValueError("Invalid StorableSidebar.json: missing top-level 'sidebar' object")
    containers = sidebar.get("containers")
    if not isinstance(containers, list):
        raise ValueError("Invalid StorableSidebar.json: missing 'sidebar.containers' list")

    items_by_id: Dict[str, Dict[str, Any]] = {}
    children_by_parent: Dict[str, List[str]] = {}
    raw_spaces: List[Dict[str, Any]] = []
    raw_top_apps: List[Tuple[str, str]] = []

    for container in containers:
        if not isinstance(container, dict):
            continue
        for item_id, item_obj in _parse_alternating_pairs(container.get("items")):
            if isinstance(item_id, str) and isinstance(item_obj, dict):
                items_by_id[item_id] = item_obj
                pid = item_obj.get("parentID")
                if isinstance(pid, str) and pid:
                    children_by_parent.setdefault(pid, []).append(item_id)

        for _sid, space_obj in _parse_alternating_pairs(container.get("spaces")):
            if isinstance(space_obj, dict):
                raw_spaces.append(space_obj)

        for prof_key, cont_id in _parse_alternating_pairs(container.get("topAppsContainerIDs")):
            if isinstance(cont_id, str):
                raw_top_apps.append((_extract_profile(prof_key), cont_id))

    visited: Set[str] = set()

    def build_children_of(container_id: Optional[str]) -> List[Dict[str, Any]]:
        if not container_id or container_id not in items_by_id:
            return []
        root_item = items_by_id[container_id]
        ordered: List[str] = []
        seen: Set[str] = set()
        for cid in root_item.get("childrenIds") or []:
            if isinstance(cid, str) and cid not in seen:
                ordered.append(cid)
                seen.add(cid)
        for cid in children_by_parent.get(container_id, []):
            if cid not in seen:
                ordered.append(cid)
                seen.add(cid)
        nodes: List[Dict[str, Any]] = []
        for cid in ordered:
            node = _build_node(cid, items_by_id, children_by_parent, visited)
            if node is not None:
                nodes.append(node)
        return nodes

    top_apps: List[Dict[str, Any]] = []
    for profile_name, cont_id in raw_top_apps:
        app_nodes = build_children_of(cont_id)
        for node in app_nodes:
            node_copy = dict(node)
            node_copy["profile"] = profile_name
            top_apps.append(node_copy)

    spaces: List[Dict[str, Any]] = []
    total_pinned_tabs = 0
    total_unpinned_tabs = 0
    total_folders = 0

    for sp in raw_spaces:
        cids = _extract_space_container_ids(sp)
        pinned = build_children_of(cids.get("pinned"))
        unpinned = build_children_of(cids.get("unpinned"))
        p_tabs, p_folders = _count_tree(pinned)
        u_tabs, u_folders = _count_tree(unpinned)
        total_pinned_tabs += p_tabs
        total_unpinned_tabs += u_tabs
        total_folders += p_folders + u_folders
        spaces.append(
            {
                "id": str(sp.get("id") or ""),
                "title": str(sp.get("title") or "Untitled Space"),
                "profile": _extract_profile(sp.get("profile")),
                "icon": _extract_icon(sp.get("customInfo")),
                "pinnedContainerId": cids.get("pinned"),
                "unpinnedContainerId": cids.get("unpinned"),
                "pinned": pinned,
                "unpinned": unpinned,
                "stats": {
                    "pinnedTabs": p_tabs,
                    "unpinnedTabs": u_tabs,
                    "folders": p_folders + u_folders,
                },
            }
        )

    return {
        "schemaVersion": raw.get("version"),
        "exportedAt": _dt.datetime.now(tz=_dt.timezone.utc).isoformat(),
        "stats": {
            "spaces": len(spaces),
            "topApps": len(top_apps),
            "pinnedTabs": total_pinned_tabs,
            "unpinnedTabs": total_unpinned_tabs,
            "folders": total_folders,
            "rawItems": len(items_by_id),
        },
        "topApps": top_apps,
        "spaces": spaces,
    }


def _render_netscape_nodes(nodes: Sequence[Dict[str, Any]], indent: str) -> List[str]:
    lines: List[str] = []
    for node in nodes:
        ntype = node.get("type")
        title = html.escape(str(node.get("title") or "Untitled"))
        add_date = node.get("createdUnix") or int(_dt.datetime.now(tz=_dt.timezone.utc).timestamp())
        if ntype in ("tab", "easel"):
            url = str(node.get("url") or "")
            if not url:
                continue
            lines.append(f'{indent}<DT><A HREF="{html.escape(url, quote=True)}" ADD_DATE="{add_date}">{title}</A>')
        elif ntype in ("folder", "splitView"):
            lines.append(f'{indent}<DT><H3 ADD_DATE="{add_date}">{title}</H3>')
            lines.append(f"{indent}<DL><p>")
            lines.extend(_render_netscape_nodes(node.get("children") or [], indent + "    "))
            lines.append(f"{indent}</DL><p>")
    return lines


def to_netscape_html(parsed: Dict[str, Any], include_unpinned: bool = False) -> str:
    """Export parsed sidebar to standard Netscape HTML Bookmarks format."""
    lines = [
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
        "<!-- Generated by arc-forever -->",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
        "<TITLE>Arc Bookmarks</TITLE>",
        "<H1>Arc Bookmarks</H1>",
        "<DL><p>",
    ]
    top_apps = parsed.get("topApps") or []
    if top_apps:
        lines.append("    <DT><H3>Arc Top Apps</H3>")
        lines.append("    <DL><p>")
        lines.extend(_render_netscape_nodes(top_apps, "        "))
        lines.append("    </DL><p>")

    for sp in parsed.get("spaces") or []:
        sp_title = html.escape(str(sp.get("title") or "Untitled Space"))
        lines.append(f"    <DT><H3>{sp_title}</H3>")
        lines.append("    <DL><p>")
        lines.extend(_render_netscape_nodes(sp.get("pinned") or [], "        "))
        if include_unpinned and sp.get("unpinned"):
            lines.append("        <DT><H3>Today (Unpinned)</H3>")
            lines.append("        <DL><p>")
            lines.extend(_render_netscape_nodes(sp["unpinned"], "            "))
            lines.append("        </DL><p>")
        lines.append("    </DL><p>")

    lines.append("</DL><p>")
    return "\n".join(lines) + "\n"


def _render_md_nodes(nodes: Sequence[Dict[str, Any]], depth: int) -> List[str]:
    lines: List[str] = []
    prefix = "  " * depth
    for node in nodes:
        ntype = node.get("type")
        title = str(node.get("title") or "Untitled").replace("[", "\\[").replace("]", "\\]")
        if ntype in ("tab", "easel"):
            url = str(node.get("url") or "")
            if url:
                lines.append(f"{prefix}- [{title}]({url})")
            else:
                lines.append(f"{prefix}- {title}")
        elif ntype in ("folder", "splitView"):
            label = f"**{title}**" if ntype == "folder" else f"**[Split] {title}**"
            lines.append(f"{prefix}- {label}")
            lines.extend(_render_md_nodes(node.get("children") or [], depth + 1))
    return lines


def to_markdown(parsed: Dict[str, Any], include_unpinned: bool = False) -> str:
    """Export parsed sidebar to clean Markdown."""
    stats = parsed.get("stats") or {}
    lines = [
        "# Arc Bookmarks",
        "",
        f"> Exported by `arc-forever` · {stats.get('spaces', 0)} spaces · "
        f"{stats.get('pinnedTabs', 0)} pinned tabs · {stats.get('topApps', 0)} top apps",
        "",
    ]
    top_apps = parsed.get("topApps") or []
    if top_apps:
        lines.append("## Top Apps")
        lines.append("")
        lines.extend(_render_md_nodes(top_apps, 0))
        lines.append("")

    for sp in parsed.get("spaces") or []:
        lines.append(f"## {sp.get('title') or 'Untitled Space'}")
        lines.append("")
        pinned = sp.get("pinned") or []
        if pinned:
            lines.extend(_render_md_nodes(pinned, 0))
            lines.append("")
        if include_unpinned and sp.get("unpinned"):
            lines.append("### Today (Unpinned)")
            lines.append("")
            lines.extend(_render_md_nodes(sp["unpinned"], 0))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_share_nodes_html(nodes: Sequence[Dict[str, Any]]) -> str:
    parts: List[str] = ["<ul class='tree'>"]
    for node in nodes:
        ntype = node.get("type")
        title = html.escape(str(node.get("title") or "Untitled"))
        if ntype in ("tab", "easel"):
            url = str(node.get("url") or "")
            if not url:
                continue
            eurl = html.escape(url, quote=True)
            parts.append(
                f"<li class='item tab' data-search='{html.escape((title + ' ' + url).lower(), quote=True)}'>"
                f"<a href='{eurl}' target='_blank' rel='noopener noreferrer'>{title}</a>"
                f"<span class='url'>{html.escape(url)}</span></li>"
            )
        elif ntype in ("folder", "splitView"):
            inner = _render_share_nodes_html(node.get("children") or [])
            parts.append(
                f"<li class='item folder'><details open><summary>{title}</summary>{inner}</details></li>"
            )
    parts.append("</ul>")
    return "".join(parts)


def to_single_space_html(parsed: Dict[str, Any], space_query: Optional[str] = None, include_unpinned: bool = False) -> str:
    """Export one Space (matched by id/title, or first Space) as a standalone shareable HTML page."""
    spaces = parsed.get("spaces") or []
    if not spaces:
        raise ValueError("No spaces found in sidebar")
    selected = spaces[0]
    if space_query:
        q = space_query.strip().lower()
        for sp in spaces:
            if str(sp.get("id", "")).lower() == q or str(sp.get("title", "")).lower() == q:
                selected = sp
                break
        else:
            raise ValueError(f"Space not found: {space_query}")

    title = html.escape(str(selected.get("title") or "Arc Space"))
    pinned_html = _render_share_nodes_html(selected.get("pinned") or [])
    unpinned_section = ""
    if include_unpinned and selected.get("unpinned"):
        unpinned_section = f"<h2>Today (Unpinned)</h2>{_render_share_nodes_html(selected['unpinned'])}"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} — Arc Space</title>
<style>
  :root {{ color-scheme: light dark; --bg: #0f1117; --card: #171a23; --text: #eef1f8; --muted: #93a0b8; --accent: #6ea8fe; --border: #262b38; }}
  @media (prefers-color-scheme: light) {{ :root {{ --bg: #f6f7fb; --card: #ffffff; --text: #181c25; --muted: #647084; --accent: #2563eb; --border: #e2e6ef; }} }}
  body {{ margin: 0; font: 15px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); }}
  main {{ max-width: 820px; margin: 32px auto; padding: 24px; background: var(--card); border: 1px solid var(--border); border-radius: 14px; }}
  h1 {{ margin: 0 0 12px; font-size: 24px; }}
  h2 {{ margin: 24px 0 8px; font-size: 16px; color: var(--muted); }}
  input {{ width: 100%; box-sizing: border-box; padding: 10px 14px; margin-bottom: 18px; border-radius: 10px; border: 1px solid var(--border); background: var(--bg); color: var(--text); font-size: 14px; }}
  ul.tree {{ list-style: none; padding-left: 18px; margin: 6px 0; }}
  main > ul.tree {{ padding-left: 0; }}
  li.tab {{ display: flex; flex-direction: column; padding: 6px 8px; border-radius: 8px; }}
  li.tab:hover {{ background: rgba(128,128,128,0.1); }}
  a {{ color: var(--accent); text-decoration: none; font-weight: 500; }}
  a:hover {{ text-decoration: underline; }}
  .url {{ font-size: 12px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  summary {{ cursor: pointer; font-weight: 600; padding: 4px 0; }}
  footer {{ margin-top: 24px; font-size: 12px; color: var(--muted); }}
</style>
</head>
<body>
<main>
  <h1>{title}</h1>
  <input id="q" type="search" placeholder="Filter links..." autocomplete="off">
  {pinned_html}
  {unpinned_section}
  <footer>Exported with arc-forever</footer>
</main>
<script>
  const q = document.getElementById('q');
  q.addEventListener('input', () => {{
    const term = q.value.trim().toLowerCase();
    document.querySelectorAll('li.tab').forEach(el => {{
      el.style.display = !term || el.dataset.search.includes(term) ? '' : 'none';
    }});
  }});
</script>
</body>
</html>
"""


def load_and_parse(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return parse_sidebar(raw)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Parse and export Arc StorableSidebar.json")
    sub = p.add_subparsers(dest="command", required=True)

    p_parse = sub.add_parser("parse", help="Parse StorableSidebar.json and output normalized JSON")
    p_parse.add_argument("input", nargs="?", default=str(DEFAULT_SIDEBAR_PATH))
    p_parse.add_argument("-o", "--output", help="Write output file instead of stdout")
    p_parse.add_argument("--stats-only", action="store_true", help="Print summary statistics only")

    p_exp = sub.add_parser("export", help="Export StorableSidebar.json to HTML/Markdown/JSON/Space-HTML")
    p_exp.add_argument("input", nargs="?", default=str(DEFAULT_SIDEBAR_PATH))
    p_exp.add_argument(
        "--format",
        choices=("json", "netscape", "markdown", "space-html"),
        default="netscape",
        help="Export format",
    )
    p_exp.add_argument("--space", help="Space title or ID (used with --format space-html)")
    p_exp.add_argument("--include-unpinned", action="store_true", help="Include unpinned Today tabs")
    p_exp.add_argument("-o", "--output", help="Output file path (default: stdout)")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    parsed = load_and_parse(Path(args.input))

    if args.command == "parse":
        payload = parsed["stats"] if args.stats_only else parsed
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    else:
        if args.format == "json":
            text = json.dumps(parsed, indent=2, ensure_ascii=False) + "\n"
        elif args.format == "netscape":
            text = to_netscape_html(parsed, include_unpinned=args.include_unpinned)
        elif args.format == "markdown":
            text = to_markdown(parsed, include_unpinned=args.include_unpinned)
        elif args.format == "space-html":
            text = to_single_space_html(parsed, space_query=args.space, include_unpinned=args.include_unpinned)
        else:
            raise ValueError(f"Unsupported format: {args.format}")

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
