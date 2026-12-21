// Pure ES module parser, exporters, and bookmark mutators for Arc StorableSidebar.json.
// Mirrors sync/sidebar_parser.py with zero dependencies.

const APPLE_EPOCH_OFFSET = 978307200;

function appleTsToUnix(ts) {
  return typeof ts === "number" && ts > 0 ? Math.floor(ts + APPLE_EPOCH_OFFSET) : null;
}

function appleTsToIso(ts) {
  const u = appleTsToUnix(ts);
  return u ? new Date(u * 1000).toISOString() : null;
}

function parseAlternatingPairs(seq) {
  if (seq && !Array.isArray(seq) && typeof seq === "object") {
    return Object.entries(seq);
  }
  if (!Array.isArray(seq)) return [];
  const pairs = [];
  let i = 0;
  while (i < seq.length) {
    const elem = seq[i];
    const next = seq[i + 1];
    if (i + 1 < seq.length && (typeof elem !== "object" || elem === null) && (typeof next === "object" || typeof next === "string")) {
      pairs.push([elem, next]);
      i += 2;
    } else if (i + 1 < seq.length && elem && typeof elem === "object" && typeof next === "string") {
      pairs.push([elem, next]);
      i += 2;
    } else if (elem && typeof elem === "object" && elem.id) {
      pairs.push([elem.id, elem]);
      i += 1;
    } else {
      i += 1;
    }
  }
  return pairs;
}

function extractIcon(customInfo) {
  const it = customInfo?.iconType;
  if (!it || typeof it !== "object") return null;
  for (const key of ["emoji_v2", "emoji", "icon"]) {
    if (typeof it[key] === "string" && it[key]) return it[key];
  }
  return null;
}

function extractProfile(profileObj) {
  if (!profileObj || typeof profileObj !== "object") return "default";
  if (profileObj.default) return "default";
  if (profileObj.custom?._0?.directoryBasename) return String(profileObj.custom._0.directoryBasename);
  const keys = Object.keys(profileObj);
  return keys.length ? keys[0] : "default";
}

function extractSpaceContainerIds(space) {
  const mapping = {};
  if (Array.isArray(space.containerIDs)) {
    for (const [k, v] of parseAlternatingPairs(space.containerIDs)) {
      if (typeof k === "string" && typeof v === "string") mapping[k] = v;
    }
  }
  if (Array.isArray(space.newContainerIDs)) {
    for (const [k, v] of parseAlternatingPairs(space.newContainerIDs)) {
      if (k && typeof k === "object" && typeof v === "string") {
        for (const kind of ["pinned", "unpinned"]) {
          if (kind in k && !mapping[kind]) mapping[kind] = v;
        }
      }
    }
  }
  return mapping;
}

function countTree(nodes) {
  let tabs = 0;
  let folders = 0;
  for (const node of nodes || []) {
    if (node.type === "tab" || node.type === "easel") {
      tabs += 1;
    } else if (node.type === "folder" || node.type === "splitView") {
      if (node.type === "folder") folders += 1;
      const sub = countTree(node.children);
      tabs += sub.tabs;
      folders += sub.folders;
    }
  }
  return { tabs, folders };
}

export function parseSidebar(raw) {
  if (!raw || typeof raw !== "object" || !raw.sidebar || !Array.isArray(raw.sidebar.containers)) {
    throw new Error("无效的 StorableSidebar.json：缺少 sidebar.containers");
  }

  const itemsById = new Map();
  const childrenByParent = new Map();
  const rawSpaces = [];
  const rawTopApps = [];

  for (const container of raw.sidebar.containers) {
    if (!container || typeof container !== "object") continue;
    for (const [itemId, itemObj] of parseAlternatingPairs(container.items)) {
      if (typeof itemId === "string" && itemObj && typeof itemObj === "object") {
        itemsById.set(itemId, itemObj);
        if (typeof itemObj.parentID === "string" && itemObj.parentID) {
          if (!childrenByParent.has(itemObj.parentID)) childrenByParent.set(itemObj.parentID, []);
          childrenByParent.get(itemObj.parentID).push(itemId);
        }
      }
    }
    for (const [, spaceObj] of parseAlternatingPairs(container.spaces)) {
      if (spaceObj && typeof spaceObj === "object") rawSpaces.push(spaceObj);
    }
    for (const [profKey, contId] of parseAlternatingPairs(container.topAppsContainerIDs)) {
      if (typeof contId === "string") rawTopApps.push([extractProfile(profKey), contId]);
    }
  }

  const visited = new Set();

  function orderedChildrenIds(itemId) {
    const item = itemsById.get(itemId);
    const out = [];
    const seen = new Set();
    for (const cid of item?.childrenIds || []) {
      if (typeof cid === "string" && !seen.has(cid)) {
        out.push(cid);
        seen.add(cid);
      }
    }
    for (const cid of childrenByParent.get(itemId) || []) {
      if (!seen.has(cid)) {
        out.push(cid);
        seen.add(cid);
      }
    }
    return out;
  }

  function buildNode(itemId) {
    if (visited.has(itemId)) return null;
    const item = itemsById.get(itemId);
    if (!item) return null;
    visited.add(itemId);

    const data = item.data || {};
    const createdUnix = appleTsToUnix(item.createdAt);
    const createdAt = appleTsToIso(item.createdAt);

    if (data.tab && typeof data.tab === "object") {
      const url = String(data.tab.savedURL || "").trim();
      const title = String(item.title || data.tab.savedTitle || url || "Untitled");
      return {
        id: itemId,
        type: "tab",
        title,
        url,
        createdAt,
        createdUnix,
        lastActiveAt: appleTsToIso(data.tab.timeLastActiveAt),
      };
    }
    if (data.list && typeof data.list === "object") {
      const children = orderedChildrenIds(itemId).map(buildNode).filter(Boolean);
      return {
        id: itemId,
        type: "folder",
        title: String(item.title || "Untitled Folder"),
        icon: extractIcon(data.list.customInfo),
        isLiveFolder: Boolean(data.list.automaticLiveFolderData),
        createdAt,
        createdUnix,
        children,
      };
    }
    if (data.splitView && typeof data.splitView === "object") {
      const children = orderedChildrenIds(itemId).map(buildNode).filter(Boolean);
      return {
        id: itemId,
        type: "splitView",
        title: String(item.title || "Split View"),
        createdAt,
        createdUnix,
        children,
      };
    }
    if (data.easel && typeof data.easel === "object") {
      const easelId = String(data.easel.easelID || "");
      return {
        id: itemId,
        type: "easel",
        title: String(item.title || data.easel.title || "Arc Easel"),
        url: easelId ? `https://arc.net/e/${easelId}` : "",
        easelId,
        createdAt,
        createdUnix,
      };
    }
    if (data.itemContainer) {
      const children = orderedChildrenIds(itemId).map(buildNode).filter(Boolean);
      return {
        id: itemId,
        type: "folder",
        title: String(item.title || "Container"),
        createdAt,
        createdUnix,
        children,
      };
    }
    return null;
  }

  function buildChildrenOf(containerId) {
    if (!containerId || !itemsById.has(containerId)) return [];
    return orderedChildrenIds(containerId).map(buildNode).filter(Boolean);
  }

  const topApps = [];
  for (const [profile, contId] of rawTopApps) {
    for (const node of buildChildrenOf(contId)) {
      topApps.push({ ...node, profile });
    }
  }

  const spaces = [];
  let totalPinnedTabs = 0;
  let totalUnpinnedTabs = 0;
  let totalFolders = 0;

  for (const sp of rawSpaces) {
    const cids = extractSpaceContainerIds(sp);
    const pinned = buildChildrenOf(cids.pinned);
    const unpinned = buildChildrenOf(cids.unpinned);
    const pStats = countTree(pinned);
    const uStats = countTree(unpinned);
    totalPinnedTabs += pStats.tabs;
    totalUnpinnedTabs += uStats.tabs;
    totalFolders += pStats.folders + uStats.folders;
    spaces.push({
      id: String(sp.id || ""),
      title: String(sp.title || "Untitled Space"),
      profile: extractProfile(sp.profile),
      icon: extractIcon(sp.customInfo),
      pinnedContainerId: cids.pinned || null,
      unpinnedContainerId: cids.unpinned || null,
      pinned,
      unpinned,
      stats: {
        pinnedTabs: pStats.tabs,
        unpinnedTabs: uStats.tabs,
        folders: pStats.folders + uStats.folders,
      },
    });
  }

  return {
    schemaVersion: raw.version ?? null,
    exportedAt: new Date().toISOString(),
    stats: {
      spaces: spaces.length,
      topApps: topApps.length,
      pinnedTabs: totalPinnedTabs,
      unpinnedTabs: totalUnpinnedTabs,
      folders: totalFolders,
      rawItems: itemsById.size,
    },
    topApps,
    spaces,
  };
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderNetscapeNodes(nodes, indent) {
  const lines = [];
  const nowUnix = Math.floor(Date.now() / 1000);
  for (const node of nodes || []) {
    const title = escapeHtml(node.title || "Untitled");
    const addDate = node.createdUnix || nowUnix;
    if (node.type === "tab" || node.type === "easel") {
      if (!node.url) continue;
      lines.push(`${indent}<DT><A HREF="${escapeHtml(node.url)}" ADD_DATE="${addDate}">${title}</A>`);
    } else if (node.type === "folder" || node.type === "splitView") {
      lines.push(`${indent}<DT><H3 ADD_DATE="${addDate}">${title}</H3>`);
      lines.push(`${indent}<DL><p>`);
      lines.push(...renderNetscapeNodes(node.children, indent + "    "));
      lines.push(`${indent}</DL><p>`);
    }
  }
  return lines;
}

export function toNetscapeHtml(parsed, includeUnpinned = false) {
  const lines = [
    "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
    "<!-- Generated by arc-forever -->",
    '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
    "<TITLE>Arc Bookmarks</TITLE>",
    "<H1>Arc Bookmarks</H1>",
    "<DL><p>",
  ];
  if (parsed.topApps?.length) {
    lines.push("    <DT><H3>Arc Top Apps</H3>", "    <DL><p>");
    lines.push(...renderNetscapeNodes(parsed.topApps, "        "));
    lines.push("    </DL><p>");
  }
  for (const sp of parsed.spaces || []) {
    lines.push(`    <DT><H3>${escapeHtml(sp.title)}</H3>`, "    <DL><p>");
    lines.push(...renderNetscapeNodes(sp.pinned, "        "));
    if (includeUnpinned && sp.unpinned?.length) {
      lines.push("        <DT><H3>Today (Unpinned)</H3>", "        <DL><p>");
      lines.push(...renderNetscapeNodes(sp.unpinned, "            "));
      lines.push("        </DL><p>");
    }
    lines.push("    </DL><p>");
  }
  lines.push("</DL><p>");
  return lines.join("\n") + "\n";
}

function renderMdNodes(nodes, depth) {
  const lines = [];
  const prefix = "  ".repeat(depth);
  for (const node of nodes || []) {
    const title = String(node.title || "Untitled").replace(/\[/g, "\\[").replace(/\]/g, "\\]");
    if (node.type === "tab" || node.type === "easel") {
      lines.push(node.url ? `${prefix}- [${title}](${node.url})` : `${prefix}- ${title}`);
    } else if (node.type === "folder" || node.type === "splitView") {
      const label = node.type === "folder" ? `**${title}**` : `**[Split] ${title}**`;
      lines.push(`${prefix}- ${label}`);
      lines.push(...renderMdNodes(node.children, depth + 1));
    }
  }
  return lines;
}

export function toMarkdown(parsed, includeUnpinned = false) {
  const s = parsed.stats || {};
  const lines = [
    "# Arc Bookmarks",
    "",
    `> Exported by \`arc-forever\` · ${s.spaces || 0} spaces · ${s.pinnedTabs || 0} pinned tabs · ${s.topApps || 0} top apps`,
    "",
  ];
  if (parsed.topApps?.length) {
    lines.push("## Top Apps", "", ...renderMdNodes(parsed.topApps, 0), "");
  }
  for (const sp of parsed.spaces || []) {
    lines.push(`## ${sp.title}`, "");
    if (sp.pinned?.length) lines.push(...renderMdNodes(sp.pinned, 0), "");
    if (includeUnpinned && sp.unpinned?.length) {
      lines.push("### Today (Unpinned)", "", ...renderMdNodes(sp.unpinned, 0), "");
    }
  }
  return lines.join("\n").trimEnd() + "\n";
}

function renderShareTree(nodes) {
  let out = '<ul class="tree">';
  for (const node of nodes || []) {
    const title = escapeHtml(node.title || "Untitled");
    if (node.type === "tab" || node.type === "easel") {
      if (!node.url) continue;
      const search = escapeHtml(`${node.title || ""} ${node.url}`.toLowerCase());
      out += `<li class="tab" data-search="${search}"><a href="${escapeHtml(node.url)}" target="_blank" rel="noopener noreferrer">${title}</a><span class="url">${escapeHtml(node.url)}</span></li>`;
    } else if (node.type === "folder" || node.type === "splitView") {
      out += `<li class="folder"><details open><summary>${title}</summary>${renderShareTree(node.children)}</details></li>`;
    }
  }
  return out + "</ul>";
}

export function toSingleSpaceHtml(parsed, spaceId, includeUnpinned = false) {
  const sp = (parsed.spaces || []).find((s) => s.id === spaceId) || parsed.spaces?.[0];
  if (!sp) throw new Error("没有可导出的 Space");
  const title = escapeHtml(sp.title);
  const pinnedHtml = renderShareTree(sp.pinned);
  const unpinnedHtml = includeUnpinned && sp.unpinned?.length ? `<h2>Today (Unpinned)</h2>${renderShareTree(sp.unpinned)}` : "";
  return `<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${title} — Arc Space</title>
<style>
:root{color-scheme:light dark;--bg:#0f1117;--card:#171a23;--text:#eef1f8;--muted:#93a0b8;--accent:#6ea8fe;--border:#262b38}
@media(prefers-color-scheme:light){:root{--bg:#f6f7fb;--card:#fff;--text:#181c25;--muted:#647084;--accent:#2563eb;--border:#e2e6ef}}
body{margin:0;font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:var(--bg);color:var(--text)}
main{max-width:820px;margin:32px auto;padding:24px;background:var(--card);border:1px solid var(--border);border-radius:14px}
h1{margin:0 0 12px;font-size:24px}h2{margin:24px 0 8px;font-size:16px;color:var(--muted)}
input{width:100%;box-sizing:border-box;padding:10px 14px;margin-bottom:18px;border-radius:10px;border:1px solid var(--border);background:var(--bg);color:var(--text)}
ul.tree{list-style:none;padding-left:18px;margin:6px 0}main>ul.tree{padding-left:0}
li.tab{display:flex;flex-direction:column;padding:6px 8px;border-radius:8px}li.tab:hover{background:rgba(128,128,128,.1)}
a{color:var(--accent);text-decoration:none;font-weight:500}.url{font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
summary{cursor:pointer;font-weight:600;padding:4px 0}footer{margin-top:24px;font-size:12px;color:var(--muted)}
</style></head><body><main>
<h1>${title}</h1><input id="q" type="search" placeholder="筛选书签..." autocomplete="off">
${pinnedHtml}${unpinnedHtml}<footer>Exported with arc-forever</footer>
</main><script>
const q=document.getElementById('q');
q.addEventListener('input',()=>{const t=q.value.trim().toLowerCase();document.querySelectorAll('li.tab').forEach(el=>{el.style.display=!t||el.dataset.search.includes(t)?'':'none'})});
</script></body></html>\n`;
}

export function fuzzyMatch(query, text) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return true;
  const target = String(text || "").toLowerCase();
  const tokens = q.split(/\s+/).filter(Boolean);
  for (const tok of tokens) {
    if (target.includes(tok)) continue;
    // Subsequence fallback
    let ti = 0;
    for (let qi = 0; qi < tok.length; qi++) {
      ti = target.indexOf(tok[qi], ti);
      if (ti === -1) return false;
      ti += 1;
    }
  }
  return true;
}

function generateUuid() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID().toUpperCase();
  }
  return "XXXXXXXX-XXXX-4XXX-YXXX-XXXXXXXXXXXX".replace(/[XY]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "X" ? r : (r & 0x3) | 0x8).toString(16).toUpperCase();
  });
}

function findPrimaryContainer(raw) {
  const containers = raw?.sidebar?.containers;
  if (!Array.isArray(containers)) throw new Error("无效的 StorableSidebar.json");
  const cont = containers.find((c) => c && Array.isArray(c.items) && Array.isArray(c.spaces));
  if (!cont) throw new Error("未找到包含 spaces 与 items 的 sidebar container");
  return cont;
}

export function addBookmarkToRaw(raw, spaceId, { title, url, folderId = null }) {
  const cleanUrl = String(url || "").trim();
  const cleanTitle = String(title || cleanUrl).trim();
  if (!cleanUrl) throw new Error("URL 不能为空");

  const next = structuredClone(raw);
  const cont = findPrimaryContainer(next);
  const parsed = parseSidebar(next);
  const sp = parsed.spaces.find((s) => s.id === spaceId) || parsed.spaces[0];
  if (!sp || !sp.pinnedContainerId) throw new Error("目标 Space 缺少 pinned 容器");

  const parentId = folderId || sp.pinnedContainerId;
  let parentObj = null;
  for (let i = 0; i < cont.items.length; i += 2) {
    if (cont.items[i] === parentId && typeof cont.items[i + 1] === "object") {
      parentObj = cont.items[i + 1];
      break;
    }
  }
  if (!parentObj) throw new Error(`未找到父容器: ${parentId}`);

  const newId = generateUuid();
  const appleNow = Date.now() / 1000 - APPLE_EPOCH_OFFSET;
  const newItem = {
    id: newId,
    parentID: parentId,
    childrenIds: [],
    createdAt: appleNow,
    title: cleanTitle,
    data: {
      tab: {
        savedTitle: cleanTitle,
        savedURL: cleanUrl,
        timeLastActiveAt: appleNow,
      },
    },
  };

  if (!Array.isArray(parentObj.childrenIds)) parentObj.childrenIds = [];
  parentObj.childrenIds.push(newId);
  cont.items.push(newId, newItem);
  return { raw: next, id: newId };
}

export function removeBookmarkFromRaw(raw, itemId) {
  const next = structuredClone(raw);
  const cont = findPrimaryContainer(next);
  const newItems = [];
  let removed = false;

  for (let i = 0; i < cont.items.length; i += 2) {
    const id = cont.items[i];
    const obj = cont.items[i + 1];
    if (id === itemId) {
      removed = true;
      continue;
    }
    if (obj && typeof obj === "object" && Array.isArray(obj.childrenIds)) {
      obj.childrenIds = obj.childrenIds.filter((cid) => cid !== itemId);
    }
    newItems.push(id, obj);
  }
  if (!removed) throw new Error(`未找到书签 ID: ${itemId}`);
  cont.items = newItems;
  return next;
}
